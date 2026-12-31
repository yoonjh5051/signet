//! 파일 위치. 키·토큰·기록은 저장소 밖(사용자 폴더)에 둔다.

use std::path::PathBuf;

/// 실행 파일 이름의 꼬리.
#[cfg(windows)]
pub const EXE: &str = ".exe";
#[cfg(not(windows))]
pub const EXE: &str = "";

/// 사용자의 홈 폴더.
fn home() -> Option<PathBuf> {
    std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" }).filter(|h| !h.is_empty()).map(PathBuf::from)
}

#[cfg(windows)]
fn base_dir() -> Option<PathBuf> {
    std::env::var_os("LOCALAPPDATA").map(PathBuf::from).or_else(|| home().map(|h| h.join("AppData").join("Local")))
}

#[cfg(target_os = "macos")]
fn base_dir() -> Option<PathBuf> {
    home().map(|h| h.join("Library").join("Application Support"))
}

/// 폴더를 만든다. 서명 기록과 소켓이 놓이므로 macOS 에서는 이 사용자만 열 수 있게 한다
/// (Windows 의 사용자 폴더는 처음부터 그렇다).
fn create_private(dir: &std::path::Path) {
    let _ = std::fs::create_dir_all(dir);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = std::fs::set_permissions(dir, std::fs::Permissions::from_mode(0o700));
    }
}

/// 설정과 기록을 두는 폴더: `%LOCALAPPDATA%\signet`, macOS 는 `~/Library/Application Support/signet`.
/// 테스트할 때는 환경 변수 `SIGNET_HOME` 으로 바꿀 수 있다.
pub fn data_dir() -> PathBuf {
    let dir = match std::env::var_os("SIGNET_HOME") {
        Some(h) if !h.is_empty() => PathBuf::from(h),
        _ => base_dir().unwrap_or_else(|| PathBuf::from(".")).join("signet"),
    };
    create_private(&dir);
    dir
}

pub fn settings_file() -> PathBuf {
    data_dir().join("settings.json")
}

pub fn state_file() -> PathBuf {
    data_dir().join("state.json")
}

pub fn sign_log_file() -> PathBuf {
    data_dir().join("sign-log.jsonl")
}

/// 사용자의 `.ssh` 폴더.
pub fn ssh_dir() -> PathBuf {
    home().unwrap_or_else(|| PathBuf::from(".")).join(".ssh")
}

/// 이 실행 파일이 있는 폴더.
pub fn exe_dir() -> Option<PathBuf> {
    std::env::current_exe().ok().and_then(|p| p.parent().map(PathBuf::from))
}

/// Windows 의 System32 폴더.
#[cfg(windows)]
pub fn system_dir() -> PathBuf {
    let mut buf = [0u16; 260];
    let n = unsafe { windows::Win32::System::SystemInformation::GetSystemDirectoryW(Some(&mut buf)) } as usize;
    if n > 0 && n < buf.len() {
        return PathBuf::from(String::from_utf16_lossy(&buf[..n]));
    }
    std::env::var_os("SystemRoot").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(r"C:\Windows")).join("System32")
}

fn sibling(name: &str) -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.join(name)))
        .unwrap_or_else(|| PathBuf::from(name))
}

/// `gpg.ssh.program` 에 등록되는 중계 프로그램. 트레이 앱과 같은 폴더에 있다.
pub fn relay_exe() -> PathBuf {
    sibling(&format!("signet-sign{EXE}"))
}

pub fn tray_exe() -> PathBuf {
    sibling(&format!("signet{EXE}"))
}

/// macOS 앱 묶음(`….app`) 안에서 도는 것이면 그 묶음의 경로.
#[cfg(target_os = "macos")]
pub fn bundle() -> Option<PathBuf> {
    let dir = exe_dir()?;
    let app = dir.parent()?.parent()?;
    (dir.ends_with("Contents/MacOS") && app.extension().is_some_and(|e| e == "app")).then(|| app.to_path_buf())
}

/// git 설정에 적는 형태(`/` 구분).
pub fn to_git_path(p: &std::path::Path) -> String {
    let s = p.to_string_lossy();
    if cfg!(windows) {
        s.replace('\\', "/")
    } else {
        s.into_owned()
    }
}

/// 경로 비교용: 끝의 구분자를 뗀다. macOS 의 디스크는 대소문자를 가리게 만들 수도 있어 글자는 그대로 둔다.
#[cfg(not(windows))]
pub fn normalize(p: &str) -> String {
    p.trim_end_matches('/').to_string()
}

/// 경로 비교용: 구분자와 대소문자를 맞춘다.
#[cfg(windows)]
pub fn normalize(p: &str) -> String {
    let mut s = p.replace('/', "\\").to_lowercase();
    while s.ends_with('\\') {
        s.pop();
    }
    s
}
