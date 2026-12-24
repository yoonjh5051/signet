//! 조회 토큰 보관. Windows 자격 증명 관리자에만 두고 파일·로그에 남기지 않는다.

use windows::core::{PCWSTR, PWSTR};
use windows::Win32::Security::Credentials::{
    CredDeleteW, CredFree, CredReadW, CredWriteW, CREDENTIALW, CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC,
};

use crate::settings::default_server;
use crate::util::wide;

/// 빌드에 넣은 서버의 토큰을 두는 이름. 주소가 붙지 않아서, 빌드의 서버가 바뀌면 다른 서버의 토큰을 가리키게 된다.
const PLAIN: &str = "signet:ops-token";

/// 자격 증명 이름. 기본 서버가 아니면(시험용) 주소를 붙여 따로 둔다.
fn target(server_url: &str) -> String {
    if !default_server().is_empty() && server_url == default_server() {
        PLAIN.to_string()
    } else {
        format!("{PLAIN}:{server_url}")
    }
}

/// 자격 증명에 적어 둔 서버 주소(`note`)가 지금 서버와 맞는가. 예전 판이 저장한 것에는 주소가 없고, 그것은 받는다.
fn bound_to(note: Option<&str>, server_url: &str) -> bool {
    note.is_none_or(|n| n.is_empty() || n == server_url)
}

pub fn save_token(server_url: &str, token: &str) -> Result<(), String> {
    let mut name = wide(&target(server_url));
    let mut user = wide("signet");
    // 어느 서버의 토큰인지 같이 적는다. 읽을 때 지금 서버와 견줘, 다른 서버의 토큰을 보내지 않는다.
    let mut note = wide(server_url);
    let mut blob = token.as_bytes().to_vec();
    let cred = CREDENTIALW {
        Type: CRED_TYPE_GENERIC,
        TargetName: PWSTR(name.as_mut_ptr()),
        Comment: PWSTR(note.as_mut_ptr()),
        CredentialBlobSize: blob.len() as u32,
        CredentialBlob: blob.as_mut_ptr(),
        Persist: CRED_PERSIST_LOCAL_MACHINE,
        UserName: PWSTR(user.as_mut_ptr()),
        ..Default::default()
    };
    let r = unsafe { CredWriteW(&cred, 0) };
    blob.iter_mut().for_each(|b| *b = 0);
    r.map_err(|e| format!("자격 증명 관리자에 저장하지 못했습니다: {}", e.message()))
}

pub fn load_token(server_url: &str) -> Option<String> {
    let name = wide(&target(server_url));
    unsafe {
        let mut p: *mut CREDENTIALW = std::ptr::null_mut();
        CredReadW(PCWSTR(name.as_ptr()), CRED_TYPE_GENERIC, None, &mut p).ok()?;
        let c = &*p;
        let note = if c.Comment.is_null() { None } else { c.Comment.to_string().ok() };
        if !bound_to(note.as_deref(), server_url) {
            // 다른 서버에서 받은 토큰이 이 이름에 남아 있다. 보내지 않고 지운다.
            CredFree(p as *const _);
            let _ = CredDeleteW(PCWSTR(name.as_ptr()), CRED_TYPE_GENERIC, None);
            return None;
        }
        let bytes = std::slice::from_raw_parts(c.CredentialBlob, c.CredentialBlobSize as usize);
        let token = String::from_utf8(bytes.to_vec()).ok();
        CredFree(p as *const _);
        token.filter(|t| !t.is_empty())
    }
}

/// 고정된 서버가 바뀌었을 때 예전 서버의 토큰을 지운다.
///
/// 예전 빌드에서는 그 서버가 기본 서버라서 토큰이 주소 없는 이름에 들어 있다. 지금 빌드는 그 이름을 새 서버의
/// 것으로 읽으므로, 주소를 붙인 이름만 지우면 예전 서버의 토큰이 남아 새 서버로 간다. 두 이름을 다 지운다.
pub fn forget_server(old_url: &str) {
    for name in [PLAIN.to_string(), format!("{PLAIN}:{old_url}")] {
        let name = wide(&name);
        unsafe {
            let _ = CredDeleteW(PCWSTR(name.as_ptr()), CRED_TYPE_GENERIC, None);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn token_of_another_server_is_not_used() {
        let here = "https://a.example/ops/v1";
        assert!(bound_to(None, here)); // 예전 판이 저장한 것
        assert!(bound_to(Some(""), here));
        assert!(bound_to(Some(here), here));
        assert!(!bound_to(Some("https://b.example/ops/v1"), here));
    }
}
