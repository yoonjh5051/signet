//! 첫 실행 안내의 흐름: 키 고르기, 서버 등록, git 연동.

use signet::paths;
use signet::settings;
use signet::sshkey;
use signet::util::Secret;

use crate::net::{self, EnrollResult};
use crate::signing;

use super::{App, Conn, EditId, EnrollPhase, ObStep, Onboard, WinKind};

impl App {
    // ── 첫 실행 안내 ──

    pub(crate) fn new_onboard(&self, step: ObStep, single: bool) -> Onboard {
        let default_key = paths::ssh_dir().join("git_signing");
        let existing = if !self.settings.key_path.is_empty() {
            self.settings.key_path.clone()
        } else if default_key.exists() {
            default_key.to_string_lossy().to_string()
        } else {
            String::new()
        };
        Onboard {
            step,
            single,
            use_new: existing.is_empty(),
            existing_path: existing,
            new_path: default_key.to_string_lossy().to_string(),
            busy: false,
            error: None,
            need_otp: false,
            phase: EnrollPhase::Idle,
            checked_name: None,
            conflict_name: None,
            replaces: false,
            git_signing: true,
            ask_server: self.settings.server_url.is_empty(),
        }
    }

    pub(super) fn open_onboard(&mut self, step: ObStep) {
        self.onboard = Some(self.new_onboard(step, true));
        self.enter_step(step);
    }

    /// 단계에 들어갈 때 입력 칸을 채운다.
    fn enter_step(&mut self, step: ObStep) {
        let m = WinKind::Main;
        match step {
            ObStep::Key => {
                self.set_edit(m, EditId::NewPass, "");
                self.set_edit(m, EditId::NewPass2, "");
            }
            ObStep::Enroll => {
                let name = if self.settings.device_name.is_empty() { default_device_name() } else { self.settings.device_name.clone() };
                self.set_edit(m, EditId::Device, &name);
                self.set_edit(m, EditId::Password, "");
                self.set_edit(m, EditId::Otp, "");
                let ask = self.onboard.as_ref().is_some_and(|o| o.ask_server);
                self.focus_edit(m, if ask { EditId::ServerUrl } else { EditId::User });
            }
            ObStep::Git => {}
        }
        self.invalidate(m);
    }

    /// 다음 단계로. 한 단계만 연 경우에는 닫는다.
    pub(super) fn ob_advance(&mut self) {
        let Some(ob) = &mut self.onboard else { return };
        ob.error = None;
        ob.busy = false;
        if ob.single {
            return self.ob_close();
        }
        let next = match ob.step {
            ObStep::Key => Some(ObStep::Enroll),
            ObStep::Enroll => Some(ObStep::Git),
            ObStep::Git => None,
        };
        match next {
            Some(s) => {
                ob.step = s;
                self.enter_step(s);
            }
            None => self.ob_close(),
        }
    }

    pub(super) fn ob_close(&mut self) {
        let m = WinKind::Main;
        // 비밀번호·OTP·암호를 입력 칸에 남기지 않는다.
        for id in [EditId::NewPass, EditId::NewPass2, EditId::Password, EditId::Otp] {
            self.set_edit(m, id, "");
        }
        // 입력받은 서버 주소로 등록까지 가지 못했으면 주소를 남기지 않는다. 다음에 다시 묻는다.
        if self.onboard.as_ref().is_some_and(|o| o.ask_server) && !self.net.has_token() {
            self.settings.server_url.clear();
            self.net.set_base("");
        }
        self.onboard = None;
        self.settings.onboarded = true;
        self.settings.save();
        self.net.request_refresh();
        self.invalidate(m);
    }

    pub(super) fn ob_set_error(&mut self, e: impl Into<String>) {
        if let Some(ob) = &mut self.onboard {
            ob.error = Some(e.into());
            ob.busy = false;
        }
        self.invalidate(WinKind::Main);
    }

    pub(super) fn adopt_key(&mut self, path: String) {
        match sshkey::key_info(&path) {
            Err(e) => self.ob_set_error(e),
            Ok(info) if !sshkey::accepted_type(&info.key_type) => {
                self.ob_set_error(format!("서버에는 ed25519 키만 등록할 수 있습니다. 이 키는 {}입니다.", info.key_type))
            }
            Ok(_) => {
                let private = sshkey::priv_path(&path);
                if !std::path::Path::new(&private).exists() {
                    return self.ob_set_error("개인 키 파일을 찾지 못했습니다. 공개 키(.pub)와 같은 폴더에 있어야 합니다.");
                }
                if !sshkey::same_key(&private, &self.settings.key_path) {
                    // 키가 바뀌면 보관하던 암호는 쓸 수 없다.
                    self.vault.lock();
                }
                self.settings.key_path = private;
                self.settings.save();
                self.load_key();
                self.update_tray();
                self.ob_advance();
            }
        }
    }

    pub(super) fn ob_key_next(&mut self) {
        let Some(ob) = &mut self.onboard else { return };
        if ob.busy {
            return;
        }
        ob.error = None;
        if !ob.use_new {
            let path = ob.existing_path.clone();
            if path.is_empty() {
                return self.ob_set_error("키 파일을 고르세요.");
            }
            return self.adopt_key(path);
        }
        let new_path = ob.new_path.clone();
        let p1 = Secret::new(self.edit_text(WinKind::Main, EditId::NewPass));
        let p2 = Secret::new(self.edit_text(WinKind::Main, EditId::NewPass2));
        if p1.is_empty() {
            return self.ob_set_error("키 암호를 입력하세요. 암호 없는 키는 만들 수 없습니다.");
        }
        if p1.expose().chars().count() < 8 {
            return self.ob_set_error("암호는 8자 이상이어야 합니다.");
        }
        if p1.expose() != p2.expose() {
            return self.ob_set_error("암호가 서로 다릅니다.");
        }
        if std::path::Path::new(&new_path).exists() {
            return self.ob_set_error("같은 이름의 키 파일이 이미 있습니다. '기존 키 사용'을 선택하세요.");
        }
        if let Some(ob) = &mut self.onboard {
            ob.busy = true;
        }
        signing::run_keygen(new_path, "git-signing".into(), p1, self.vault.clone());
        self.invalidate(WinKind::Main);
    }

    pub(super) fn ob_enroll(&mut self) {
        let Some(ob) = &self.onboard else { return };
        if ob.busy {
            return;
        }
        if matches!(ob.phase, EnrollPhase::Done { .. } | EnrollPhase::Pending) {
            return self.ob_advance();
        }
        let need_otp = ob.need_otp;
        let ask_server = ob.ask_server;
        let m = WinKind::Main;
        if ask_server {
            // 계정 정보가 가는 곳이라 https 주소만 받는다.
            let url = self.edit_text(m, EditId::ServerUrl).trim().trim_end_matches('/').to_string();
            if !settings::valid_server_url(&url) {
                return self.ob_set_error("서버 주소는 https:// 로 시작하고 /ops/v1 로 끝나야 합니다.");
            }
            if url != self.settings.server_url {
                self.settings.server_url = url;
                self.net.set_base(&self.settings.server_url);
            }
        }
        let name = self.edit_text(m, EditId::Device).trim().to_string();
        let user = self.edit_text(m, EditId::User).trim().to_string();
        let password = Secret::new(self.edit_text(m, EditId::Password));
        let otp = self.edit_text(m, EditId::Otp).trim().to_string();
        let Some(key) = self.key.clone() else {
            return self.ob_set_error("서명 키를 읽는 중입니다. 잠시 후 다시 시도하세요.");
        };
        if !settings::valid_device_name(&name) {
            return self.ob_set_error("기기 이름은 영문, 숫자, . _ - 만 쓸 수 있습니다 (32자 이내, 첫 글자는 영문이나 숫자).");
        }
        if user.is_empty() || password.is_empty() {
            return self.ob_set_error("아이디와 비밀번호를 입력하세요.");
        }
        if need_otp && otp.is_empty() {
            return self.ob_set_error("OTP 코드를 입력하세요.");
        }
        let Some(ob) = &mut self.onboard else { return };
        // 같은 이름이 쓰인다고 알린 뒤 그 이름 그대로 다시 누르면 덮어쓰기로 정한 것이다.
        if ob.phase == EnrollPhase::ConfirmReplace && ob.conflict_name.as_deref() == Some(name.as_str()) {
            ob.checked_name = Some(name.clone());
        }
        ob.busy = true;
        ob.error = None;
        if ob.checked_name.as_deref() != Some(name.as_str()) {
            // 등록하기 전에 이름이 쓰이는지 먼저 묻는다 (명세 5.1). OTP 는 등록에 써야 하므로 보내지 않는다.
            ob.phase = EnrollPhase::Checking;
            ob.conflict_name = None;
            net::check_name(self.net.clone(), user, password, key.public_line, name);
        } else {
            ob.phase = EnrollPhase::Sending;
            net::enroll(self.net.clone(), user, password, need_otp.then_some(otp), key.public_line, name);
        }
        self.invalidate(m);
    }

    pub(super) fn on_name_check(&mut self, name: String, result: net::NameCheckResult) {
        let m = WinKind::Main;
        let Some(ob) = self.onboard.as_mut().filter(|o| o.phase == EnrollPhase::Checking) else { return };
        ob.busy = false;
        ob.phase = EnrollPhase::Idle;
        match result {
            net::NameCheckResult::Free | net::NameCheckResult::OldServer => {
                ob.checked_name = Some(name);
                // 입력 칸을 다시 읽어 그대로 등록한다. 그사이 이름을 바꿨으면 다시 묻는다.
                self.ob_enroll();
            }
            net::NameCheckResult::InUse => {
                ob.conflict_name = Some(name);
                ob.phase = EnrollPhase::ConfirmReplace;
            }
            net::NameCheckResult::Rejected(code) => self.ob_set_error(net::enroll_error_text(&code)),
            net::NameCheckResult::Failed(msg) => self.ob_set_error(msg),
        }
        self.invalidate(m);
    }

    /// 같은 이름의 기기가 있을 때 이름을 바꾸게 한다. 등록을 마친 뒤라면 다른 이름으로 다시 등록한다.
    pub(super) fn ob_rename(&mut self) {
        let m = WinKind::Main;
        let Some(ob) = self.onboard.as_mut().filter(|o| !o.busy) else { return };
        let again = matches!(ob.phase, EnrollPhase::Done { .. } | EnrollPhase::Pending);
        ob.phase = EnrollPhase::Idle;
        ob.error = None;
        ob.checked_name = None;
        ob.conflict_name = None;
        ob.replaces = false;
        if again {
            // 등록할 때 쓴 OTP 코드는 다시 쓸 수 없고, 비밀번호는 이미 지웠다.
            self.set_edit(m, EditId::Password, "");
            self.set_edit(m, EditId::Otp, "");
        }
        self.focus_edit(m, EditId::Device);
        self.invalidate(m);
    }

    pub(super) fn on_enroll(&mut self, r: EnrollResult) {
        let m = WinKind::Main;
        match r {
            EnrollResult::Accepted { name, replaces } => {
                self.settings.device_name = name;
                self.settings.save();
                self.conn = Conn::Connecting;
                self.declined = false;
                self.set_edit(m, EditId::Password, "");
                self.set_edit(m, EditId::Otp, "");
                if let Some(ob) = &mut self.onboard {
                    ob.phase = EnrollPhase::Waiting;
                    ob.replaces = replaces;
                }
            }
            EnrollResult::OtpRequired => {
                if let Some(ob) = &mut self.onboard {
                    ob.need_otp = true;
                    ob.busy = false;
                    ob.phase = EnrollPhase::Idle;
                    ob.error = None;
                }
                self.focus_edit(m, EditId::Otp);
            }
            EnrollResult::Rejected(code) => {
                if code == "otp_invalid" {
                    self.set_edit(m, EditId::Otp, "");
                }
                if let Some(ob) = &mut self.onboard {
                    ob.phase = EnrollPhase::Idle;
                    // OTP 만 틀렸으면 이름은 다시 묻지 않는다. 그 밖의 거절은 처음부터 다시.
                    if code != "otp_invalid" && code != "otp_locked" {
                        ob.checked_name = None;
                    }
                }
                self.ob_set_error(net::enroll_error_text(&code));
            }
            EnrollResult::Failed(msg) => {
                if let Some(ob) = &mut self.onboard {
                    ob.phase = EnrollPhase::Idle;
                }
                self.ob_set_error(msg);
            }
        }
        self.invalidate(m);
    }

    pub(super) fn ob_git_register(&mut self) {
        let Some(ob) = &self.onboard else { return };
        let signing_too = ob.git_signing;
        if let Err(e) = self.git_global(true) {
            return self.ob_set_error(e);
        }
        if signing_too {
            if let Err(e) = self.git_apply_signing() {
                return self.ob_set_error(e);
            }
        }
        self.ob_advance();
    }
}

/// 컴퓨터 이름에서 기기 이름 규칙에 맞는 기본값을 만든다.
fn default_device_name() -> String {
    let raw = std::env::var("COMPUTERNAME").unwrap_or_default().to_lowercase();
    let mut s: String = raw.chars().filter(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-')).take(32).collect();
    while s.starts_with(|c: char| !c.is_ascii_alphanumeric()) {
        s.remove(0);
    }
    if s.is_empty() {
        "dev-pc".into()
    } else {
        s
    }
}
