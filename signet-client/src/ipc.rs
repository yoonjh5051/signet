//! 중계 프로그램 ↔ 트레이 앱 사이의 통신. 이름 있는 파이프, 한 줄에 JSON 하나.
//!
//! 파이프는 현재 사용자만 열 수 있게 만들고, 다른 PC 에서의 접속은 받지 않는다.

use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::windows::io::FromRawHandle;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use windows::core::{PCWSTR, PWSTR};
use windows::Win32::Foundation::{CloseHandle, LocalFree, ERROR_PIPE_CONNECTED, HANDLE, HLOCAL, INVALID_HANDLE_VALUE};
use windows::Win32::Security::Authorization::{ConvertSidToStringSidW, ConvertStringSecurityDescriptorToSecurityDescriptorW};
use windows::Win32::Security::{GetTokenInformation, TokenUser, PSECURITY_DESCRIPTOR, SECURITY_ATTRIBUTES, TOKEN_QUERY, TOKEN_USER};
use windows::Win32::Storage::FileSystem::{FlushFileBuffers, FILE_FLAGS_AND_ATTRIBUTES};
use windows::Win32::System::Pipes::{
    ConnectNamedPipe, CreateNamedPipeW, DisconnectNamedPipe, NAMED_PIPE_MODE, PIPE_READMODE_BYTE, PIPE_REJECT_REMOTE_CLIENTS,
    PIPE_TYPE_BYTE, PIPE_UNLIMITED_INSTANCES, PIPE_WAIT,
};
use windows::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};

use crate::util::wide;

const PIPE_ACCESS_DUPLEX: u32 = 0x0000_0003;
const FILE_FLAG_FIRST_PIPE_INSTANCE: u32 = 0x0008_0000;
const MAX_LINE: usize = 1024 * 1024;
/// 한 번에 붙들고 있을 연결 수. 요청을 보내지 않고 붙어만 있는 프로그램이 스레드를 끝없이 늘리지 못하게 한다.
const MAX_CONNECTIONS: usize = 64;
/// 그중 끝나기를 기다리는 서명 요청의 수. 서명 하나는 도중에 암호를 묻는 연결(`Askpass`)을 하나 더 쓴다.
/// 서명이 자리를 다 채우면 그 연결이 거절돼 아무 서명도 끝나지 않으므로, 연결 수보다 훨씬 적게 둔다.
const MAX_SIGNS: usize = 16;

/// 자리 하나. 버려지면 돌려준다.
struct Slot(std::sync::Arc<std::sync::atomic::AtomicUsize>);

impl Slot {
    fn take(count: &std::sync::Arc<std::sync::atomic::AtomicUsize>, max: usize) -> Option<Slot> {
        let slot = Slot(count.clone());
        (count.fetch_add(1, std::sync::atomic::Ordering::SeqCst) < max).then_some(slot)
    }
}

impl Drop for Slot {
    fn drop(&mut self) {
        self.0.fetch_sub(1, std::sync::atomic::Ordering::SeqCst);
    }
}

/// 요청 하나를 처리한다. 서명 요청만 `signs` 의 자리를 쓴다.
fn answer(req: Request, signs: &std::sync::Arc<std::sync::atomic::AtomicUsize>, handler: &dyn Fn(Request) -> Response) -> Response {
    let _slot = if matches!(req, Request::Sign { .. }) {
        match Slot::take(signs, MAX_SIGNS) {
            Some(s) => Some(s),
            None => return Response::Error { message: BUSY.into() },
        }
    } else {
        None
    };
    handler(req)
}

const BUSY: &str = "서명 요청이 너무 많이 열려 있습니다. 잠시 뒤에 다시 하세요.";

#[derive(Serialize, Deserialize, Debug)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Request {
    /// git 이 넘긴 서명 요청.
    Sign { cwd: String, args: Vec<String> },
    /// `ssh-keygen` 이 암호를 물을 때. 번호표가 맞아야 답한다.
    Askpass { nonce: String },
    /// 창을 앞으로 가져온다 (앱을 한 번 더 실행했을 때).
    Show,
    Ping,
}

#[derive(Serialize, Deserialize, Debug)]
#[serde(tag = "result", rename_all = "snake_case")]
pub enum Response {
    /// 서명을 시도했다. `ssh-keygen` 의 결과를 그대로 돌려준다.
    Signed { code: i32, stdout: String, stderr: String },
    /// 이 앱이 맡은 키가 아니다. 중계 프로그램이 `ssh-keygen` 을 그대로 실행한다.
    Passthrough,
    /// 사용자가 거부했거나 잠금을 풀지 않았다.
    Denied { message: String },
    Secret { value: String },
    Ok,
    Error { message: String },
}

/// 현재 사용자의 SID 문자열.
pub fn user_sid() -> Option<String> {
    unsafe {
        let mut token = HANDLE::default();
        OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token).ok()?;
        let mut len = 0u32;
        let _ = GetTokenInformation(token, TokenUser, None, 0, &mut len);
        // TOKEN_USER 의 정렬을 맞추려고 u64 로 잡는다.
        let mut buf = vec![0u64; (len as usize).div_ceil(8).max(1)];
        let r = GetTokenInformation(token, TokenUser, Some(buf.as_mut_ptr() as *mut _), len, &mut len);
        let _ = CloseHandle(token);
        r.ok()?;
        let tu = &*(buf.as_ptr() as *const TOKEN_USER);
        let mut s = PWSTR::null();
        ConvertSidToStringSidW(tu.User.Sid, &mut s).ok()?;
        let out = s.to_string().ok();
        LocalFree(Some(HLOCAL(s.0 as *mut _)));
        out
    }
}

pub fn pipe_name() -> String {
    let sid = user_sid().unwrap_or_else(|| "user".into());
    match std::env::var("SIGNET_HOME") {
        // 자료 폴더를 따로 준 실행(시험용)은 파이프도 따로 쓴다. 평소에 떠 있는 앱과 섞이지 않게.
        Ok(home) if !home.is_empty() => format!(r"\\.\pipe\signet-{sid}-{}", profile_tag(&home)),
        _ => format!(r"\\.\pipe\signet-{sid}"),
    }
}

/// 자료 폴더 경로에서 파이프 이름에 붙일 짧은 꼬리표를 만든다 (FNV-1a, 대소문자·슬래시 방향 무시).
fn profile_tag(home: &str) -> String {
    let mut h: u64 = 0xcbf29ce484222325;
    for b in home.trim_end_matches(['\\', '/']).to_lowercase().replace('/', "\\").bytes() {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    format!("{h:016x}")
}

fn read_line(f: &mut File) -> io::Result<Vec<u8>> {
    let mut line = Vec::new();
    let mut buf = [0u8; 4096];
    loop {
        let n = f.read(&mut buf)?;
        if n == 0 {
            break;
        }
        if let Some(i) = buf[..n].iter().position(|&b| b == b'\n') {
            line.extend_from_slice(&buf[..i]);
            break;
        }
        line.extend_from_slice(&buf[..n]);
        if line.len() > MAX_LINE {
            return Err(io::Error::other("요청이 너무 큽니다"));
        }
    }
    Ok(line)
}

/// 트레이 앱에 요청 하나를 보내고 답을 받는다. 답을 받을 때까지 기다린다(암호 창이 떠 있는 동안 포함).
pub fn call(req: &Request) -> io::Result<Response> {
    let name = pipe_name();
    let started = Instant::now();
    let mut pipe = loop {
        match OpenOptions::new().read(true).write(true).open(&name) {
            Ok(f) => break f,
            // 231 = 모든 파이프 인스턴스가 사용 중. 잠깐 뒤에 다시 연다.
            Err(e) if e.raw_os_error() == Some(231) && started.elapsed() < Duration::from_secs(3) => {
                std::thread::sleep(Duration::from_millis(40));
            }
            Err(e) => return Err(e),
        }
    };
    let mut line = serde_json::to_vec(req).map_err(io::Error::other)?;
    line.push(b'\n');
    pipe.write_all(&line)?;
    line.iter_mut().for_each(|b| *b = 0);
    let mut answer = read_line(&mut pipe)?;
    let parsed = serde_json::from_slice(&answer).map_err(io::Error::other);
    answer.iter_mut().for_each(|b| *b = 0);
    parsed
}

fn create_instance(first: bool) -> io::Result<HANDLE> {
    let sid = user_sid().ok_or_else(|| io::Error::other("사용자 SID를 확인하지 못했습니다"))?;
    // 소유자인 현재 사용자에게만 모든 권한. 그 밖의 계정은 열 수 없다.
    let sddl = wide(&format!("D:P(A;;GA;;;{sid})"));
    let name = wide(&pipe_name());
    unsafe {
        let mut sd = PSECURITY_DESCRIPTOR::default();
        ConvertStringSecurityDescriptorToSecurityDescriptorW(PCWSTR(sddl.as_ptr()), 1, &mut sd, None).map_err(io::Error::other)?;
        let sa = SECURITY_ATTRIBUTES { nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32, lpSecurityDescriptor: sd.0, bInheritHandle: false.into() };
        let mut open = PIPE_ACCESS_DUPLEX;
        if first {
            open |= FILE_FLAG_FIRST_PIPE_INSTANCE;
        }
        let h = CreateNamedPipeW(
            PCWSTR(name.as_ptr()),
            FILE_FLAGS_AND_ATTRIBUTES(open),
            NAMED_PIPE_MODE(PIPE_TYPE_BYTE.0 | PIPE_READMODE_BYTE.0 | PIPE_WAIT.0 | PIPE_REJECT_REMOTE_CLIENTS.0),
            PIPE_UNLIMITED_INSTANCES,
            65536,
            65536,
            0,
            Some(&sa),
        );
        let err = io::Error::last_os_error();
        LocalFree(Some(HLOCAL(sd.0)));
        if h == INVALID_HANDLE_VALUE || h.is_invalid() {
            return Err(err);
        }
        Ok(h)
    }
}

struct SendHandle(HANDLE);
unsafe impl Send for SendHandle {}

/// 요청을 받기 시작한다. 이미 다른 트레이 앱이 떠 있으면 오류를 돌려준다.
/// 요청 하나마다 스레드를 만들어 `handler` 를 부른다(암호 창을 기다리는 동안 다른 요청도 받을 수 있게).
pub fn serve<F>(handler: F) -> io::Result<()>
where
    F: Fn(Request) -> Response + Send + Sync + 'static,
{
    let first = SendHandle(create_instance(true)?);
    let handler = std::sync::Arc::new(handler);
    let active = std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
    let signs = std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
    std::thread::spawn(move || {
        let mut current = first;
        loop {
            let connected = unsafe { ConnectNamedPipe(current.0, None) };
            let ok = match connected {
                Ok(()) => true,
                Err(e) => e.code() == ERROR_PIPE_CONNECTED.to_hresult(),
            };
            let next = loop {
                match create_instance(false) {
                    Ok(h) => break SendHandle(h),
                    Err(_) => std::thread::sleep(Duration::from_millis(200)),
                }
            };
            let conn = std::mem::replace(&mut current, next);
            if !ok {
                unsafe {
                    let _ = CloseHandle(conn.0);
                }
                continue;
            }
            let handler = handler.clone();
            let signs = signs.clone();
            let slot = Slot::take(&active, MAX_CONNECTIONS);
            std::thread::spawn(move || {
                let conn = conn;
                let raw = conn.0;
                let mut file = unsafe { File::from_raw_handle(raw.0) };
                let mut response = if slot.is_none() {
                    Response::Error { message: BUSY.into() }
                } else {
                    match read_line(&mut file).and_then(|l| serde_json::from_slice::<Request>(&l).map_err(io::Error::other)) {
                        Ok(req) => answer(req, &signs, &*handler),
                        Err(e) => Response::Error { message: format!("요청을 읽지 못했습니다: {e}") },
                    }
                };
                if let Ok(mut out) = serde_json::to_vec(&response) {
                    out.push(b'\n');
                    let _ = file.write_all(&out);
                    out.iter_mut().for_each(|b| *b = 0);
                }
                if let Response::Secret { value } = &mut response {
                    crate::util::wipe_string(value);
                }
                unsafe {
                    let _ = FlushFileBuffers(raw);
                    let _ = DisconnectNamedPipe(raw);
                }
                drop(slot);
                // file 이 버려지면서 핸들이 닫힌다.
            });
        }
    });
    Ok(())
}

/// 트레이 앱이 떠 있는지.
pub fn tray_running() -> bool {
    matches!(call(&Request::Ping), Ok(Response::Ok))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 서명이 자리를 다 채워도 암호를 묻는 연결은 받는다. 거절하면 그 서명들이 모두 실패한다.
    #[test]
    fn askpass_is_served_while_signs_are_full() {
        let signs = std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let sign = || Request::Sign { cwd: String::new(), args: Vec::new() };
        let held: Vec<_> = (0..MAX_SIGNS).map(|_| Slot::take(&signs, MAX_SIGNS).unwrap()).collect();
        let ok = |_: Request| Response::Ok;
        assert!(matches!(answer(sign(), &signs, &ok), Response::Error { .. }));
        assert!(matches!(answer(Request::Askpass { nonce: "n".into() }, &signs, &ok), Response::Ok));
        drop(held);
        assert!(matches!(answer(sign(), &signs, &ok), Response::Ok));
        assert_eq!(signs.load(std::sync::atomic::Ordering::SeqCst), 0, "거절하거나 끝낸 것은 자리를 돌려준다");
    }

    #[test]
    fn profile_tag_ignores_case_and_slashes() {
        assert_eq!(profile_tag(r"C:\Temp\Home"), profile_tag("c:/temp/home/"));
        assert_ne!(profile_tag(r"C:\Temp\Home"), profile_tag(r"C:\Temp\Home2"));
        assert_eq!(profile_tag("x").len(), 16);
    }
}
