//! 조회 토큰 보관. Windows 자격 증명 관리자에만 두고 파일·로그에 남기지 않는다.

use windows::core::{PCWSTR, PWSTR};
use windows::Win32::Security::Credentials::{
    CredDeleteW, CredFree, CredReadW, CredWriteW, CREDENTIALW, CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC,
};

use crate::settings::default_server;
use crate::util::wide;

/// 자격 증명 이름. 기본 서버가 아니면(시험용) 주소를 붙여 따로 둔다.
fn target(server_url: &str) -> String {
    if !default_server().is_empty() && server_url == default_server() {
        "signet:ops-token".to_string()
    } else {
        format!("signet:ops-token:{server_url}")
    }
}

pub fn save_token(server_url: &str, token: &str) -> Result<(), String> {
    let mut name = wide(&target(server_url));
    let mut user = wide("signet");
    let mut blob = token.as_bytes().to_vec();
    let cred = CREDENTIALW {
        Type: CRED_TYPE_GENERIC,
        TargetName: PWSTR(name.as_mut_ptr()),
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
        let bytes = std::slice::from_raw_parts(c.CredentialBlob, c.CredentialBlobSize as usize);
        let token = String::from_utf8(bytes.to_vec()).ok();
        CredFree(p as *const _);
        token.filter(|t| !t.is_empty())
    }
}

pub fn delete_token(server_url: &str) {
    let name = wide(&target(server_url));
    unsafe {
        let _ = CredDeleteW(PCWSTR(name.as_ptr()), CRED_TYPE_GENERIC, None);
    }
}
