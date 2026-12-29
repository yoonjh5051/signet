//! Windows 자격 증명 관리자.

use windows::core::{PCWSTR, PWSTR};
use windows::Win32::Security::Credentials::{
    CredDeleteW, CredFree, CredReadW, CredWriteW, CREDENTIALW, CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC,
};

use crate::util::wide;

pub(super) fn save(name: &str, note: &str, token: &str) -> Result<(), String> {
    let mut name = wide(name);
    let mut user = wide("signet");
    let mut note = wide(note);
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

/// 토큰과, 같이 적어 둔 서버 주소.
pub(super) fn load(name: &str) -> Option<(String, Option<String>)> {
    let name = wide(name);
    unsafe {
        let mut p: *mut CREDENTIALW = std::ptr::null_mut();
        CredReadW(PCWSTR(name.as_ptr()), CRED_TYPE_GENERIC, None, &mut p).ok()?;
        let c = &*p;
        let note = if c.Comment.is_null() { None } else { c.Comment.to_string().ok() };
        let bytes = std::slice::from_raw_parts(c.CredentialBlob, c.CredentialBlobSize as usize);
        let token = String::from_utf8(bytes.to_vec()).ok();
        CredFree(p as *const _);
        token.map(|t| (t, note))
    }
}

pub(super) fn delete(name: &str) -> Result<(), String> {
    let name = wide(name);
    unsafe { CredDeleteW(PCWSTR(name.as_ptr()), CRED_TYPE_GENERIC, None) }.map_err(|e| e.message())
}
