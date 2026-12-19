//! 키 암호 보관(메모리)과 서명 실행.
//!
//! 잠금이 풀려 있는 동안 암호는 이 프로세스의 메모리에만 있다. 앱이 꺼지면 반드시 잠긴다.
//! `ssh-keygen` 에는 번호표(nonce)를 환경 변수로 넘기고, 암호는 그 번호표를 가진 쪽에만 내준다.

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};

use signet::git::{self, RepoInfo};
use signet::ipc::{self, Request, Response};
use signet::signlog::{self, Kind, Payload};
use signet::sshkey;
use signet::util::{random_hex, Secret};

use crate::app::{post, Msg};

#[derive(Default)]
struct Inner {
    secret: Option<Secret>,
    /// 번호표 → (내줄 암호, 남은 사용 횟수)
    tickets: HashMap<String, (Secret, u8)>,
}

#[derive(Default)]
pub struct Vault {
    inner: Mutex<Inner>,
}

impl Vault {
    pub fn unlock(&self, s: Secret) {
        self.inner.lock().unwrap().secret = Some(s);
    }
    pub fn lock(&self) {
        let mut g = self.inner.lock().unwrap();
        g.secret = None;
        g.tickets.clear();
    }
    pub fn is_unlocked(&self) -> bool {
        self.inner.lock().unwrap().secret.is_some()
    }
    pub fn secret(&self) -> Option<Secret> {
        self.inner.lock().unwrap().secret.as_ref().map(Secret::duplicate)
    }
    /// 이 암호를 `uses` 번까지 받아 갈 수 있는 번호표를 만든다.
    pub fn issue(&self, s: Secret, uses: u8) -> String {
        let nonce = random_hex(24);
        self.inner.lock().unwrap().tickets.insert(nonce.clone(), (s, uses));
        nonce
    }
    fn redeem(&self, nonce: &str) -> Option<Secret> {
        let mut g = self.inner.lock().unwrap();
        let (secret, left) = g.tickets.get_mut(nonce)?;
        let out = secret.duplicate();
        *left = left.saturating_sub(1);
        if *left == 0 {
            g.tickets.remove(nonce);
        }
        Some(out)
    }
    pub fn revoke(&self, nonce: &str) {
        self.inner.lock().unwrap().tickets.remove(nonce);
    }
}

/// git 이 보낸 서명 요청 하나.
pub struct SignJob {
    pub cwd: PathBuf,
    pub args: Vec<String>,
    /// 서명할 내용이 든 임시 파일.
    pub file: String,
    pub repo: RepoInfo,
    pub payload: Payload,
    pub buf: Vec<u8>,
    pub reply: Sender<Response>,
}

pub struct SignResult {
    pub job: SignJob,
    pub code: i32,
    pub stdout: String,
    pub stderr: String,
    /// 서명된 커밋·태그의 해시.
    pub object: Option<String>,
    pub wrong_pass: bool,
    /// 서명에 쓴 암호. 성공했으면 이것으로 잠금을 푼 상태로 둔다.
    pub secret: Secret,
}

/// 중계 프로그램의 요청을 받기 시작한다. `key_path` 는 이 앱이 맡은 키.
pub fn start_pipe(vault: Arc<Vault>, key_path: Arc<Mutex<String>>) -> std::io::Result<()> {
    ipc::serve(move |req| match req {
        Request::Ping => Response::Ok,
        Request::Show => {
            post(Msg::ShowMain);
            Response::Ok
        }
        Request::Askpass { nonce } => match vault.redeem(&nonce) {
            Some(s) => Response::Secret { value: s.expose().to_string() },
            None => Response::Error { message: "인증 값이 맞지 않습니다".into() },
        },
        Request::Sign { cwd, args } => {
            let Some(sa) = signlog::parse_sign_args(&args) else {
                return Response::Passthrough;
            };
            let ours = key_path.lock().unwrap().clone();
            if !sshkey::same_key(&sa.key, &ours) {
                // 이 앱이 맡지 않은 키는 건드리지 않는다.
                return Response::Passthrough;
            }
            let cwd = PathBuf::from(cwd);
            let buf = match std::fs::read(&sa.file) {
                Ok(b) => b,
                Err(e) => return Response::Error { message: format!("서명할 내용을 읽지 못했습니다: {e}") },
            };
            let (tx, rx) = std::sync::mpsc::channel();
            let job = SignJob { repo: git::repo_info(&cwd), payload: signlog::describe(&buf), cwd, args, file: sa.file, buf, reply: tx };
            post(Msg::Sign(Box::new(job)));
            rx.recv().unwrap_or(Response::Denied { message: "서명 요청이 처리되지 않았습니다".into() })
        }
    })
}

/// 서명을 실행한다 (별도 스레드). 끝나면 `Msg::SignDone`.
pub fn run_sign(job: Box<SignJob>, secret: Secret, vault: Arc<Vault>) {
    std::thread::spawn(move || {
        let job = *job;
        let nonce = vault.issue(secret.duplicate(), 1);
        let out = sshkey::sign(&job.args, &job.cwd, &nonce);
        vault.revoke(&nonce);
        let result = match out {
            Ok(o) => {
                let code = o.status.code().unwrap_or(1);
                let stderr = String::from_utf8_lossy(&o.stderr).to_string();
                let mut object = None;
                if code == 0 {
                    if let Ok(sig) = std::fs::read(format!("{}.sig", job.file)) {
                        let kind = job.payload.kind;
                        if let Some(full) = signlog::signed_object(&job.buf, &sig, kind, &job.repo.format) {
                            object = git::hash_object(&job.cwd, if kind == Kind::Tag { "tag" } else { "commit" }, &full);
                        }
                    }
                }
                SignResult {
                    wrong_pass: code != 0 && sshkey::is_wrong_passphrase(&stderr),
                    code,
                    stdout: String::from_utf8_lossy(&o.stdout).to_string(),
                    stderr,
                    object,
                    job,
                    secret,
                }
            }
            Err(e) => SignResult {
                job,
                code: 1,
                stdout: String::new(),
                stderr: format!("signet: ssh-keygen을 실행하지 못했습니다: {e}\n"),
                object: None,
                wrong_pass: false,
                secret,
            },
        };
        post(Msg::SignDone(Box::new(result)));
    });
}

/// 암호가 맞는지만 확인한다 (서명 요청 없이 잠금을 풀 때).
pub fn run_check(key: String, secret: Secret, vault: Arc<Vault>) {
    std::thread::spawn(move || {
        let nonce = vault.issue(secret.duplicate(), 1);
        let result = sshkey::check_passphrase(&key, &nonce);
        vault.revoke(&nonce);
        post(Msg::UnlockChecked { result, secret });
    });
}

/// 새 키를 만든다. `ssh-keygen` 이 암호를 두 번 묻는다.
pub fn run_keygen(key: String, comment: String, secret: Secret, vault: Arc<Vault>) {
    std::thread::spawn(move || {
        let nonce = vault.issue(secret, 2);
        let result = sshkey::generate(&key, &comment, &nonce);
        vault.revoke(&nonce);
        post(Msg::KeyGenerated(result.map(|_| key)));
    });
}
