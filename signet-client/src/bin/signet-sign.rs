//! `gpg.ssh.program` 에 등록되는 중계 프로그램. git 이 부를 때만 뜬다.
//!
//! - `-Y sign …` 은 트레이 앱에 넘긴다. 트레이 앱이 잠금·확인을 처리하고 `ssh-keygen` 으로 서명한다.
//! - 그 밖의 호출(`find-principals`, `verify` …)은 손대지 않고 `ssh-keygen` 에 그대로 넘긴다.
//! - `ssh-keygen` 이 암호를 물을 때(`SSH_ASKPASS`)도 이 프로그램이 불린다. 일회용 토큰으로 트레이 앱에서 받아 답한다.

use std::io::Write;
use std::process::{exit, Command};
use std::time::{Duration, Instant};

use signet::ipc::{self, Request, Response};
use signet::util::wipe_string;
use signet::{paths, signlog, sshkey};

fn main() {
    if let Ok(nonce) = std::env::var(sshkey::NONCE_ENV) {
        askpass(nonce);
    }
    let args: Vec<String> = std::env::args().skip(1).collect();
    trace(&args);
    if !signlog::is_sign(&args) {
        passthrough(&args);
    }
    let cwd = std::env::current_dir().map(|p| p.to_string_lossy().to_string()).unwrap_or_default();
    // 암호·확인 창이 터미널 앞으로 나올 수 있게 한다 (이 프로세스는 지금 앞에 있는 터미널에서 왔다).
    #[cfg(windows)]
    unsafe {
        use windows::Win32::UI::WindowsAndMessaging::{AllowSetForegroundWindow, ASFW_ANY};
        let _ = AllowSetForegroundWindow(ASFW_ANY);
    }
    match call_tray(&Request::Sign { cwd, args: args.clone() }) {
        Ok(Response::Signed { code, stdout, stderr }) => {
            let _ = std::io::stdout().write_all(stdout.as_bytes());
            let _ = std::io::stderr().write_all(stderr.as_bytes());
            exit(code);
        }
        Ok(Response::Passthrough) => passthrough(&args),
        Ok(Response::Denied { message }) | Ok(Response::Error { message }) => {
            eprintln!("signet: {message}");
            exit(1);
        }
        Ok(_) => {
            eprintln!("signet: 앱 응답을 처리하지 못했습니다");
            exit(1);
        }
        Err(e) => {
            eprintln!("signet: Signet 앱(signet{})에 연결하지 못해 서명하지 않았습니다: {e}", paths::EXE);
            exit(1);
        }
    }
}

/// `ssh-keygen` 이 암호를 물을 때. 일회용 토큰은 한 번만 쓸 수 있다.
fn askpass(nonce: String) -> ! {
    match ipc::call(&Request::Askpass { nonce }) {
        Ok(Response::Secret { mut value }) => {
            let mut out = std::io::stdout();
            let _ = out.write_all(value.as_bytes());
            let _ = out.write_all(b"\n");
            let _ = out.flush();
            wipe_string(&mut value);
            exit(0);
        }
        _ => exit(1),
    }
}

/// 트레이 앱에 요청한다. 떠 있지 않으면 띄우고 잠깐 기다린다.
fn call_tray(req: &Request) -> std::io::Result<Response> {
    match ipc::call(req) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        other => return other,
    }
    start_tray();
    let started = Instant::now();
    loop {
        std::thread::sleep(Duration::from_millis(150));
        match ipc::call(req) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound && started.elapsed() < Duration::from_secs(10) => continue,
            other => return other,
        }
    }
}

/// 셸을 통해 띄운다 — git 이 준 표준 입출력 핸들을 트레이 앱이 물려받지 않게 하기 위해서다.
/// 작업 폴더는 앱이 있는 폴더로 준다. 주지 않으면 지금 폴더(커밋하던 저장소)를 물려받아, 앱이 떠 있는 동안
/// 그 저장소 폴더를 지우거나 옮길 수 없다.
#[cfg(windows)]
fn start_tray() {
    use signet::util::wide;
    use windows::core::PCWSTR;
    use windows::Win32::UI::Shell::ShellExecuteW;
    use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;
    let exe = wide(&paths::tray_exe().to_string_lossy());
    let arg = wide("--background");
    let dir = paths::exe_dir().map(|d| wide(&d.to_string_lossy()));
    let dir = dir.as_ref().map_or(PCWSTR::null(), |d| PCWSTR(d.as_ptr()));
    unsafe {
        ShellExecuteW(None, windows::core::w!("open"), PCWSTR(exe.as_ptr()), PCWSTR(arg.as_ptr()), dir, SW_SHOWNORMAL);
    }
}

/// 앱 묶음이면 `open` 으로 띄운다: launchd 가 띄우므로 터미널의 표준 입출력·환경 변수·프로세스 묶음을 물려받지 않는다.
/// 묶음이 아니거나 데이터 폴더를 따로 준 실행(테스트용)이면 직접 띄우되 터미널에서 떼어 놓는다.
#[cfg(target_os = "macos")]
fn start_tray() {
    use std::os::unix::process::CommandExt;
    use std::process::Stdio;
    let mut cmd = match paths::bundle() {
        Some(app) if std::env::var_os("SIGNET_HOME").is_none() => {
            let mut c = Command::new("/usr/bin/open");
            c.arg("-g").arg(app).args(["--args", "--background"]);
            c
        }
        _ => {
            let mut c = Command::new(paths::tray_exe());
            c.arg("--background").process_group(0);
            if let Some(d) = paths::exe_dir() {
                c.current_dir(d);
            }
            c
        }
    };
    let _ = cmd.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn();
}

fn passthrough(args: &[String]) -> ! {
    match Command::new(sshkey::keygen_exe()).args(args).status() {
        Ok(st) => exit(st.code().unwrap_or(1)),
        Err(e) => {
            eprintln!("signet: ssh-keygen을 실행하지 못했습니다: {e}");
            exit(1);
        }
    }
}

/// `SIGNET_TRACE` 에 파일을 지정하면 git 이 넘긴 인자를 적는다 (동작 확인용, 비밀 값은 적지 않는다).
fn trace(args: &[String]) {
    if let Some(path) = std::env::var_os("SIGNET_TRACE") {
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
            let _ = writeln!(f, "{args:?}");
        }
    }
}
