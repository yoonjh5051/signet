//! 파일 위치. 키·토큰·기록은 저장소 밖(사용자 폴더)에 둔다.

use std::path::PathBuf;

/// 설정과 기록을 두는 폴더: `%LOCALAPPDATA%\signet`.
/// 시험할 때는 환경 변수 `SIGNET_HOME` 으로 바꿀 수 있다.
pub fn data_dir() -> PathBuf {
    let dir = match std::env::var_os("SIGNET_HOME") {
        Some(h) if !h.is_empty() => PathBuf::from(h),
        _ => {
            let base = std::env::var_os("LOCALAPPDATA")
                .map(PathBuf::from)
                .or_else(|| std::env::var_os("USERPROFILE").map(|p| PathBuf::from(p).join("AppData").join("Local")))
                .unwrap_or_else(|| PathBuf::from("."));
            base.join("signet")
        }
    };
    let _ = std::fs::create_dir_all(&dir);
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
    std::env::var_os("USERPROFILE").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(".")).join(".ssh")
}

/// 이 실행 파일이 있는 폴더.
pub fn exe_dir() -> Option<PathBuf> {
    std::env::current_exe().ok().and_then(|p| p.parent().map(PathBuf::from))
}

/// Windows 의 System32 폴더.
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
    sibling("signet-sign.exe")
}

pub fn tray_exe() -> PathBuf {
    sibling("signet.exe")
}

/// git 설정에 적는 형태(`/` 구분).
pub fn to_git_path(p: &std::path::Path) -> String {
    p.to_string_lossy().replace('\\', "/")
}

/// 경로 비교용: 구분자와 대소문자를 맞춘다.
pub fn normalize(p: &str) -> String {
    let mut s = p.replace('/', "\\").to_lowercase();
    while s.ends_with('\\') {
        s.pop();
    }
    s
}
