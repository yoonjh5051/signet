//! 키와 잠금: 암호 창, 서명 요청과 승인 서명의 처리.

use signet::ipc::Response;
use signet::signlog::{self, Kind, Outcome, SignRecord};
use signet::sshkey;
use signet::util::{self, now_unix, Secret};

use crate::manage::ApproveJob;
use crate::signing::{self, SignJob, SignResult};
use crate::tray::{Level, TrayState};
use crate::win;

use super::{post, App, EditId, Msg, Prompt, View, WinKind};

impl App {
    // ── 키와 잠금 ──

    pub fn unlocked(&self) -> bool {
        self.vault.is_unlocked()
    }

    pub fn key_name(&self) -> String {
        let p = &self.settings.key_path;
        if p.is_empty() {
            return String::new();
        }
        std::path::Path::new(p).file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_else(|| p.clone())
    }

    pub(super) fn load_key(&mut self) {
        let path = self.settings.key_path.clone();
        *self.key_path.lock().unwrap() = path.clone();
        if path.is_empty() {
            self.key = None;
            self.key_error = None;
            return;
        }
        std::thread::spawn(move || {
            let info = sshkey::key_info(&path);
            let no_passphrase = info.is_ok() && sshkey::has_no_passphrase(&path);
            post(Msg::KeyLoaded { path, info, no_passphrase });
        });
    }

    pub fn lock(&mut self) {
        self.vault.lock();
        self.update_tray();
        self.invalidate(WinKind::Main);
    }

    pub(super) fn update_tray(&mut self) {
        let state = if !self.alerts.is_empty() || self.unread_critical() > 0 {
            TrayState::Alert
        } else if self.unlocked() {
            TrayState::Unlocked
        } else {
            TrayState::Locked
        };
        let tip = if self.unlocked() { "Signet · 잠금 해제됨" } else { "Signet · 잠김" };
        self.tray.update(state, tip);
    }

    /// 암호 창을 띄운다. 풀려 있을 때는 창 없이 바로 서명하므로, 이 창은 잠금을 풀 때만 뜬다.
    pub(super) fn open_prompt(&mut self, job: Option<Box<SignJob>>, error: Option<String>) {
        self.prompt = Some(Prompt { job, approve: None, error, busy: false, signing: false, locks: 0 });
        self.show_prompt();
    }

    /// 관리 요청에 붙일 승인에 서명하는 창. 풀려 있어도 암호를 묻는다: 승인 하나하나를 사람이 확인하게 한다.
    pub(crate) fn open_approve(&mut self, job: ApproveJob) {
        if self.prompt.is_some() {
            self.toast("서명 창이 이미 떠 있습니다");
            return;
        }
        self.prompt = Some(Prompt { job: None, approve: Some(Box::new(job)), error: None, busy: false, signing: false, locks: 0 });
        self.show_prompt();
    }

    fn show_prompt(&mut self) {
        let Some(height) = self.prompt.as_ref().map(crate::dialogs::prompt_height) else { return };
        self.set_edit(WinKind::Prompt, EditId::PromptPass, "");
        if let Some(h) = self.hwnd(WinKind::Prompt) {
            win::place_prompt(h, 440.0, height);
            win::show(h, true);
        }
        self.focus_edit(WinKind::Prompt, EditId::PromptPass);
        self.invalidate(WinKind::Prompt);
    }

    pub(super) fn close_prompt(&mut self) {
        self.prompt = None;
        self.set_edit(WinKind::Prompt, EditId::PromptPass, "");
        if let Some(h) = self.hwnd(WinKind::Prompt) {
            win::hide(h);
        }
    }

    /// 기다리는 서명 요청이 있으면 다음 것을 처리한다.
    pub(super) fn pump_jobs(&mut self) {
        if self.signing {
            return;
        }
        if let Some(p) = &mut self.prompt {
            // 손으로 잠금 해제 창을 띄워 둔 사이에 요청이 오면 그 창에 요청을 싣는다 (승인 서명 창에는 싣지 않는다).
            if p.job.is_none() && p.approve.is_none() && !p.busy {
                if let Some(job) = self.jobs.pop_front() {
                    self.open_prompt(Some(job), None);
                }
            }
            return;
        }
        let Some(job) = self.jobs.pop_front() else { return };
        match self.vault.secret() {
            // 커밋도 태그도 아닌 내용은 풀려 있어도 묻는다. git 이 평소에 보내는 것이 아니다.
            None => self.open_prompt(Some(job), None),
            Some(_) if job.payload.kind == Kind::Other => self.open_prompt(Some(job), None),
            // 풀려 있으면 어느 브랜치든 묻지 않고 서명한다. 알림으로 알린다(on_sign_done).
            Some(secret) => {
                self.signing = true;
                signing::run_sign(job, secret, self.vault.clone());
            }
        }
    }

    fn record(&mut self, job: &SignJob, outcome: Outcome, object: Option<String>) {
        let rec = SignRecord {
            at: util::iso_utc(now_unix()),
            repo: job.repo.toplevel.clone(),
            branch: job.repo.branch.clone(),
            kind: job.payload.kind,
            subject: job.payload.subject.clone(),
            object: object.clone(),
            fingerprint: self.key.as_ref().map(|k| k.fingerprint.clone()),
            outcome,
        };
        signlog::append(&rec);
        if let Some(o) = object {
            self.signed.insert(o);
        }
        self.follow_new_rows(View::SignLog, self.sign_log.len(), 1);
        self.sign_log.push(rec);
    }

    pub(super) fn on_approve_signed(&mut self, result: Result<String, String>, wrong_pass: bool, secret: Secret) {
        drop(secret);
        let Some(p) = &mut self.prompt else { return };
        if p.approve.is_none() {
            return;
        }
        p.busy = false;
        match result {
            Ok(sig) => {
                let job = p.approve.take();
                self.close_prompt();
                if let Some(job) = job {
                    self.approve_signed(*job, sig);
                }
                self.pump_jobs();
            }
            Err(_) if wrong_pass => {
                p.error = Some("암호가 맞지 않습니다.".into());
                self.focus_edit(WinKind::Prompt, EditId::PromptPass);
                self.invalidate(WinKind::Prompt);
            }
            Err(e) => {
                let job = p.approve.take();
                self.close_prompt();
                if let Some(job) = job {
                    let why = format!("{}: 승인에 서명하지 못했습니다. {e}", job.label());
                    self.approve_failed(*job, why);
                }
                self.pump_jobs();
            }
        }
    }

    pub(super) fn on_sign_done(&mut self, r: SignResult) {
        self.signing = false;
        // 이 서명을 시작한 암호 창. 창 없이 서명하는 사이에 승인 창이나 잠금 해제 창이 떴을 수 있고, 그 창은 건드리지 않는다.
        let from_prompt = self.prompt.as_ref().is_some_and(|p| p.signing);
        if r.code == 0 {
            // 서명하는 사이에 잠갔으면 그대로 둔다.
            if let Some(p) = self.prompt.as_ref().filter(|p| p.signing) {
                if !self.unlocked() {
                    self.vault.unlock(r.secret, p.locks);
                }
            }
            self.last_use = now_unix();
            if !from_prompt && self.settings.notify_silent_sign {
                let what = if r.job.payload.subject.is_empty() { r.job.payload.kind.label().to_string() } else { r.job.payload.subject.clone() };
                let repo = std::path::Path::new(&r.job.repo.toplevel).file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
                self.tray.notify("Signet: 서명했습니다", &format!("{repo} · {what}"), Level::Info);
            }
            self.record(&r.job, Outcome::Signed, r.object);
            let _ = r.job.reply.send(Response::Signed { code: 0, stdout: r.stdout, stderr: r.stderr });
            if from_prompt {
                self.close_prompt();
            }
        } else if r.wrong_pass {
            // 보관해 둔 암호가 더는 맞지 않으면(키가 바뀜) 잠근다. 암호 창에 방금 친 것이 틀렸을 때는
            // 보관해 둔 암호와 상관없으므로 풀린 것을 그대로 둔다.
            if !from_prompt {
                self.vault.lock();
            }
            if from_prompt || self.prompt.is_none() {
                self.open_prompt(Some(Box::new(r.job)), Some("암호가 맞지 않습니다.".into()));
            } else {
                // 다른 창이 떠 있다. 그 창이 끝나면 이 요청의 암호를 묻는다.
                self.jobs.push_front(Box::new(r.job));
                self.pump_jobs();
            }
            self.update_tray();
            self.invalidate(WinKind::Main);
            return;
        } else {
            self.record(&r.job, Outcome::Failed, None);
            let _ = r.job.reply.send(Response::Signed { code: r.code, stdout: r.stdout, stderr: r.stderr });
            if from_prompt {
                self.close_prompt();
            }
        }
        self.update_tray();
        self.invalidate(WinKind::Main);
        self.pump_jobs();
    }

    pub(super) fn prompt_submit(&mut self) {
        let Some(p) = &mut self.prompt else { return };
        if p.busy {
            return;
        }
        let secret = Secret::new(self.wins[WinKind::Prompt as usize].as_ref().map(|w| w.edit_text(EditId::PromptPass)).unwrap_or_default());
        if secret.is_empty() {
            p.error = Some("암호를 입력하세요.".into());
            self.invalidate(WinKind::Prompt);
            return;
        }
        p.busy = true;
        p.error = None;
        p.locks = self.vault.locks();
        if let Some(job) = &p.approve {
            signing::run_approve(self.settings.key_path.clone(), job.payload.clone(), secret, self.vault.clone());
            self.set_edit(WinKind::Prompt, EditId::PromptPass, "");
            self.invalidate(WinKind::Prompt);
            return;
        }
        match p.job.take() {
            Some(job) => {
                p.signing = true;
                self.signing = true;
                signing::run_sign(job, secret, self.vault.clone());
            }
            None => signing::run_check(self.settings.key_path.clone(), secret, self.vault.clone()),
        }
        self.set_edit(WinKind::Prompt, EditId::PromptPass, "");
        self.invalidate(WinKind::Prompt);
    }

    pub(super) fn prompt_cancel(&mut self) {
        let Some(p) = &mut self.prompt else { return };
        if p.busy {
            return;
        }
        let approving = p.approve.take();
        if let Some(job) = p.job.take() {
            self.record(&job, Outcome::Denied, None);
            let _ = job.reply.send(Response::Denied { message: "서명 요청을 거부했습니다.".into() });
        }
        self.close_prompt();
        if let Some(job) = approving {
            let why = format!("{}: 승인을 취소했습니다.", job.label());
            self.approve_failed(*job, why);
        }
        self.invalidate(WinKind::Main);
        self.pump_jobs();
    }
}
