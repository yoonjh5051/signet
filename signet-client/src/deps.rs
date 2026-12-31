//! 이 앱에 필요한 외부 프로그램이 있는지, 쓸 수 있는 버전인지 확인한다.
//!
//! - git: 2.34 이상. 그보다 낮으면 `gpg.format=ssh` 서명을 모른다.
//! - OpenSSH(`ssh-keygen`): 8.1 이상. 그보다 낮으면 `ssh-keygen -Y sign` 이 없다.
//!   Windows 10 의 옛 버전(7.7)이 여기에 걸린다.
//!
//! macOS 의 GUI 앱은 셸의 PATH 를 물려받지 않으므로 git 은 정해진 자리에서 찾는다.
//! Windows 에서 설치 직후에는 이 프로세스의 PATH 가 옛 값이어서, git 은 흔히 설치되는 곳도 찾아본다.

use std::path::{Path, PathBuf};
use std::process::Command;

use crate::util::run_hidden;

pub const GIT_MIN: (u32, u32) = (2, 34);
pub const SSH_MIN: (u32, u32) = (8, 1);

/// macOS 에서 OpenSSH 는 시스템에 들어 있어, 버전이 낮으면 macOS 를 올려야 한다.
#[cfg(not(windows))]
pub const OPENSSH_DOWNLOAD: &str = "https://support.apple.com/macos/upgrade";
#[cfg(not(windows))]
pub const GIT_DOWNLOAD: &str = "https://git-scm.com/download/mac";

/// Windows 기능 "OpenSSH 클라이언트"의 이름. 관리자 권한으로 `Add-WindowsCapability` 에 넘긴다.
#[cfg(windows)]
pub const OPENSSH_CAPABILITY: &str = "OpenSSH.Client~~~~0.0.1.0";
#[cfg(windows)]
pub const GIT_DOWNLOAD: &str = "https://git-scm.com/download/win";
#[cfg(windows)]
pub const OPENSSH_DOWNLOAD: &str = "https://github.com/PowerShell/Win32-OpenSSH/releases";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Dep {
    Git,
    OpenSsh,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Health {
    Ok,
    Missing,
    /// 있지만 버전이 낮다.
    TooOld,
}

#[derive(Clone, Debug)]
pub struct Tool {
    pub health: Health,
    /// 찾은 실행 파일.
    pub path: Option<String>,
    /// 사람이 읽는 버전 이름 (`2.47.1`, `9.5p1`). 알아내지 못하면 없다.
    pub version: Option<String>,
}

impl Tool {
    pub fn ok(&self) -> bool {
        self.health == Health::Ok
    }
}

#[derive(Clone, Debug)]
pub struct Report {
    pub git: Tool,
    pub ssh: Tool,
    /// winget 이 있으면 git 을 그것으로 설치한다 (Windows).
    pub winget: bool,
}

impl Report {
    pub fn ok(&self) -> bool {
        self.git.ok() && self.ssh.ok()
    }

    pub fn tool(&self, d: Dep) -> &Tool {
        match d {
            Dep::Git => &self.git,
            Dep::OpenSsh => &self.ssh,
        }
    }
}

/// `git version 2.47.1.windows.1` → (2, 47).
pub fn parse_git_version(s: &str) -> Option<(u32, u32, String)> {
    let v = s.trim().strip_prefix("git version ")?.split_whitespace().next()?;
    let mut it = v.split('.');
    let major = it.next()?.parse().ok()?;
    let minor = it.next()?.parse().ok()?;
    let shown: String = v.split(".windows").next().unwrap_or(v).to_string();
    Some((major, minor, shown))
}

/// `OpenSSH_for_Windows_9.5p1, LibreSSL 3.8.2` 또는 `OpenSSH_8.6p1 ...` → (9, 5, "9.5p1").
pub fn parse_openssh_version(s: &str) -> Option<(u32, u32, String)> {
    let start = s.find("OpenSSH_")? + "OpenSSH_".len();
    let rest = &s[start..];
    let rest = rest.strip_prefix("for_Windows_").unwrap_or(rest);
    let v: String = rest.chars().take_while(|c| !c.is_whitespace() && *c != ',').collect();
    let mut it = v.split(['.', 'p']);
    let major = it.next()?.parse().ok()?;
    let minor = it.next()?.parse().ok()?;
    Some((major, minor, v))
}

fn at_least(v: (u32, u32), min: (u32, u32)) -> bool {
    v >= min
}

// ───────────────────────── git ─────────────────────────

static GIT_EXE: std::sync::RwLock<Option<PathBuf>> = std::sync::RwLock::new(None);

/// git 을 부를 때 쓸 이름. PATH 에 없고 흔한 설치 위치에서 찾았으면 그 경로.
#[cfg(windows)]
pub fn git_exe() -> PathBuf {
    GIT_EXE.read().ok().and_then(|g| g.clone()).unwrap_or_else(|| PathBuf::from("git"))
}

/// 부를 git. `git` 이라는 이름으로는 부르지 않는다: 명령줄 도구가 없는 Mac 에서는 부를 때마다 설치 창이 뜬다.
/// 아직 찾지 않았으면(확인이 끝나기 전에 온 서명 요청) 지금 찾고, 없으면 실행이 실패하는 경로를 준다.
#[cfg(not(windows))]
pub fn git_exe() -> PathBuf {
    if let Some(p) = GIT_EXE.read().ok().and_then(|g| g.clone()) {
        return p;
    }
    let found = git_candidates().into_iter().find(|p| p.is_file());
    if let (Some(p), Ok(mut g)) = (&found, GIT_EXE.write()) {
        *g = Some(p.clone());
    }
    found.unwrap_or_else(|| PathBuf::from("/var/empty/git"))
}

/// 터미널에서 흔히 쓰는 순서: Homebrew, 그다음 Xcode 명령줄 도구.
/// `/usr/bin/git` 은 명령줄 도구가 없으면 실행만 해도 설치 창을 띄운다. 도구가 있을 때만 후보에 넣는다.
#[cfg(not(windows))]
fn git_candidates() -> Vec<PathBuf> {
    let mut v = vec![PathBuf::from("/opt/homebrew/bin/git"), PathBuf::from("/usr/local/bin/git")];
    if run_hidden(Command::new("/usr/bin/xcode-select").arg("-p")).is_ok_and(|o| o.status.success()) {
        v.push(PathBuf::from("/usr/bin/git"));
    }
    v
}

#[cfg(windows)]
fn git_candidates() -> Vec<PathBuf> {
    let mut v = Vec::new();
    for var in ["ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"] {
        if let Some(d) = std::env::var_os(var) {
            v.push(PathBuf::from(d).join("Git").join("cmd").join("git.exe"));
        }
    }
    if let Some(d) = std::env::var_os("LOCALAPPDATA") {
        v.push(PathBuf::from(d).join("Programs").join("Git").join("cmd").join("git.exe"));
    }
    v
}

fn git_version(exe: &Path) -> Option<String> {
    let out = run_hidden(Command::new(exe).arg("--version")).ok()?;
    out.status.success().then(|| String::from_utf8_lossy(&out.stdout).to_string())
}

fn check_git() -> Tool {
    // PATH 의 git 이 먼저다. 없으면 흔히 설치되는 곳 (막 설치해서 PATH 가 옛 값일 때).
    // macOS 에서는 PATH 의 git 이 설치 창을 띄우는 것일 수 있어 바로 후보를 본다.
    let mut found = if cfg!(windows) { git_version(Path::new("git")).map(|v| (PathBuf::from("git"), v)) } else { None };
    if found.is_none() {
        found = git_candidates().into_iter().filter(|p| p.is_file()).find_map(|p| git_version(&p).map(|v| (p, v)));
    }
    if let Ok(mut g) = GIT_EXE.write() {
        *g = found.as_ref().map(|(p, _)| p.clone()).filter(|p| p.as_os_str() != "git");
    }
    let Some((path, text)) = found else {
        return Tool { health: Health::Missing, path: None, version: None };
    };
    let path = (path.as_os_str() != "git").then(|| path.to_string_lossy().to_string());
    match parse_git_version(&text) {
        Some((ma, mi, shown)) => Tool { health: if at_least((ma, mi), GIT_MIN) { Health::Ok } else { Health::TooOld }, path, version: Some(shown) },
        // 버전을 읽지 못했으면 막지 않는다.
        None => Tool { health: Health::Ok, path, version: None },
    }
}

// ───────────────────────── OpenSSH ─────────────────────────

/// 쓸 `ssh-keygen.exe`. 따로 설치한 Win32-OpenSSH(Program Files)가 있으면 그것을, 없으면 Windows 기본(System32).
/// Windows 10 의 기본 버전은 서명을 못 하는 7.7 일 수 있어서, 새로 깐 쪽을 먼저 본다.
#[cfg(windows)]
pub fn keygen_exe() -> PathBuf {
    for var in ["ProgramW6432", "ProgramFiles"] {
        if let Some(d) = std::env::var_os(var) {
            let p = PathBuf::from(d).join("OpenSSH").join("ssh-keygen.exe");
            if p.is_file() {
                return p;
            }
        }
    }
    system_keygen()
}

#[cfg(windows)]
fn system_keygen() -> PathBuf {
    let root = std::env::var_os("SystemRoot").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(r"C:\Windows"));
    root.join("System32").join("OpenSSH").join("ssh-keygen.exe")
}

/// 쓸 `ssh-keygen`: macOS 에 든 것만 쓴다. 키 암호를 받아 가는 프로그램이라, 관리자 권한 없이 바꿔치기할 수 있는
/// 자리(Homebrew 등)의 것은 쓰지 않는다.
#[cfg(not(windows))]
pub fn keygen_exe() -> PathBuf {
    PathBuf::from("/usr/bin/ssh-keygen")
}

fn check_ssh() -> Tool {
    let keygen = keygen_exe();
    if !keygen.is_file() {
        return Tool { health: Health::Missing, path: None, version: None };
    }
    let path = Some(keygen.to_string_lossy().to_string());
    // 버전은 같은 폴더의 ssh 가 알려 준다 (`ssh -V` 는 stderr 에 쓴다).
    let ssh = keygen.with_file_name(format!("ssh{}", crate::paths::EXE));
    let text = run_hidden(Command::new(&ssh).arg("-V")).ok().map(|o| format!("{}{}", String::from_utf8_lossy(&o.stderr), String::from_utf8_lossy(&o.stdout)));
    if let Some((ma, mi, shown)) = text.as_deref().and_then(parse_openssh_version) {
        let health = if at_least((ma, mi), SSH_MIN) { Health::Ok } else { Health::TooOld };
        return Tool { health, path, version: Some(shown) };
    }
    // ssh 가 없으면 `-Y` 를 아는지만 본다. 옛 버전은 "illegal option -- Y".
    let probe = run_hidden(Command::new(&keygen).arg("-Y")).ok().map(|o| String::from_utf8_lossy(&o.stderr).to_lowercase()).unwrap_or_default();
    let old = probe.contains("illegal option") || probe.contains("unknown option");
    Tool { health: if old { Health::TooOld } else { Health::Ok }, path, version: None }
}

fn has_winget() -> bool {
    cfg!(windows) && run_hidden(Command::new("winget").arg("--version")).map(|o| o.status.success()).unwrap_or(false)
}

/// 모두 확인한다. 프로그램을 몇 개 실행하므로 UI 스레드에서 부르지 않는다.
pub fn check() -> Report {
    Report { git: check_git(), ssh: check_ssh(), winget: has_winget() }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn git_versions() {
        assert_eq!(parse_git_version("git version 2.47.1.windows.1\n"), Some((2, 47, "2.47.1".into())));
        assert_eq!(parse_git_version("git version 2.34.0"), Some((2, 34, "2.34.0".into())));
        assert_eq!(parse_git_version("git version 2.33.1.windows.1").map(|v| at_least((v.0, v.1), GIT_MIN)), Some(false));
        assert_eq!(parse_git_version("git version 2.54.0 (Apple Git-157)"), Some((2, 54, "2.54.0".into())));
        assert_eq!(parse_git_version("nope"), None);
    }

    #[test]
    fn openssh_versions() {
        assert_eq!(parse_openssh_version("OpenSSH_for_Windows_9.5p1, LibreSSL 3.8.2\r\n"), Some((9, 5, "9.5p1".into())));
        assert_eq!(parse_openssh_version("OpenSSH_for_Windows_7.7p1, LibreSSL 2.6.5"), Some((7, 7, "7.7p1".into())));
        assert_eq!(parse_openssh_version("OpenSSH_8.6p1, OpenSSL 1.1.1"), Some((8, 6, "8.6p1".into())));
        assert_eq!(parse_openssh_version("OpenSSH_10.5p1, LibreSSL 3.3.6"), Some((10, 5, "10.5p1".into())));
        assert!(!at_least((7, 7), SSH_MIN));
        assert!(at_least((8, 1), SSH_MIN));
        assert_eq!(parse_openssh_version("ssh: command not found"), None);
    }
}
