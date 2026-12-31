//! 키 암호 보관(메모리)과 서명 실행.
//!
//! 잠금이 풀려 있는 동안 암호는 이 프로세스의 메모리에만 있다. 앱이 꺼지면 반드시 잠긴다.
//! `ssh-keygen` 에는 일회용 토큰(nonce)을 환경 변수로 넘기고, 암호는 그 일회용 토큰을 가진 쪽에만 넘겨준다.

use std::collections::HashMap;
use std::io::Write;
use std::path::PathBuf;
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};

use signet::git::{self, RepoInfo};
use signet::ipc::{self, Request, Response};
use signet::signlog::{self, Kind, Payload, SignArgs};
use signet::sshkey;
use signet::util::{random_hex, Secret};

use crate::app::{post, Msg};

#[derive(Default)]
struct Inner {
    secret: Option<Secret>,
    /// 일회용 토큰 → (넘겨줄 암호, 남은 사용 횟수)
    tickets: HashMap<String, (Secret, u8)>,
    /// 지금까지 잠근 횟수. 암호를 확인하는 사이에 잠갔는지 안다.
    locks: u64,
}

#[derive(Default)]
pub struct Vault {
    inner: Mutex<Inner>,
}

impl Vault {
    /// 암호를 보관한다. `since` 는 그 암호를 확인하기 시작할 때의 [`Vault::locks`] 다.
    /// 그 뒤에 잠갔으면 보관하지 않고 `false` 를 준다.
    pub fn unlock(&self, s: Secret, since: u64) -> bool {
        let mut g = self.inner.lock().unwrap();
        if g.locks != since {
            return false;
        }
        g.secret = Some(s);
        true
    }
    pub fn lock(&self) {
        let mut g = self.inner.lock().unwrap();
        g.secret = None;
        g.tickets.clear();
        g.locks += 1;
    }
    /// 잠긴 채로 화면이 잠기거나 절전에 들어갔다. 확인하던 암호로 뒤늦게 풀리지 않게 한다.
    /// 사용자가 이미 암호를 넣은 서명은 끝내게 일회용 토큰은 둔다.
    pub fn stay_locked(&self) {
        self.inner.lock().unwrap().locks += 1;
    }
    pub fn locks(&self) -> u64 {
        self.inner.lock().unwrap().locks
    }
    pub fn is_unlocked(&self) -> bool {
        self.inner.lock().unwrap().secret.is_some()
    }
    pub fn secret(&self) -> Option<Secret> {
        self.inner.lock().unwrap().secret.as_ref().map(Secret::duplicate)
    }
    /// 이 암호를 `uses` 번까지 받아 갈 수 있는 일회용 토큰을 만든다.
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
    /// git 이 넘긴 인자에서 읽어 낸 값. `file` 은 git 이 서명(`<file>.sig`)을 기다리는 임시 파일이다.
    pub sa: SignArgs,
    pub repo: RepoInfo,
    pub payload: Payload,
    /// 요청을 받을 때 읽어 둔 서명할 내용. 서명 창에 보이는 것도, 실제로 서명하는 것도 이것이다.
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
            // 중계로는 git 서명만 받는다. 특히 승인 서명(`signet-approve`)은 앱 안에서만 만든다:
            // 다른 프로그램이 중계를 불러 승인을 꾸며 내지 못하게 한다 (HANDOVER 5절, 명세 6.14).
            // 인자는 git 이 보내는 모양 하나만 읽으므로(`parse_sign_args`) 여기서 본 값이 곧 서명에 쓰이는 값이다.
            if sa.namespace != "git" {
                return Response::Denied { message: format!("Signet 키로는 git 서명만 합니다 (요청한 네임스페이스: {})", sa.namespace) };
            }
            let cwd = PathBuf::from(cwd);
            let buf = match read_limited(&sa.file) {
                Ok(b) => b,
                Err(e) => return Response::Error { message: format!("서명할 내용을 읽지 못했습니다: {e}") },
            };
            let (tx, rx) = std::sync::mpsc::channel();
            let job = SignJob { repo: git::repo_info(&cwd), payload: signlog::describe(&buf), cwd, sa, buf, reply: tx };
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
        let out = sign_copy(&job, &nonce);
        vault.revoke(&nonce);
        let result = match out {
            Ok((o, sig)) => {
                let code = o.status.code().unwrap_or(1);
                let stderr = String::from_utf8_lossy(&o.stderr).to_string();
                let mut object = None;
                if let Some(sig) = sig {
                    let kind = job.payload.kind;
                    if let Some(full) = signlog::signed_object(&job.buf, &sig, kind, &job.repo.format) {
                        object = git::hash_object(&job.cwd, if kind == Kind::Tag { "tag" } else { "commit" }, &full);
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

/// git 이 서명하라고 넘긴 파일을 읽는다. 커밋·태그 개체는 크지 않으므로 큰 파일은 받지 않는다
/// (다른 프로그램이 아주 큰 파일을 넘겨 메모리를 채우지 못하게).
fn read_limited(path: &str) -> std::io::Result<Vec<u8>> {
    use std::io::Read;
    let mut buf = Vec::new();
    std::fs::File::open(path)?.take(MAX_SIGN_BYTES + 1).read_to_end(&mut buf)?;
    if buf.len() as u64 > MAX_SIGN_BYTES {
        return Err(std::io::Error::other(format!("{} MiB 보다 큽니다", MAX_SIGN_BYTES >> 20)));
    }
    Ok(buf)
}

const MAX_SIGN_BYTES: u64 = 8 << 20;

/// 읽어 둔 내용(`job.buf`)을 이 앱이 만든 임시 파일에 적어 서명하고, 서명을 git 이 기다리는 `<파일>.sig` 에 옮겨 적는다.
///
/// git 이 준 파일을 서명할 때 다시 읽지 않는다. 그 사이에 파일이 바뀌어도 서명 창에 보인 내용,
/// 서명된 내용, 서명 기록에 남는 해시가 모두 같은 바이트에서 나온다. 반환의 둘째 값은 성공했을 때의 서명.
fn sign_copy(job: &SignJob, nonce: &str) -> std::io::Result<(std::process::Output, Option<Vec<u8>>)> {
    let copy = std::env::temp_dir().join(format!("signet-sign-{}", random_hex(8)));
    let copy_sig = PathBuf::from(format!("{}.sig", copy.display()));
    let result = (|| {
        // 새 파일로만 만든다(같은 이름을 미리 놓아 둔 것을 따라가지 않는다).
        std::fs::OpenOptions::new().write(true).create_new(true).open(&copy)?.write_all(&job.buf)?;
        let out = sshkey::sign(&job.sa.argv(&copy.to_string_lossy()), &job.cwd, nonce)?;
        if !out.status.success() {
            return Ok((out, None));
        }
        let sig = std::fs::read(&copy_sig)?;
        std::fs::write(format!("{}.sig", job.sa.file), &sig)?;
        Ok((out, Some(sig)))
    })();
    let _ = std::fs::remove_file(&copy);
    let _ = std::fs::remove_file(&copy_sig);
    result
}

/// 서명한 승인의 `payload` 를 이 PC 의 키로 서명한다 (별도 스레드, 명세 6.14).
/// `ssh-keygen -Y sign -f <키> -n signet-approve <파일>` 의 출력(`<파일>.sig`) 전체를 돌려준다. 끝나면 `Msg::ApproveSigned`.
pub fn run_approve(key: String, payload: String, secret: Secret, vault: Arc<Vault>) {
    std::thread::spawn(move || {
        let dir = std::env::temp_dir();
        let file = dir.join(format!("signet-approve-{}.txt", random_hex(8)));
        let sig = PathBuf::from(format!("{}.sig", file.display()));
        let result = (|| -> Result<String, (String, bool)> {
            // 새 파일로만 만든다(같은 이름을 미리 놓아 둔 것을 따라가지 않는다).
            std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&file)
                .and_then(|mut f| f.write_all(payload.as_bytes()))
                .map_err(|e| (format!("임시 파일을 만들지 못했습니다: {e}"), false))?;
            let args = ["-Y", "sign", "-f", &sshkey::priv_path(&key), "-n", signet::api::APPROVE_NAMESPACE, &file.to_string_lossy()].map(str::to_string);
            let nonce = vault.issue(secret.duplicate(), 1);
            let out = sshkey::sign(&args, &dir, &nonce);
            vault.revoke(&nonce);
            let out = out.map_err(|e| (format!("ssh-keygen을 실행하지 못했습니다: {e}"), false))?;
            if !out.status.success() {
                let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
                return Err((err.clone(), sshkey::is_wrong_passphrase(&err)));
            }
            std::fs::read_to_string(&sig).map_err(|e| (format!("서명을 읽지 못했습니다: {e}"), false))
        })();
        let _ = std::fs::remove_file(&file);
        let _ = std::fs::remove_file(&sig);
        let (result, wrong_pass) = match result {
            Ok(s) => (Ok(s), false),
            Err((e, wrong)) => (Err(e), wrong),
        };
        post(Msg::ApproveSigned { result, wrong_pass, secret });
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

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::{Command, Stdio};

    /// 앱처럼 콘솔을 따로 준다. 테스트를 돌리는 터미널의 콘솔을 같이 쓰면, 그 콘솔로 온 Ctrl+C 에 이것까지 끝난다.
    fn keygen(args: &[&str], stdin: Option<&[u8]>) -> std::process::Output {
        let mut cmd = Command::new(sshkey::keygen_exe());
        cmd.args(args);
        match stdin {
            Some(b) => signet::util::run_hidden_with_input(&mut cmd, b),
            None => signet::util::run_hidden(&mut cmd),
        }
        .expect("ssh-keygen")
    }

    /// 암호를 확인하는 사이에 화면이 잠기면, 확인이 끝나도 풀리지 않는다.
    #[test]
    fn lock_during_check_wins() {
        let v = Vault::default();
        let since = v.locks();
        assert!(v.unlock(Secret::new("pw".into()), since) && v.is_unlocked());
        v.lock();
        assert!(!v.unlock(Secret::new("pw".into()), since) && !v.is_unlocked());

        let since = v.locks();
        let nonce = v.issue(Secret::new("pw".into()), 1);
        v.stay_locked();
        assert!(v.redeem(&nonce).is_some()); // 이미 시작한 서명은 끝난다
        assert!(!v.unlock(Secret::new("pw".into()), since) && !v.is_unlocked());
        assert!(v.unlock(Secret::new("pw".into()), v.locks()));
    }

    /// 실제 ssh-keygen 으로 서명 경로를 돈다: 요청을 받을 때 읽어 둔 내용(`buf`)을 복사해 서명하고,
    /// 서명은 git 이 기다리는 `<file>.sig` 에 놓는다. git 의 파일이 그 사이에 바뀌어도 서명은 읽어 둔 내용의 것이다.
    /// 암호 없는 임시 키를 쓴다(창도 트레이도 없이 돈다). ssh-keygen 이 없는 PC 에서는 건너뛴다.
    #[test]
    fn sign_copy_signs_what_was_read() {
        if Command::new(sshkey::keygen_exe()).arg("-?").stdout(Stdio::null()).stderr(Stdio::null()).status().is_err() {
            eprintln!("ssh-keygen 이 없어 건너뜀");
            return;
        }
        let dir = std::env::temp_dir().join(format!("signet-test-{}", random_hex(6)));
        std::fs::create_dir_all(&dir).unwrap();
        let key = dir.join("key");
        let key_s = key.to_string_lossy().to_string();
        let made = keygen(&["-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", &key_s], None);
        assert!(made.status.success(), "{:?} {}{}", made.status, String::from_utf8_lossy(&made.stdout), String::from_utf8_lossy(&made.stderr));

        let file = dir.join("buffer");
        let file_s = file.to_string_lossy().to_string();
        let seen = b"tree 0000\nauthor alice\n\nwhat the prompt showed\n".to_vec();
        std::fs::write(&file, b"swapped after the prompt").unwrap();
        let argv: Vec<String> = ["-Y", "sign", "-n", "git", "-f", &key_s, &file_s].map(str::to_string).to_vec();
        let sa = signlog::parse_sign_args(&argv).expect("git 의 인자 모양");
        let (tx, _rx) = std::sync::mpsc::channel();
        let job = SignJob { cwd: dir.clone(), sa, repo: RepoInfo::default(), payload: Payload::default(), buf: seen.clone(), reply: tx };

        let (out, sig) = sign_copy(&job, "test").expect("sign_copy");
        assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
        let sig = sig.expect("서명");
        assert_eq!(std::fs::read(format!("{file_s}.sig")).unwrap(), sig);
        assert!(String::from_utf8_lossy(&sig).starts_with("-----BEGIN SSH SIGNATURE-----"));

        // 읽어 둔 내용에 대해 git 이름공간으로만 맞는다. 바뀐 파일 내용이나 다른 이름공간으로는 맞지 않는다.
        let pubkey = std::fs::read_to_string(format!("{key_s}.pub")).unwrap();
        let allowed = dir.join("allowed");
        std::fs::write(&allowed, format!("test {}", pubkey.trim())).unwrap();
        let allowed_s = allowed.to_string_lossy().to_string();
        let sig_s = format!("{file_s}.sig");
        let verify = |ns: &str, data: &[u8]| keygen(&["-Y", "verify", "-f", &allowed_s, "-I", "test", "-n", ns, "-s", &sig_s], Some(data)).status.success();
        assert!(verify("git", &seen));
        assert!(!verify("git", b"swapped after the prompt"));
        assert!(!verify(signet::api::APPROVE_NAMESPACE, &seen));

        // 복사본은 남지 않는다(이 테스트가 만든 것만 본다: 서명이 같은 복사본의 .sig 가 없어야 한다).
        let leftover = std::fs::read_dir(std::env::temp_dir()).unwrap().flatten().any(|e| {
            let n = e.file_name().to_string_lossy().to_string();
            n.starts_with("signet-sign-") && n.ends_with(".sig") && std::fs::read(e.path()).ok().as_deref() == Some(sig.as_slice())
        });
        assert!(!leftover);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
