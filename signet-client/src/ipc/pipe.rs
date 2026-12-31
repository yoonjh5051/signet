//! Windows: 이름 있는 파이프. 현재 사용자만 열 수 있게 만들고, 다른 PC 에서의 접속은 받지 않는다.

use std::fs::{File, OpenOptions};
use std::io;
use std::os::windows::io::FromRawHandle;
use std::time::{Duration, Instant};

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

use super::Server;
use crate::util::wide;

const PIPE_ACCESS_DUPLEX: u32 = 0x0000_0003;
const FILE_FLAG_FIRST_PIPE_INSTANCE: u32 = 0x0008_0000;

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
        // 데이터 폴더를 따로 준 실행(테스트용)은 파이프도 따로 쓴다. 평소에 떠 있는 앱과 섞이지 않게.
        Ok(home) if !home.is_empty() => format!(r"\\.\pipe\signet-{sid}-{}", super::profile_tag(&home)),
        _ => format!(r"\\.\pipe\signet-{sid}"),
    }
}

pub(super) fn connect() -> io::Result<File> {
    let name = pipe_name();
    let started = Instant::now();
    loop {
        match OpenOptions::new().read(true).write(true).open(&name) {
            Ok(f) => return Ok(f),
            // 231 = 모든 파이프 인스턴스가 사용 중. 잠깐 뒤에 다시 연다.
            Err(e) if e.raw_os_error() == Some(231) && started.elapsed() < Duration::from_secs(3) => {
                std::thread::sleep(Duration::from_millis(40));
            }
            Err(e) => return Err(e),
        }
    }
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

/// 이미 다른 트레이 앱이 떠 있으면 오류를 돌려준다.
pub(super) fn listen(server: Server) -> io::Result<()> {
    let first = SendHandle(create_instance(true)?);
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
            server.spawn(move || {
                let conn = conn;
                unsafe { File::from_raw_handle(conn.0 .0) }
            }, |file| {
                use std::os::windows::io::AsRawHandle;
                let raw = HANDLE(file.as_raw_handle());
                unsafe {
                    let _ = FlushFileBuffers(raw);
                    let _ = DisconnectNamedPipe(raw);
                }
            });
        }
    });
    Ok(())
}
