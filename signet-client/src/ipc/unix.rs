//! macOS: 유닉스 소켓. 데이터 폴더(700)에 두고, 양쪽 모두 상대가 같은 사용자인지 확인한다.

use std::fs::{File, OpenOptions};
use std::io;
use std::os::fd::AsRawFd;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::PathBuf;
use std::time::Duration;

use super::Server;
use crate::paths;

/// 소켓 경로의 길이 한도(`sun_path`, 끝의 NUL 포함 104바이트).
const MAX_PATH: usize = 103;

fn socket_path() -> PathBuf {
    let p = paths::data_dir().join("ipc.sock");
    if p.as_os_str().as_bytes().len() <= MAX_PATH {
        return p;
    }
    // 데이터 폴더를 따로 준 실행(테스트용)에서 경로가 너무 길면 사용자 임시 폴더(700)에 둔다.
    // 항상 여기에 두지 않는 것은, 오래 쓰지 않은 임시 파일을 macOS 가 정리하기 때문이다.
    user_temp_dir().join(format!("signet-{}.sock", super::profile_tag(&paths::data_dir().to_string_lossy())))
}

/// 이 사용자의 임시 폴더(`/var/folders/…/T/`). 환경 변수 `TMPDIR` 은 띄운 곳마다 다를 수 있어 보지 않는다.
fn user_temp_dir() -> PathBuf {
    let mut buf = [0u8; 1024];
    let n = unsafe { libc::confstr(libc::_CS_DARWIN_USER_TEMP_DIR, buf.as_mut_ptr().cast(), buf.len()) };
    if n > 1 && n <= buf.len() {
        return PathBuf::from(std::ffi::OsStr::from_bytes(&buf[..n - 1]));
    }
    std::env::temp_dir()
}

/// 상대 프로세스가 이 사용자의 것인가.
fn same_user(s: &UnixStream) -> bool {
    let (mut uid, mut gid) = (0, 0);
    unsafe { libc::getpeereid(s.as_raw_fd(), &mut uid, &mut gid) == 0 && uid == libc::geteuid() }
}

pub(super) fn connect() -> io::Result<UnixStream> {
    let s = UnixStream::connect(socket_path()).map_err(|e| match e.kind() {
        // 앱이 꺼진 뒤에 남은 소켓 파일이다. 앱이 없는 것과 같다.
        io::ErrorKind::ConnectionRefused => io::Error::new(io::ErrorKind::NotFound, e),
        _ => e,
    })?;
    if !same_user(&s) {
        return Err(io::Error::new(io::ErrorKind::PermissionDenied, "다른 사용자의 프로그램이 받고 있습니다"));
    }
    Ok(s)
}

/// 이 사용자의 앱이 하나만 뜨게 하는 잠금. 프로세스가 끝나면(죽더라도) 풀린다.
fn single_instance() -> io::Result<File> {
    let f = OpenOptions::new().create(true).truncate(false).write(true).open(socket_path().with_extension("lock"))?;
    f.try_lock().map_err(|_| io::Error::new(io::ErrorKind::AddrInUse, "이미 떠 있습니다"))?;
    Ok(f)
}

pub(super) fn listen(server: Server) -> io::Result<()> {
    let lock = single_instance()?;
    let path = socket_path();
    // 잠금을 잡았으므로 남아 있는 소켓은 죽은 앱의 것이다.
    let _ = std::fs::remove_file(&path);
    let listener = UnixListener::bind(&path)?;
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
    std::thread::spawn(move || {
        let _lock = lock;
        loop {
            match listener.accept() {
                Ok((s, _)) if same_user(&s) => server.spawn(move || s, |_| {}),
                Ok(_) => {}
                // 열 수 있는 파일이 모자랄 때 등. 바로 다시 하면 쓸데없이 반복한다.
                Err(_) => std::thread::sleep(Duration::from_millis(200)),
            }
        }
    });
    Ok(())
}
