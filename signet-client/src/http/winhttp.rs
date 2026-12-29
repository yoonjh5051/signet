//! Windows: WinHTTP.

use std::ffi::c_void;

use windows::core::PCWSTR;
use windows::Win32::Networking::WinHttp::*;

use super::{Response, Url, MAX_BODY};
use crate::util::{wide, wipe_wide};

struct Handle(*mut c_void);

impl Drop for Handle {
    fn drop(&mut self) {
        if !self.0.is_null() {
            unsafe {
                let _ = WinHttpCloseHandle(self.0);
            }
        }
    }
}

fn last_error(what: &str) -> String {
    let e = windows::core::Error::from_thread();
    let code = (e.code().0 as u32) & 0xFFFF;
    let hint = match code {
        12002 => "시간 초과",
        12007 => "서버 주소를 찾지 못함",
        12029 => "서버 연결 안 됨",
        12030 => "연결이 끊김",
        12175 => "TLS 인증서 확인 실패",
        _ => "",
    };
    if hint.is_empty() {
        format!("{what} (오류 {code})")
    } else {
        format!("{hint} (오류 {code})")
    }
}

pub(super) fn send(method: &str, u: &Url, bearer: Option<&str>, json_body: Option<&[u8]>, receive_timeout_ms: i32) -> Result<Response, String> {
    unsafe {
        let session = Handle(WinHttpOpen(
            windows::core::w!("signet-client"),
            WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
            PCWSTR::null(),
            PCWSTR::null(),
            0,
        ));
        if session.0.is_null() {
            return Err(last_error("WinHTTP를 열지 못함"));
        }
        let _ = WinHttpSetTimeouts(session.0, 10_000, 10_000, 15_000, receive_timeout_ms);

        let host = wide(&u.host);
        let conn = Handle(WinHttpConnect(session.0, PCWSTR(host.as_ptr()), u.port, 0));
        if conn.0.is_null() {
            return Err(last_error("연결을 만들지 못함"));
        }

        let verb = wide(method);
        let path = wide(&u.path);
        let flags = if u.secure { WINHTTP_FLAG_SECURE } else { WINHTTP_OPEN_REQUEST_FLAGS(0) };
        let req = Handle(WinHttpOpenRequest(
            conn.0,
            PCWSTR(verb.as_ptr()),
            PCWSTR(path.as_ptr()),
            PCWSTR::null(),
            PCWSTR::null(),
            std::ptr::null(),
            flags,
        ));
        if req.0.is_null() {
            return Err(last_error("요청을 만들지 못함"));
        }
        // 토큰이 다른 주소로 따라가지 않도록 리디렉션을 따르지 않는다.
        let _ = WinHttpSetOption(Some(req.0), WINHTTP_OPTION_REDIRECT_POLICY, Some(&WINHTTP_OPTION_REDIRECT_POLICY_NEVER.to_ne_bytes()));

        let mut headers = String::from("Accept: application/json\r\n");
        if json_body.is_some() {
            headers.push_str("Content-Type: application/json\r\n");
        }
        let mut hw: Vec<u16> = headers.encode_utf16().collect();
        if let Some(t) = bearer {
            hw.extend("Authorization: Bearer ".encode_utf16());
            hw.extend(t.encode_utf16());
            hw.extend("\r\n".encode_utf16());
        }
        let (bptr, blen) = match json_body {
            Some(b) => (Some(b.as_ptr() as *const c_void), b.len() as u32),
            None => (None, 0),
        };
        let sent = WinHttpSendRequest(req.0, Some(&hw), bptr, blen, blen, 0);
        wipe_wide(&mut hw);
        if sent.is_err() {
            return Err(last_error("요청을 보내지 못함"));
        }
        if WinHttpReceiveResponse(req.0, std::ptr::null_mut()).is_err() {
            return Err(last_error("응답을 받지 못함"));
        }

        let mut status = 0u32;
        let mut size = 4u32;
        if WinHttpQueryHeaders(
            req.0,
            WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
            PCWSTR::null(),
            Some(&mut status as *mut u32 as *mut c_void),
            &mut size,
            std::ptr::null_mut(),
        )
        .is_err()
        {
            return Err(last_error("상태 코드를 읽지 못함"));
        }

        let mut body = Vec::new();
        let mut buf = [0u8; 8192];
        loop {
            let mut n = 0u32;
            if WinHttpReadData(req.0, buf.as_mut_ptr() as *mut c_void, buf.len() as u32, &mut n).is_err() {
                return Err(last_error("본문을 읽지 못함"));
            }
            if n == 0 {
                break;
            }
            body.extend_from_slice(&buf[..n as usize]);
            if body.len() > MAX_BODY {
                return Err("응답이 너무 큽니다".into());
            }
        }
        Ok(Response { status, body })
    }
}
