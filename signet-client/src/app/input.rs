//! 밖에서 알려 오는 일: 키 입력, 닫기 버튼, 주기, 화면 잠금·절전, 스레드가 보낸 소식(`Msg`).

use signet::http::ApiError;
use signet::sshkey;
use signet::util::now_unix;

use crate::net;
use crate::win;

use super::{Action, App, Conn, EditId, EnrollPhase, LogState, Msg, ObStep, Onboard, StackPhase, View, WinKind, ROLLBACK_RESULT_WAIT_SECS, STACK_RESULT_WAIT_SECS};

impl App {
    /// Enter·Esc·Tab 과 스크롤 키. 처리했으면 `true`.
    pub fn key(&mut self, k: WinKind, vk: u16, shift: bool) -> bool {
        const VK_TAB: u16 = 0x09;
        const VK_RETURN: u16 = 0x0D;
        const VK_ESCAPE: u16 = 0x1B;
        match (k, vk) {
            // PgUp, PgDn, End, Home, ↑, ↓
            (WinKind::Main, 0x21..=0x24 | 0x26 | 0x28) => self.scroll_key(vk),
            (_, VK_TAB) => {
                if let Some(w) = self.wins[k as usize].as_ref() {
                    w.focus_next(shift);
                }
                true
            }
            (WinKind::Prompt, VK_RETURN) => {
                self.action(k, Action::PromptSubmit);
                true
            }
            (WinKind::Prompt, VK_ESCAPE) => {
                self.action(k, Action::PromptCancel);
                true
            }
            (WinKind::Alert, VK_ESCAPE) => {
                self.action(k, Action::AlertDismiss);
                true
            }
            (WinKind::Main, VK_RETURN) if self.stack_dlg.is_some() => {
                self.action(k, Action::StackSubmit);
                true
            }
            (WinKind::Main, VK_ESCAPE) if self.stack_dlg.is_some() => {
                self.action(k, Action::StackClose);
                true
            }
            (WinKind::Main, VK_RETURN) if self.onboard.is_none() && self.view == View::Manage => {
                // 입력 칸에서 Enter: 그 칸이 속한 일을 보낸다.
                let focused = self.wins[k as usize].as_ref().and_then(|w| w.focused_edit());
                let a = crate::manage::enter_action(&self.manage, focused);
                if let Some(a) = a {
                    self.action(k, Action::Manage(a));
                }
                true
            }
            (WinKind::Main, VK_RETURN) => {
                let a = match self.onboard.as_ref().map(|o| o.step) {
                    Some(ObStep::Key) => Some(Action::ObKeyNext),
                    Some(ObStep::Enroll) => Some(Action::ObEnroll),
                    Some(ObStep::Git) => Some(Action::ObGitRegister),
                    None => None,
                };
                if let Some(a) = a {
                    self.action(k, a);
                }
                a_is_some(&self.onboard, self.view)
            }
            (WinKind::Main, VK_ESCAPE) if self.onboard.as_ref().is_some_and(|o| o.single) => {
                self.action(k, Action::ObClose);
                true
            }
            _ => false,
        }
    }

    /// 창의 닫기 버튼.
    pub fn close_requested(&mut self, k: WinKind) {
        match k {
            WinKind::Main => {
                // 서명이 진행 중이거나 암호·확인 창이 떠 있으면 끝내지 않는다: git 이 답을 기다리고 있다.
                let busy = self.signing || self.prompt.is_some();
                if self.settings.close_to_tray || busy {
                    if let Some(h) = self.hwnd(k) {
                        win::hide(h);
                    }
                } else {
                    self.tray.remove();
                    win::quit();
                }
            }
            WinKind::Prompt => self.action(k, Action::PromptCancel),
            WinKind::Alert => self.action(k, Action::AlertDismiss),
        }
    }

    /// 주기적으로 불린다: 자동 잠금, 지난 시간 표시 갱신.
    pub fn tick(&mut self) {
        self.net.set_visible(self.main_visible());
        let m = self.settings.auto_lock_minutes as i64;
        if m > 0 && self.unlocked() && !self.signing && now_unix() - self.last_use >= m * 60 {
            self.lock();
        }
        self.manage_tick();
        // 빠진 프로그램이 있으면 창이 보이는 동안 가끔 다시 확인한다 (설치를 마치면 알아서 풀린다).
        if self.main_visible() && self.deps.as_ref().is_some_and(|d| !d.ok()) && now_unix() - self.deps_checked_at >= 10 {
            self.refresh_git();
        }
        if let Some(d) = &mut self.stack_dlg {
            let wait = if d.op == net::StackOp::Rollback { ROLLBACK_RESULT_WAIT_SECS } else { STACK_RESULT_WAIT_SECS };
            if d.phase == StackPhase::Waiting && now_unix() - d.sent_at >= wait {
                d.phase = StackPhase::NoResult;
            }
        }
        if self.main_visible() {
            crate::tray::check_notifications();
            self.invalidate(WinKind::Main);
        }
    }

    pub fn session_locked(&mut self) {
        if self.settings.lock_on_session_lock {
            self.lock_away();
        }
    }

    pub fn suspending(&mut self) {
        if self.settings.lock_on_sleep {
            self.lock_away();
        }
    }

    /// 자리를 떠났다. 이미 잠겨 있어도 적어 둔다: 그때 확인하던 암호로 뒤늦게 풀리면 안 된다.
    fn lock_away(&mut self) {
        if self.unlocked() {
            self.lock();
        } else {
            self.vault.stay_locked();
        }
    }

    pub fn picked_key(&mut self, path: Option<String>) {
        if let (Some(p), Some(ob)) = (path, &mut self.onboard) {
            ob.existing_path = sshkey::priv_path(&p);
            ob.use_new = false;
            ob.error = None;
        }
        self.invalidate(WinKind::Main);
    }

    /// 저장 대화 상자의 결과: 쓴 자리(그만뒀으면 없음)나 쓰지 못한 이유.
    pub fn saved_text(&mut self, r: Result<Option<String>, String>) {
        match r {
            Ok(Some(p)) => {
                let name = std::path::Path::new(&p).file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or(p);
                self.toast(&format!("저장했습니다: {name}"));
            }
            Ok(None) => {}
            Err(e) => self.toast(&format!("저장하지 못했습니다: {e}")),
        }
    }

    pub fn handle(&mut self, msg: Msg) {
        let m = WinKind::Main;
        match msg {
            Msg::Sign(job) => {
                self.jobs.push_back(job);
                self.pump_jobs();
            }
            Msg::SignDone(r) => self.on_sign_done(*r),
            Msg::UnlockChecked { result, secret } => {
                let Some(p) = &mut self.prompt else { return };
                p.busy = false;
                match result {
                    Ok(true) => {
                        if self.vault.unlock(secret, p.locks) {
                            self.last_use = now_unix();
                            self.close_prompt();
                            self.update_tray();
                            self.pump_jobs();
                        } else {
                            // 확인하는 사이에 화면이 잠기거나 절전에 들어갔다. 아무 말 없이 닫으면 풀린 줄 안다.
                            p.error = Some("확인하는 사이에 잠겼습니다. 암호를 다시 입력하세요.".into());
                            self.focus_edit(WinKind::Prompt, EditId::PromptPass);
                        }
                    }
                    Ok(false) => {
                        p.error = Some("암호가 맞지 않습니다.".into());
                        self.focus_edit(WinKind::Prompt, EditId::PromptPass);
                    }
                    Err(e) => p.error = Some(e),
                }
                self.invalidate(WinKind::Prompt);
            }
            Msg::KeyGenerated(r) => match r {
                Ok(path) => {
                    self.set_edit(m, EditId::NewPass, "");
                    self.set_edit(m, EditId::NewPass2, "");
                    self.adopt_key(path);
                }
                Err(e) => self.ob_set_error(format!("키를 만들지 못했습니다: {e}")),
            },
            Msg::KeyLoaded { path, info, no_passphrase } => {
                if path != self.settings.key_path {
                    return;
                }
                match info {
                    Ok(i) => {
                        self.key = Some(i);
                        self.key_error = None;
                    }
                    Err(e) => {
                        self.key = None;
                        self.key_error = Some(e);
                    }
                }
                self.key_no_passphrase = no_passphrase;
                self.check_unknown_commits();
            }
            Msg::Status(Ok(s)) => {
                self.set_status(*s);
                self.conn = Conn::Online;
                self.declined = false;
                self.check_unknown_commits();
            }
            Msg::Status(Err(e)) | Msg::EventsFailed(e) => {
                if matches!(e, ApiError::SignerDeclined) && !self.declined {
                    // 기다리던 이 PC 의 키가 거부됐다 (앱이 꺼져 있던 동안이어도 조회의 401 이 알려 준다).
                    self.declined = true;
                    self.enroll_declined();
                }
                self.conn = match e {
                    ApiError::Unauthorized | ApiError::SignerPending | ApiError::SignerDeclined => Conn::Unauthorized,
                    // 다음 조회가 성공하면 다시 "연결됨"으로 돌아온다.
                    other => Conn::Offline(other.message()),
                };
            }
            Msg::Signers(s) => self.signers = Some(s),
            Msg::PendingSigners(p) => self.pending_signers = p,
            Msg::ManageSession { login, result } => self.on_manage_session(login, result),
            Msg::ManageData { login, what, result } => self.on_manage_data(login, what, result),
            Msg::ManagePosted { login, op, result } => self.on_manage_posted(login, op, result),
            Msg::ManageHashed { login, op, body, result } => self.on_manage_hashed(login, op, body, result),
            Msg::ManageRepos(r) => self.on_manage_repos(r),
            Msg::ApproveSigned { result, wrong_pass, secret } => self.on_approve_signed(result, wrong_pass, secret),
            Msg::Deploys(d) => self.deploys = d,
            Msg::DeployLog { id, result } => {
                // 그사이 닫았거나 다른 기록을 열었으면 버린다.
                if let Some(v) = self.deploy_log.as_mut().filter(|v| v.id == id) {
                    v.state = match result {
                        Ok(d) => LogState::Loaded(d),
                        Err(e) => LogState::Failed(e),
                    };
                }
            }
            Msg::Events { events, cursor, backlog } => self.on_events(events, cursor, backlog),
            Msg::NameCheck { name, result } => self.on_name_check(name, result),
            Msg::TokenLoaded => {
                if !self.net.has_token() && matches!(self.conn, Conn::Connecting) {
                    self.conn = Conn::NoToken;
                }
            }
            Msg::Enroll(r) => self.on_enroll(r),
            Msg::EnrollVisible(visible) => {
                // 그사이 창을 닫고 새로 열었으면 그 창의 일이 아니다.
                if let Some(ob) = self.onboard.as_mut().filter(|o| o.phase == EnrollPhase::Waiting) {
                    ob.phase = EnrollPhase::Done { visible };
                    ob.busy = false;
                }
                self.net.request_refresh();
            }
            Msg::EnrollPending => {
                if let Some(ob) = self.onboard.as_mut().filter(|o| o.phase == EnrollPhase::Waiting) {
                    ob.phase = EnrollPhase::Pending;
                    ob.busy = false;
                }
            }
            Msg::Session(r) => self.on_session(r),
            Msg::Repos(r) => self.on_repos(r),
            Msg::StackRequest(r) => self.on_stack_request(r),
            Msg::Git(g) => self.git = g,
            Msg::Deps(r) => {
                let fixed = self.deps.as_ref().is_some_and(|d| !d.ok()) && r.ok();
                self.deps = Some(r);
                if fixed {
                    self.toast("필요한 프로그램이 모두 준비됐습니다");
                }
                self.update_tray();
            }
            Msg::ShowMain => self.show_main(),
        }
        self.update_tray();
        self.invalidate(m);
    }
}

fn a_is_some(onboard: &Option<Onboard>, view: View) -> bool {
    onboard.is_some() || view == View::Settings
}
