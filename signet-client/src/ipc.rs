//! 중계 프로그램 ↔ 트레이 앱 사이의 통신. 한 줄에 JSON 하나.
//!
//! Windows 는 이름 있는 파이프, macOS 는 유닉스 소켓을 쓴다. 어느 쪽이든 현재 사용자만 열 수 있다.

#[cfg(windows)]
#[path = "ipc/pipe.rs"]
mod sys;
#[cfg(target_os = "macos")]
#[path = "ipc/unix.rs"]
mod sys;

use std::io::{self, Read, Write};
use std::sync::atomic::AtomicUsize;
use std::sync::Arc;

use serde::{Deserialize, Serialize};

const MAX_LINE: usize = 1024 * 1024;
/// 한 번에 붙들고 있을 연결 수. 요청을 보내지 않고 붙어만 있는 프로그램이 스레드를 끝없이 늘리지 못하게 한다.
const MAX_CONNECTIONS: usize = 64;
/// 그중 끝나기를 기다리는 서명 요청의 수. 서명 하나는 도중에 암호를 묻는 연결(`Askpass`)을 하나 더 쓴다.
/// 서명이 자리를 다 채우면 그 연결이 거절돼 아무 서명도 끝나지 않으므로, 연결 수보다 훨씬 적게 둔다.
const MAX_SIGNS: usize = 16;

/// 자리 하나. 버려지면 돌려준다.
struct Slot(Arc<AtomicUsize>);

impl Slot {
    fn take(count: &Arc<AtomicUsize>, max: usize) -> Option<Slot> {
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
fn answer(req: Request, signs: &Arc<AtomicUsize>, handler: &dyn Fn(Request) -> Response) -> Response {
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
    /// `ssh-keygen` 이 암호를 물을 때. 일회용 토큰이 맞아야 답한다.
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

/// 데이터 폴더 경로에서 파이프·소켓 이름에 붙일 짧은 꼬리표를 만든다 (FNV-1a, 대소문자·슬래시 방향 무시).
fn profile_tag(home: &str) -> String {
    let mut h: u64 = 0xcbf29ce484222325;
    for b in home.trim_end_matches(['\\', '/']).to_lowercase().replace('/', "\\").bytes() {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    format!("{h:016x}")
}

fn read_line(f: &mut impl Read) -> io::Result<Vec<u8>> {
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
/// 앱이 떠 있지 않으면 `NotFound`.
pub fn call(req: &Request) -> io::Result<Response> {
    let mut pipe = sys::connect()?;
    let mut line = serde_json::to_vec(req).map_err(io::Error::other)?;
    line.push(b'\n');
    pipe.write_all(&line)?;
    line.iter_mut().for_each(|b| *b = 0);
    let mut answer = read_line(&mut pipe)?;
    let parsed = serde_json::from_slice(&answer).map_err(io::Error::other);
    answer.iter_mut().for_each(|b| *b = 0);
    parsed
}

type Handler = dyn Fn(Request) -> Response + Send + Sync;

/// 받은 연결을 처리하는 쪽. 연결 수와 서명 수를 센다.
struct Server {
    handler: Arc<Handler>,
    active: Arc<AtomicUsize>,
    signs: Arc<AtomicUsize>,
}

impl Server {
    /// 연결 하나를 새 스레드에서 처리한다(암호 창을 기다리는 동안 다른 요청도 받을 수 있게).
    /// `open` 은 그 스레드에서 연결을 꺼내고, `done` 은 답을 다 쓴 뒤 닫기 전에 부른다.
    fn spawn<S: Read + Write>(&self, open: impl FnOnce() -> S + Send + 'static, done: impl FnOnce(&mut S) + Send + 'static) {
        let handler = self.handler.clone();
        let signs = self.signs.clone();
        let slot = Slot::take(&self.active, MAX_CONNECTIONS);
        std::thread::spawn(move || {
            let mut conn = open();
            let mut response = if slot.is_none() {
                Response::Error { message: BUSY.into() }
            } else {
                match read_line(&mut conn).and_then(|l| serde_json::from_slice::<Request>(&l).map_err(io::Error::other)) {
                    Ok(req) => answer(req, &signs, &*handler),
                    Err(e) => Response::Error { message: format!("요청을 읽지 못했습니다: {e}") },
                }
            };
            if let Ok(mut out) = serde_json::to_vec(&response) {
                out.push(b'\n');
                let _ = conn.write_all(&out);
                out.iter_mut().for_each(|b| *b = 0);
            }
            if let Response::Secret { value } = &mut response {
                crate::util::wipe_string(value);
            }
            done(&mut conn);
            drop(slot);
            // conn 이 버려지면서 연결이 닫힌다.
        });
    }
}

/// 요청을 받기 시작한다. 이미 다른 트레이 앱이 떠 있으면 오류를 돌려준다.
/// 요청 하나마다 스레드를 만들어 `handler` 를 부른다.
pub fn serve<F>(handler: F) -> io::Result<()>
where
    F: Fn(Request) -> Response + Send + Sync + 'static,
{
    sys::listen(Server { handler: Arc::new(handler), active: Arc::default(), signs: Arc::default() })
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
