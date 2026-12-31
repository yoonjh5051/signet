//! 화면에서 온 동작(`Action`)의 처리.

use signet::paths;
use signet::settings;

use crate::net;
use crate::win;

use super::{Action, App, Deferred, DeployLogView, EditId, EnrollPhase, LogState, ObStep, ScrollId, View, WinKind};

impl App {
    // ── 동작 ──

    pub fn toast(&mut self, s: &str) {
        self.toast = Some(s.to_string());
        if let Some(h) = self.hwnd(WinKind::Main) {
            win::start_toast_timer(h);
        }
        self.invalidate(WinKind::Main);
    }

    pub fn clear_toast(&mut self) {
        self.toast = None;
        self.invalidate(WinKind::Main);
    }

    fn navigate(&mut self, v: View) {
        // 관리 화면을 떠나면 관리 세션을 끝낸다 (메모리에만 두고 오래 들고 있지 않는다).
        // 로그인하는 중이거나 입력만 해 둔 것도 거둔다: 비밀번호 칸은 다른 창과 같이 쓴다.
        if self.view == View::Manage && v != View::Manage {
            self.manage_logout(None);
        }
        self.view = v;
        self.deploy_log = None;
        self.scroll.clear();
        match v {
            View::Events => self.mark_events_seen(),
            View::Settings => {
                self.refresh_git();
            }
            View::Manage => self.manage_enter(),
            _ => {}
        }
        self.invalidate(WinKind::Main);
    }

    pub fn action(&mut self, k: WinKind, a: Action) {
        let m = WinKind::Main;
        match a {
            Action::Nav(v) => self.navigate(v),
            Action::OpenStack(name) => {
                if let Some(i) = self.status.as_ref().and_then(|s| s.stacks.iter().position(|st| st.name == name)) {
                    self.selected.insert(View::Stacks, i);
                }
                self.navigate(View::Stacks);
            }
            Action::Manage(a) => self.manage_action(a),
            Action::Select(i) => {
                self.selected.insert(self.view, i);
                self.deploy_log = None;
                self.scroll.remove(&ScrollId::Detail);
            }
            Action::StackAddOpen => self.stack_open(net::StackOp::Add, None),
            Action::StackRemoveOpen(name) => self.stack_open(net::StackOp::Remove, Some(name)),
            Action::StackRedeployOpen(name) => self.stack_open(net::StackOp::Redeploy, Some(name)),
            Action::StackOpOpen(op, name) => self.stack_open(op, Some(name)),
            Action::StackPickTarget(i) => self.stack_pick_target(i),
            Action::StackToggleDown => self.stack_toggle_cleanup(false),
            Action::StackToggleWipe => self.stack_toggle_cleanup(true),
            Action::StackSubmit => self.stack_submit(),
            Action::StackClose => self.stack_close(),
            Action::StackPickRepo(i) => self.stack_pick_repo(i),
            Action::StackPickBranch(b) => self.stack_pick_branch(b),
            Action::OpenUrl(url) => {
                // 서버가 준 값이다. https 주소일 때만 브라우저로 넘긴다.
                if settings::valid_https_url(&url) {
                    self.deferred.push(Deferred::Open(url));
                } else {
                    self.toast("열 수 없는 주소입니다");
                }
            }
            Action::OpenDeployKeys(repo) => {
                // 서버가 준 값을 주소에 넣는다: 저장소 이름으로 쓸 수 있는 글자인지 먼저 본다.
                if settings::valid_repo(&repo) {
                    self.deferred.push(Deferred::Open(format!("https://github.com/{repo}/settings/keys/new")));
                } else {
                    self.toast("저장소 이름을 읽지 못했습니다");
                }
            }
            Action::WinMinimize | Action::WinMaximize | Action::WinClose => {
                if let Some(h) = self.hwnd(k) {
                    win::window_command(h, &a);
                }
            }
            Action::OpenDeployLog(id) => {
                // 서버가 준 번호를 주소에 넣으므로, 번호에 쓰이는 글자만 받는다.
                let safe = !id.is_empty() && id.len() <= 100 && id.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'));
                if safe {
                    self.deploy_log = Some(DeployLogView { id: id.clone(), state: LogState::Loading });
                    self.scroll.remove(&ScrollId::Detail);
                    net::fetch_deploy(self.net.clone(), id);
                } else {
                    self.toast("이 배포 기록은 열 수 없습니다");
                }
            }
            Action::CloseDeployLog => {
                self.deploy_log = None;
                self.scroll.remove(&ScrollId::Detail);
            }
            Action::CopyDeployLog => {
                let log = match &self.deploy_log {
                    Some(DeployLogView { state: LogState::Loaded(d), .. }) => d.log.clone(),
                    _ => None,
                };
                if let (Some(log), Some(h)) = (log, self.hwnd(k)) {
                    win::copy_to_clipboard(h, &log);
                    self.toast("복사했습니다");
                }
            }
            Action::ExportDeployLog => {
                if let Some(DeployLogView { state: LogState::Loaded(d), .. }) = &self.deploy_log {
                    if let Some(log) = d.log_file_text() {
                        self.deferred.push(Deferred::SaveText(d.log_file_name(), log));
                    }
                }
            }
            Action::ToggleLock => {
                if self.unlocked() {
                    self.lock();
                } else if self.settings.key_path.is_empty() {
                    self.toast("먼저 서명 키를 설정하세요");
                } else if self.prompt.is_none() {
                    self.open_prompt(None, None);
                }
            }
            Action::Refresh => {
                self.net.request_refresh();
                self.refresh_git();
                self.toast("새로 고침 중");
            }
            Action::Copy(s) => {
                if let Some(h) = self.hwnd(k) {
                    win::copy_to_clipboard(h, &s);
                }
                self.toast("복사했습니다");
            }
            Action::NotifySettings => self.deferred.push(Deferred::Open(crate::tray::NOTIFY_SETTINGS.into())),
            Action::OpenDataDir => self.deferred.push(Deferred::Open(paths::data_dir().to_string_lossy().to_string())),
            Action::AutoLock(min) => {
                self.settings.auto_lock_minutes = min;
                self.settings.save();
            }
            Action::ToggleSessionLock => {
                self.settings.lock_on_session_lock = !self.settings.lock_on_session_lock;
                self.settings.save();
            }
            Action::ToggleSilentSignNotify => {
                self.settings.notify_silent_sign = !self.settings.notify_silent_sign;
                self.settings.save();
            }
            Action::ToggleSleepLock => {
                self.settings.lock_on_sleep = !self.settings.lock_on_sleep;
                self.settings.save();
            }
            Action::ToggleNotifyInfo => {
                self.settings.notify_info = !self.settings.notify_info;
                self.settings.save();
            }
            Action::ToggleAutostart => {
                win::autostart_set(!self.autostart);
                self.autostart = win::autostart_get();
            }
            Action::Theme(mode) => {
                self.settings.theme = mode;
                self.settings.save();
                self.set_theme(win::theme_for(mode));
            }
            Action::SidebarDrag | Action::ScrollBar(_) => {}
            Action::ToggleCloseToTray => {
                self.settings.close_to_tray = !self.settings.close_to_tray;
                self.settings.save();
            }
            Action::InstallDep(dep) => self.install_dep(dep),
            Action::DepsRecheck => {
                self.refresh_git();
                self.toast("다시 확인하는 중");
            }
            Action::GitGlobal(on) => {
                if let Err(e) = self.git_global(on) {
                    self.toast(&e);
                }
            }
            Action::GitApplySigning => match self.git_apply_signing() {
                Ok(()) => self.toast("git 서명 설정을 적용했습니다"),
                Err(e) => self.toast(&e),
            },
            Action::GitDisableSigning => match self.git_disable_signing() {
                Ok(()) => self.toast("커밋·태그 자동 서명을 껐습니다"),
                Err(e) => self.toast(&e),
            },
            Action::GitRemoveSigning => match self.git_remove_signing() {
                Ok(()) => self.toast("git 서명 설정을 지웠습니다"),
                Err(e) => self.toast(&e),
            },
            Action::Reenroll => {
                if self.key.is_none() {
                    self.toast("먼저 서명 키를 설정하세요");
                } else {
                    self.open_onboard(ObStep::Enroll);
                }
            }
            Action::ChangeKey => self.open_onboard(ObStep::Key),
            Action::ObUseExisting | Action::ObUseNew => {
                if let Some(ob) = &mut self.onboard {
                    ob.use_new = a == Action::ObUseNew;
                    ob.error = None;
                }
                if a == Action::ObUseNew {
                    self.focus_edit(m, EditId::NewPass);
                }
            }
            Action::ObBrowseKey => self.deferred.push(Deferred::PickKey),
            Action::ObKeyNext => self.ob_key_next(),
            Action::ObEnroll => self.ob_enroll(),
            Action::ObRename => self.ob_rename(),
            Action::ObSkip => {
                if self.onboard.as_ref().is_some_and(|o| !o.busy || o.phase == EnrollPhase::Waiting) {
                    self.ob_advance();
                }
            }
            Action::ObClose => {
                if self.onboard.as_ref().is_some_and(|o| o.single && !o.busy) {
                    self.ob_close();
                }
            }
            Action::ObGitSigning => {
                if let Some(ob) = &mut self.onboard {
                    ob.git_signing = !ob.git_signing;
                }
            }
            Action::ObGitRegister => self.ob_git_register(),
            Action::PromptSubmit => self.prompt_submit(),
            Action::PromptCancel => self.prompt_cancel(),
            Action::AlertOpen => {
                let nav = self.alerts.last().and_then(|a| a.nav).unwrap_or(View::Events);
                let tab = self.alerts.last().and_then(|a| a.tab);
                self.dismiss_alerts();
                if self.onboard.is_none() {
                    if nav == View::Manage {
                        self.manage.tab = tab.unwrap_or(crate::manage::Tab::Signers);
                    }
                    if nav == View::Events {
                        // 방금 온 알림을 보러 왔다: 전에 고른 것이 아니라 가장 최근 것을 연다.
                        self.selected.remove(&View::Events);
                    }
                    self.navigate(nav);
                }
                self.show_main();
            }
            Action::AlertDismiss => self.dismiss_alerts(),
        }
        self.invalidate(k);
        self.invalidate(m);
    }

    fn dismiss_alerts(&mut self) {
        self.alerts.clear();
        if let Some(h) = self.hwnd(WinKind::Alert) {
            win::hide(h);
        }
        self.update_tray();
    }
}
