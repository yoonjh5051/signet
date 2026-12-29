//! 키 다루기. 키 만들기와 서명은 운영체제의 OpenSSH(`ssh-keygen`)에 맡긴다.
//!
//! 암호는 명령줄 인자로 넘기지 않는다. `SSH_ASKPASS` 로 중계 프로그램을 지정하고,
//! 중계 프로그램이 한 번만 쓸 수 있는 번호표(nonce)로 트레이 앱에서 암호를 받아 간다.

use std::path::{Path, PathBuf};
use std::process::{Command, Output};

use crate::paths;
use crate::util::run_hidden;

pub const NONCE_ENV: &str = "SIGNET_ASKPASS_NONCE";

/// 쓸 `ssh-keygen`. 고르는 규칙은 [`crate::deps::keygen_exe`].
pub fn keygen_exe() -> PathBuf {
    crate::deps::keygen_exe()
}

/// 공개 키 파일 경로.
pub fn pub_path(key: &str) -> String {
    if key.to_lowercase().ends_with(".pub") {
        key.to_string()
    } else {
        format!("{key}.pub")
    }
}

/// 개인 키 파일 경로.
pub fn priv_path(key: &str) -> String {
    if key.to_lowercase().ends_with(".pub") {
        key[..key.len() - 4].to_string()
    } else {
        key.to_string()
    }
}

/// 두 경로가 같은 키를 가리키는지 (`.pub` 유무, 구분자, 대소문자 무시).
pub fn same_key(a: &str, b: &str) -> bool {
    let canon = |p: &str| {
        let p = priv_path(p);
        let full = std::fs::canonicalize(&p).map(|c| c.to_string_lossy().to_string()).unwrap_or(p);
        paths::normalize(full.trim_start_matches(r"\\?\"))
    };
    !a.is_empty() && !b.is_empty() && canon(a) == canon(b)
}

#[derive(Clone, Debug, Default)]
pub struct KeyInfo {
    /// `SHA256:…`
    pub fingerprint: String,
    /// `ssh-ed25519` 등.
    pub key_type: String,
    pub comment: String,
    /// `.pub` 파일의 한 줄. 서버에 등록할 때 보낸다.
    pub public_line: String,
}

/// 공개 키 파일에서 지문과 종류를 읽는다.
pub fn key_info(key: &str) -> Result<KeyInfo, String> {
    let pubfile = pub_path(key);
    let text = std::fs::read_to_string(&pubfile).map_err(|_| format!("공개 키 파일을 읽지 못했습니다: {pubfile}"))?;
    let line = text.lines().map(str::trim).find(|l| !l.is_empty() && !l.starts_with('#')).unwrap_or("").to_string();
    let mut parts = line.splitn(3, ' ');
    let key_type = parts.next().unwrap_or("").to_string();
    let _blob = parts.next().unwrap_or("");
    let comment = parts.next().unwrap_or("").to_string();
    if key_type.is_empty() || _blob.is_empty() {
        return Err("공개 키 파일의 형식이 올바르지 않습니다".into());
    }
    let out = run_hidden(Command::new(keygen_exe()).args(["-l", "-E", "sha256", "-f", &pubfile])).map_err(|e| format!("ssh-keygen을 실행하지 못했습니다: {e}"))?;
    if !out.status.success() {
        return Err(String::from_utf8_lossy(&out.stderr).trim().to_string());
    }
    let fp = String::from_utf8_lossy(&out.stdout).split_whitespace().nth(1).unwrap_or("").to_string();
    if !fp.starts_with("SHA256:") {
        return Err("지문을 읽지 못했습니다".into());
    }
    Ok(KeyInfo { fingerprint: fp, key_type, comment, public_line: line })
}

/// 보안 키(FIDO)에 든 키.
const SECURITY_KEY: &str = "sk-ssh-ed25519@openssh.com";

/// 이 종류의 키를 쓸 수 없으면 그 까닭. 서버는 ed25519 와 보안 키의 ed25519 를 받는다.
pub fn refused_type(key_type: &str) -> Option<String> {
    match key_type {
        "ssh-ed25519" => None,
        // macOS 에 든 ssh-keygen 은 보안 키를 다루지 못한다. 받아 두면 서명할 때마다 실패한다.
        SECURITY_KEY if cfg!(target_os = "macos") => Some("macOS에 든 ssh-keygen은 보안 키(sk-ssh-ed25519)로 서명하지 못합니다. 보안 키가 아닌 ed25519 키를 고르세요.".into()),
        SECURITY_KEY => None,
        _ => Some(format!("서버에는 ed25519 키만 등록할 수 있습니다. 이 키는 {key_type}입니다.")),
    }
}

fn with_askpass(mut cmd: Command, nonce: &str) -> Command {
    cmd.env("SSH_ASKPASS", paths::relay_exe())
        .env("SSH_ASKPASS_REQUIRE", "force")
        .env(NONCE_ENV, nonce)
        // 에이전트에 올라가 있는 키로 암호 없이 서명되는 일이 없게 한다.
        // 변수를 지우면 Windows 의 ssh-keygen 은 기본 에이전트 파이프를 찾아간다. 없는 곳을 가리켜 둔다.
        .env("SSH_AUTH_SOCK", "none");
    cmd
}

/// 암호가 맞는지 확인한다: 개인 키를 열어 공개 키를 뽑아 본다.
pub fn check_passphrase(key: &str, nonce: &str) -> Result<bool, String> {
    let mut cmd = Command::new(keygen_exe());
    cmd.args(["-y", "-f", &priv_path(key)]);
    let out = run_hidden(&mut with_askpass(cmd, nonce)).map_err(|e| format!("ssh-keygen을 실행하지 못했습니다: {e}"))?;
    if out.status.success() {
        return Ok(true);
    }
    let err = String::from_utf8_lossy(&out.stderr).to_string();
    if is_wrong_passphrase(&err) {
        Ok(false)
    } else {
        Err(err.trim().to_string())
    }
}

/// 암호 없이 열리는 키인지.
pub fn has_no_passphrase(key: &str) -> bool {
    let mut cmd = Command::new(keygen_exe());
    cmd.args(["-y", "-P", "", "-f", &priv_path(key)]);
    cmd.env_remove("SSH_ASKPASS");
    run_hidden(&mut cmd).map(|o| o.status.success()).unwrap_or(false)
}

pub fn is_wrong_passphrase(stderr: &str) -> bool {
    stderr.contains("incorrect passphrase")
}

/// `ssh-keygen` 으로 서명한다. 인자는 부르는 쪽이 만든다(git 이 넘긴 것을 그대로 받지 않는다). 암호는 번호표로 받아 간다.
pub fn sign(args: &[String], cwd: &Path, nonce: &str) -> std::io::Result<Output> {
    let mut cmd = Command::new(keygen_exe());
    cmd.args(args).current_dir(cwd);
    run_hidden(&mut with_askpass(cmd, nonce))
}

/// 새 ed25519 키를 만든다. 암호는 번호표로 받아 간다(두 번 묻는다).
pub fn generate(key: &str, comment: &str, nonce: &str) -> Result<(), String> {
    if Path::new(key).exists() || Path::new(&pub_path(key)).exists() {
        return Err("같은 이름의 키 파일이 이미 있습니다".into());
    }
    let relay = paths::relay_exe();
    if !relay.is_file() {
        return Err(format!("암호를 넘기는 프로그램이 없습니다: {}", relay.display()));
    }
    if let Some(dir) = Path::new(key).parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let mut cmd = Command::new(keygen_exe());
    cmd.args(["-q", "-t", "ed25519", "-C", comment, "-f", key]);
    let out = run_hidden(&mut with_askpass(cmd, nonce)).map_err(|e| format!("ssh-keygen을 실행하지 못했습니다: {e}"))?;
    if !out.status.success() {
        return Err(String::from_utf8_lossy(&out.stderr).trim().to_string());
    }
    // ssh-keygen 은 암호를 받지 못해도 암호 없는 키를 만들고 성공으로 끝난다. 그런 키는 남기지 않는다.
    if has_no_passphrase(key) {
        let _ = std::fs::remove_file(key);
        let _ = std::fs::remove_file(pub_path(key));
        return Err("암호를 넘기지 못해 암호 없는 키가 만들어졌습니다. 그 키는 지웠습니다. 다시 시도하세요".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paths() {
        assert_eq!(pub_path("C:/k/git_signing"), "C:/k/git_signing.pub");
        assert_eq!(pub_path("C:/k/git_signing.pub"), "C:/k/git_signing.pub");
        assert_eq!(priv_path("C:/k/git_signing.pub"), "C:/k/git_signing");
        #[cfg(windows)]
        assert!(same_key("C:/k/Git_Signing.pub", r"c:\k\git_signing"));
        assert!(same_key("/k/git_signing.pub", "/k/git_signing"));
        assert!(!same_key("C:/k/a", "C:/k/b"));
        assert!(!same_key("", ""));
        assert!(refused_type("ssh-ed25519").is_none() && refused_type("ssh-rsa").is_some());
        assert_eq!(refused_type(SECURITY_KEY).is_some(), cfg!(target_os = "macos"));
    }

    /// 암호를 넘기지 못하면 키를 남기지 않는다: 중계 프로그램이 없을 때와, 있지만 돌지 않을 때.
    #[test]
    fn no_key_without_passphrase() {
        let relay = paths::relay_exe();
        if relay.exists() || Command::new(keygen_exe()).arg("-?").output().is_err() {
            eprintln!("건너뜀: {}", relay.display());
            return;
        }
        let dir = std::env::temp_dir().join(format!("signet-test-{}", crate::util::random_hex(6)));
        let key = dir.join("key").to_string_lossy().to_string();
        assert!(generate(&key, "test", "nonce").unwrap_err().contains("프로그램이 없습니다"));
        std::fs::write(&relay, b"not a program").unwrap();
        let out = generate(&key, "test", "nonce");
        let _ = std::fs::remove_file(&relay);
        let left = Path::new(&key).exists() || Path::new(&pub_path(&key)).exists();
        let _ = std::fs::remove_dir_all(&dir);
        assert!(out.is_err() && !left, "{out:?}");
    }
}
