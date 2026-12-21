//! 서버 창구와의 HTTP. Windows 의 WinHTTP 에 맡긴다(TLS 포함) — 별도 네트워크 의존성을 두지 않는다.

use std::ffi::c_void;

use serde::de::DeserializeOwned;
use windows::core::PCWSTR;
use windows::Win32::Networking::WinHttp::*;

use crate::util::{wide, wipe_wide};

const MAX_BODY: usize = 4 * 1024 * 1024;

pub struct Response {
    pub status: u32,
    pub body: Vec<u8>,
}

#[derive(Debug, Clone, PartialEq)]
pub enum ApiError {
    /// 401 — 토큰이 없거나 틀렸거나 폐기됨. 재시도하지 않는다.
    Unauthorized,
    /// 401 `signer_pending` — 이 토큰과 함께 보낸 키가 승인을 기다린다 (명세 v0.11 끝 항목).
    SignerPending,
    /// 401 `signer_declined` — 이 토큰과 함께 보낸 키의 요청이 거부됐다.
    SignerDeclined,
    /// 그 밖의 상태 코드와 본문의 `error` 값.
    Http(u32, Option<String>),
    /// 연결 실패·시간 초과 등.
    Network(String),
    /// 응답을 읽지 못함.
    Parse(String),
}

impl ApiError {
    pub fn message(&self) -> String {
        match self {
            ApiError::Unauthorized => "토큰 확인 필요".into(),
            ApiError::SignerPending => "관리자 승인 대기".into(),
            ApiError::SignerDeclined => "등록 요청이 거부됨".into(),
            ApiError::Http(503, _) => "서버가 아직 준비 중".into(),
            ApiError::Http(502, _) => "서버가 꺼져 있음".into(),
            ApiError::Http(code, Some(e)) => format!("서버 응답 {code} ({e})"),
            ApiError::Http(code, None) => format!("서버 응답 {code}"),
            ApiError::Network(e) => format!("연결 실패: {e}"),
            ApiError::Parse(e) => format!("응답을 읽지 못함: {e}"),
        }
    }
}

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

struct Url {
    secure: bool,
    host: String,
    port: u16,
    path: String,
}

fn parse_url(url: &str) -> Result<Url, String> {
    let (secure, rest) = if let Some(r) = url.strip_prefix("https://") {
        (true, r)
    } else if let Some(r) = url.strip_prefix("http://") {
        (false, r)
    } else {
        return Err("주소는 https:// 로 시작해야 합니다".into());
    };
    let (authority, path) = match rest.find('/') {
        Some(i) => (&rest[..i], &rest[i..]),
        None => (rest, "/"),
    };
    let (host, port) = match authority.rsplit_once(':') {
        Some((h, p)) => (h, p.parse::<u16>().map_err(|_| "포트가 올바르지 않습니다".to_string())?),
        None => (authority, if secure { 443 } else { 80 }),
    };
    if host.is_empty() {
        return Err("주소에 호스트가 없습니다".into());
    }
    // 토큰과 계정 정보가 지나가므로 평문 HTTP 는 이 PC 안(시험용)에서만 허용한다.
    if !secure && host != "127.0.0.1" && host != "localhost" {
        return Err("http 주소는 이 PC(localhost)에서만 쓸 수 있습니다".into());
    }
    Ok(Url { secure, host: host.to_string(), port, path: path.to_string() })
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

/// 요청 하나를 보내고 응답을 끝까지 읽는다. `receive_timeout_ms` 는 응답을 기다리는 시간.
pub fn request(method: &str, url: &str, bearer: Option<&str>, json_body: Option<&[u8]>, receive_timeout_ms: i32) -> Result<Response, String> {
    let u = parse_url(url)?;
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

fn error_code(body: &[u8]) -> Option<String> {
    serde_json::from_slice::<crate::api::ErrorBody>(body).ok().and_then(|e| e.error)
}

/// 조회 요청. `path` 는 `/status` 처럼 기준 주소 뒤에 붙는 부분.
pub fn get_json<T: DeserializeOwned>(base: &str, path: &str, token: &str, receive_timeout_ms: i32) -> Result<T, ApiError> {
    let url = format!("{}{}", base.trim_end_matches('/'), path);
    let r = request("GET", &url, Some(token), None, receive_timeout_ms).map_err(ApiError::Network)?;
    match r.status {
        200 => serde_json::from_slice(&r.body).map_err(|e| ApiError::Parse(e.to_string())),
        401 => Err(unauthorized(&r.body)),
        code => Err(ApiError::Http(code, error_code(&r.body))),
    }
}

/// `401` 의 본문으로 까닭을 가른다. 상태 코드는 늘 `401` 이라 옛 서버와 섞여도 된다.
fn unauthorized(body: &[u8]) -> ApiError {
    match error_code(body).as_deref() {
        Some("signer_pending") => ApiError::SignerPending,
        Some("signer_declined") => ApiError::SignerDeclined,
        _ => ApiError::Unauthorized,
    }
}

/// 관리 요청의 결과 (명세 6.14).
pub enum ManageOutcome {
    /// 200 이면 본문(OTP 켜기의 `begin`), 202 면 `None` (결과는 사건으로 온다).
    Accepted(Option<serde_json::Value>),
    /// 서버가 준 오류 코드 (`session_required`, `signature_required`, `weak_password` …).
    Rejected(u32, String),
}

/// `POST /manage/*`. 관리 세션으로 부른다. 본문에 비밀번호가 들어 있을 수 있으므로 호출한 쪽에서 보낸 뒤 지운다.
pub fn post_manage(base: &str, path: &str, session: &str, body: &[u8]) -> Result<ManageOutcome, ApiError> {
    let url = format!("{}{}", base.trim_end_matches('/'), path);
    let r = request("POST", &url, Some(session), Some(body), 30_000).map_err(ApiError::Network)?;
    match r.status {
        200 => serde_json::from_slice(&r.body).map(|v| ManageOutcome::Accepted(Some(v))).map_err(|e| ApiError::Parse(e.to_string())),
        202 => Ok(ManageOutcome::Accepted(None)),
        status => match error_code(&r.body) {
            Some(code) => Ok(ManageOutcome::Rejected(status, code)),
            None if status == 401 => Ok(ManageOutcome::Rejected(401, "session_required".into())),
            None => Err(ApiError::Http(status, None)),
        },
    }
}

/// 키 등록 요청의 결과.
pub enum EnrollOutcome {
    Accepted(crate::api::EnrollAccepted),
    /// 서버가 준 오류 코드 (`otp_required`, `invalid_credentials` …).
    Rejected(u32, String),
}

/// `POST /signers`. 본문에는 비밀번호가 들어 있으므로 호출한 쪽에서 보낸 뒤 지운다.
pub fn post_signer(base: &str, body: &[u8]) -> Result<EnrollOutcome, ApiError> {
    let url = format!("{}/signers", base.trim_end_matches('/'));
    let r = request("POST", &url, None, Some(body), 30_000).map_err(ApiError::Network)?;
    if r.status == 202 || r.status == 200 {
        let a: crate::api::EnrollAccepted = serde_json::from_slice(&r.body).map_err(|e| ApiError::Parse(e.to_string()))?;
        return Ok(EnrollOutcome::Accepted(a));
    }
    match error_code(&r.body) {
        Some(code) => Ok(EnrollOutcome::Rejected(r.status, code)),
        None => Err(ApiError::Http(r.status, None)),
    }
}

/// 기기 이름 확인 요청의 결과.
pub enum NameCheckOutcome {
    Checked(crate::api::NameCheck),
    /// 서버가 준 오류 코드. 이 창구가 없는 옛 서버는 `404`(`not_found`)다.
    Rejected(u32, String),
}

/// `POST /signers/check` (명세 5.1). 본문에는 비밀번호가 들어 있으므로 호출한 쪽에서 보낸 뒤 지운다.
pub fn post_signer_check(base: &str, body: &[u8]) -> Result<NameCheckOutcome, ApiError> {
    let url = format!("{}/signers/check", base.trim_end_matches('/'));
    let r = request("POST", &url, None, Some(body), 30_000).map_err(ApiError::Network)?;
    if r.status == 200 {
        let c: crate::api::NameCheck = serde_json::from_slice(&r.body).map_err(|e| ApiError::Parse(e.to_string()))?;
        return Ok(NameCheckOutcome::Checked(c));
    }
    match error_code(&r.body) {
        Some(code) => Ok(NameCheckOutcome::Rejected(r.status, code)),
        None if r.status == 404 => Ok(NameCheckOutcome::Rejected(404, "not_found".into())),
        None => Err(ApiError::Http(r.status, None)),
    }
}

/// 로그인 요청의 결과.
pub enum SessionOutcome {
    Accepted(crate::api::SessionAccepted),
    /// 서버가 준 오류 코드 (`otp_required`, `otp_invalid` …).
    Rejected(u32, String),
}

/// `POST /session`. 계정(+OTP)으로 부른다.
/// 이 PC 의 조회 토큰(`sgt_…`)이 있으면 같이 보낸다. 서버는 등록된 기기의 로그인을 계정 단위 시도 제한에서
/// 빼 준다 — 남이 틀린 비밀번호를 계속 보내 계정을 잠가도 이 PC 에서는 로그인된다.
/// 본문에는 비밀번호가 들어 있으므로 호출한 쪽에서 보낸 뒤 지운다.
pub fn post_session(base: &str, device_token: Option<&str>, body: &[u8]) -> Result<SessionOutcome, ApiError> {
    let url = format!("{}/session", base.trim_end_matches('/'));
    let r = request("POST", &url, device_token, Some(body), 30_000).map_err(ApiError::Network)?;
    if r.status == 200 {
        let a: crate::api::SessionAccepted = serde_json::from_slice(&r.body).map_err(|e| ApiError::Parse(e.to_string()))?;
        return Ok(SessionOutcome::Accepted(a));
    }
    match error_code(&r.body) {
        Some(code) => Ok(SessionOutcome::Rejected(r.status, code)),
        None => Err(ApiError::Http(r.status, None)),
    }
}

/// 스택 요청의 결과.
pub enum StackOutcome {
    /// 202: 접수됐다. 결과는 사건(`stack_added` 등)으로 온다.
    Accepted,
    /// 서버가 준 오류 코드 (`session_required`, `invalid_name` …).
    Rejected(u32, String),
}

/// 관리 세션(`sgs_…`)으로 보내는 요청: `/stacks` 아래의 요청들, `/deploys/approve`, `/session/end`.
/// `path` 는 `net::StackOp` 가 정한 경로이거나 `/session/end` 여야 한다.
pub fn post_with_session(base: &str, path: &str, session: &str, body: &[u8]) -> Result<StackOutcome, ApiError> {
    let url = format!("{}{}", base.trim_end_matches('/'), path);
    let r = request("POST", &url, Some(session), Some(body), 30_000).map_err(ApiError::Network)?;
    if r.status == 202 || r.status == 200 {
        return Ok(StackOutcome::Accepted);
    }
    match error_code(&r.body) {
        Some(code) => Ok(StackOutcome::Rejected(r.status, code)),
        None => Err(ApiError::Http(r.status, None)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn urls() {
        let u = parse_url("https://example.com/ops/v1/status").unwrap();
        assert!(u.secure && u.host == "example.com" && u.port == 443 && u.path == "/ops/v1/status");
        let u = parse_url("http://127.0.0.1:8765/ops/v1/events?wait=0").unwrap();
        assert!(!u.secure && u.port == 8765 && u.path == "/ops/v1/events?wait=0");
        assert!(parse_url("http://example.com/ops/v1").is_err());
        assert!(parse_url("ftp://x").is_err());
    }
}
