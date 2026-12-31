//! git 연동: 필요한 프로그램 설치, `gpg.ssh.program` 등록, 서명 설정.

use signet::deps;
use signet::git;
use signet::paths;
use signet::settings::Registration;
use signet::sshkey;
use signet::util::now_unix;

use super::{post, App, Deferred, GitState, Msg, RegStatus, SigningState};

/// "적용"이 쓰는 global git 설정. "제거"는 적용하기 전의 값으로 되돌린다.
const SIGNING_KEYS: [&str; 4] = ["gpg.format", "user.signingkey", "commit.gpgsign", "tag.gpgsign"];

impl App {
    // ── git 연동 ──

    pub fn refresh_git(&mut self) {
        self.deps_checked_at = now_unix();
        std::thread::spawn(move || {
            // 먼저 프로그램을 확인한다. 막 설치한 git 이 PATH 에 없으면 여기서 경로를 잡는다.
            post(Msg::Deps(deps::check()));
            let available = git::available();
            let state = GitState {
                loaded: true,
                available,
                global_program: git::config_get("gpg.ssh.program"),
                format: git::config_get("gpg.format"),
                signing_key: git::config_get("user.signingkey"),
                commit_sign: git::config_get("commit.gpgsign"),
                tag_sign: git::config_get("tag.gpgsign"),
            };
            post(Msg::Git(state));
        });
    }

    /// 빠진 프로그램을 설치한다. git 은 macOS 의 설치 창(Xcode 명령줄 도구)으로 하고, 끝나면 tick 이 알아서 다시 확인한다.
    #[cfg(target_os = "macos")]
    pub(super) fn install_dep(&mut self, dep: deps::Dep) {
        let Some(d) = &self.deps else { return };
        match dep {
            deps::Dep::Git if d.git.health == deps::Health::Missing => {
                match std::process::Command::new("/usr/bin/xcode-select").arg("--install").spawn() {
                    Ok(mut child) => {
                        std::thread::spawn(move || child.wait());
                        self.toast("macOS가 명령줄 도구(git) 설치 창을 엽니다. 끝나면 알아서 다시 확인합니다");
                    }
                    Err(_) => {
                        self.deferred.push(Deferred::Open(deps::GIT_DOWNLOAD.into()));
                        self.toast("설치 창을 열지 못해 git 내려받기 페이지를 엽니다");
                    }
                }
            }
            deps::Dep::Git => {
                self.deferred.push(Deferred::Open(deps::GIT_DOWNLOAD.into()));
                self.toast("git 내려받기 페이지를 엽니다");
            }
            deps::Dep::OpenSsh => {
                self.deferred.push(Deferred::Open(deps::OPENSSH_DOWNLOAD.into()));
                self.toast("OpenSSH는 macOS에 들어 있습니다. macOS 업데이트 안내를 엽니다");
            }
        }
    }

    /// 빠진 프로그램을 설치한다. 설치는 사용자가 보는 창에서 하고(진행·동의 질문을 직접 본다), 끝나면 tick 이 알아서 다시 확인한다.
    #[cfg(windows)]
    pub(super) fn install_dep(&mut self, dep: deps::Dep) {
        use std::os::windows::process::CommandExt;
        const CREATE_NEW_CONSOLE: u32 = 0x0000_0010;
        let Some(d) = &self.deps else { return };
        match dep {
            deps::Dep::Git if d.winget => {
                let r = std::process::Command::new("cmd.exe")
                    .args(["/k", "winget", "install", "--id", "Git.Git", "-e", "--source", "winget"])
                    .creation_flags(CREATE_NEW_CONSOLE)
                    .spawn();
                match r {
                    Ok(_) => self.toast("새 창에서 git을 설치합니다. 끝나면 알아서 다시 확인합니다"),
                    Err(_) => {
                        self.deferred.push(Deferred::Open(deps::GIT_DOWNLOAD.into()));
                        self.toast("winget을 실행하지 못해 git 내려받기 페이지를 엽니다");
                    }
                }
            }
            deps::Dep::Git => {
                self.deferred.push(Deferred::Open(deps::GIT_DOWNLOAD.into()));
                self.toast("git 내려받기 페이지를 엽니다");
            }
            deps::Dep::OpenSsh if d.ssh.health == deps::Health::Missing => {
                // Windows 기능이라 관리자 권한이 있어야 켤 수 있다. UAC 창이 뜬다.
                let cmd = format!("-NoProfile -NoExit -Command \"Add-WindowsCapability -Online -Name {}\"", deps::OPENSSH_CAPABILITY);
                // 관리자 권한으로 띄우는 것이라 이름만 주지 않고 Windows 폴더의 것을 전체 경로로 준다.
                let exe = paths::system_dir().join("WindowsPowerShell").join("v1.0").join("powershell.exe");
                self.deferred.push(Deferred::RunAs(exe.to_string_lossy().into_owned(), cmd));
                self.toast("관리자 권한으로 OpenSSH 클라이언트를 켭니다");
            }
            deps::Dep::OpenSsh => {
                // 옛 버전(Windows 10 의 7.7)은 Windows 기능으로 올릴 수 없다. Win32-OpenSSH 를 받아 Program Files 에 깐다.
                self.deferred.push(Deferred::Open(deps::OPENSSH_DOWNLOAD.into()));
                self.toast("OpenSSH 내려받기 페이지를 엽니다 (OpenSSH-Win64.msi)");
            }
        }
    }

    fn reg_status(current: &Option<String>, registered: bool) -> RegStatus {
        let ours = paths::normalize(&paths::to_git_path(&paths::relay_exe()));
        match current {
            Some(v) if paths::normalize(v) == ours => RegStatus::Registered,
            other if registered => RegStatus::Displaced(other.clone()),
            other => RegStatus::NotRegistered(other.clone()),
        }
    }

    pub fn global_reg(&self) -> RegStatus {
        Self::reg_status(&self.git.global_program, self.settings.git.global.is_some())
    }

    /// `gpg.ssh.program` 에 중계 프로그램을 등록한다. 이전 값을 돌려준다.
    fn register() -> Result<Registration, String> {
        let program = paths::to_git_path(&paths::relay_exe());
        if !paths::relay_exe().exists() {
            return Err(format!("signet-sign{0}를 찾지 못했습니다. signet{0}와 같은 폴더에 있어야 합니다.", paths::EXE));
        }
        let current = git::config_get("gpg.ssh.program");
        let previous = current.filter(|v| paths::normalize(v) != paths::normalize(&program));
        git::config_set("gpg.ssh.program", &program)?;
        Ok(Registration { previous, program })
    }

    /// 등록을 해제하고 이전 값으로 되돌린다. 다른 프로그램이 값을 바꿔 놓았으면 건드리지 않는다.
    fn unregister(reg_program: &str, previous: &Option<String>) -> Result<(), String> {
        let current = git::config_get("gpg.ssh.program");
        let ours_now = paths::normalize(&paths::to_git_path(&paths::relay_exe()));
        let is_ours = current.as_deref().is_some_and(|v| {
            let n = paths::normalize(v);
            n == ours_now || n == paths::normalize(reg_program)
        });
        if !is_ours {
            return Ok(());
        }
        match previous {
            Some(p) => git::config_set("gpg.ssh.program", p),
            None => git::config_unset("gpg.ssh.program"),
        }
    }

    pub(super) fn git_global(&mut self, on: bool) -> Result<(), String> {
        if on {
            let mut reg = Self::register()?;
            // 다시 등록하는 경우에는 처음에 저장해 둔 이전 값을 지킨다.
            if let Some(old) = &self.settings.git.global {
                if reg.previous.is_none() || self.global_reg() != RegStatus::Registered {
                    reg.previous = old.previous.clone().or(reg.previous);
                }
            }
            self.settings.git.global = Some(reg);
        } else {
            let reg = self.settings.git.global.clone().unwrap_or_else(|| Registration { previous: None, program: paths::to_git_path(&paths::relay_exe()) });
            Self::unregister(&reg.program, &reg.previous)?;
            self.settings.git.global = None;
        }
        self.settings.save();
        self.refresh_git();
        Ok(())
    }

    pub(super) fn git_apply_signing(&mut self) -> Result<(), String> {
        let key = paths::to_git_path(std::path::Path::new(&sshkey::pub_path(&self.settings.key_path)));
        if self.settings.key_path.is_empty() {
            return Err("먼저 서명 키를 설정하세요".into());
        }
        // 처음 적용할 때만 지금 값을 적어 둔다("켜기"로 다시 켤 때 덮어쓰면 원래 값을 잃는다).
        if self.settings.git.signing_before.is_none() && self.signing_state() == SigningState::None {
            self.settings.git.signing_before = Some(SIGNING_KEYS.iter().map(|k| (k.to_string(), git::config_get(k))).collect());
            self.settings.save();
        }
        git::config_set("gpg.format", "ssh")?;
        git::config_set("user.signingkey", &key)?;
        git::config_set("commit.gpgsign", "true")?;
        git::config_set("tag.gpgsign", "true")?;
        self.refresh_git();
        Ok(())
    }

    /// 커밋·태그 자동 서명만 끈다. `gpg.format`·`user.signingkey` 는 남겨 `git commit -S` 로 한 번씩 서명할 수 있고,
    /// "켜기"로 바로 되돌린다.
    pub(super) fn git_disable_signing(&mut self) -> Result<(), String> {
        git::config_unset("commit.gpgsign")?;
        git::config_unset("tag.gpgsign")?;
        self.refresh_git();
        Ok(())
    }

    /// 앱이 적용한 서명 설정(`gpg.format`·`user.signingkey`·`commit.gpgsign`·`tag.gpgsign`)을 적용하기 전의 값으로 되돌린다.
    /// 그 기록이 없으면 지운다. 다른 키를 가리키는 설정은 이 앱이 한 것이 아니므로 건드리지 않는다.
    pub(super) fn git_remove_signing(&mut self) -> Result<(), String> {
        if self.signing_state() == SigningState::None {
            return Err("이 키로 적용된 git 서명 설정이 없습니다".into());
        }
        let before = self.settings.git.signing_before.clone().unwrap_or_default();
        for key in SIGNING_KEYS {
            match before.iter().find(|(k, _)| k == key).and_then(|(_, v)| v.as_deref()) {
                Some(v) => git::config_set(key, v)?,
                None => git::config_unset(key)?,
            }
        }
        self.settings.git.signing_before = None;
        self.settings.save();
        self.refresh_git();
        Ok(())
    }

    /// git 서명 설정이 이 앱의 키를 가리키는지, 자동 서명이 켜져 있는지.
    pub fn signing_state(&self) -> SigningState {
        let g = &self.git;
        let ours = !self.settings.key_path.is_empty()
            && g.format.as_deref() == Some("ssh")
            && g.signing_key.as_deref().is_some_and(|k| sshkey::same_key(k, &self.settings.key_path));
        match (ours, g.commit_sign.as_deref() == Some("true")) {
            (true, true) => SigningState::On,
            (true, false) => SigningState::Off,
            (false, _) => SigningState::None,
        }
    }
}
