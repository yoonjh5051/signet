//! 서버 API 조회. 조회와 알림이 기본이고, 쓰는 요청은 좁게 둔다: 이 PC 의 키 등록, 스택 추가·제외·재배포,
//! 일시정지·재개, 배포 승인·거부, 켜 둔 서버에서의 되돌리기 (명세 7절).
//! 키 등록은 계정으로, 나머지는 로그인해서 받은 관리 세션(10분, 메모리에만)으로 보낸다. 조회 토큰으로는 아무것도 바꾸지 않는다.
//!
//! 스레드 둘이 돈다: 1분마다 상태를 받는 쪽과, `/events` 를 long-poll 로 기다리는 쪽.

use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use signet::api::{
    AccountList, Can, Deploy, DeployList, EnrollRequest, EventBatch, ManageMe, ManageSettings, NameCheckRequest, RepoList, SessionRequest, SignerList, StackRequest, Status,
};
use signet::cred;
use signet::http::{self, ApiError, EnrollOutcome, ManageOutcome, NameCheckOutcome, SessionOutcome, StackOutcome};
use signet::util::{now_unix, parse_utc, Secret};

use crate::app::{post, Msg};

/// 스레드들이 같이 보는 값.
pub struct Shared {
    pub base: Mutex<String>,
    pub token: Mutex<Option<String>>,
    /// 토큰이나 주소가 바뀔 때마다 늘어난다.
    pub generation: AtomicU64,
    pub cursor: Mutex<Option<String>>,
    pub refresh: AtomicBool,
    /// 방금 등록한 키가 서버의 승인을 기다리는 중. 그동안은 401 을 받아도 30초마다 다시 묻는다.
    pub awaiting_approval: AtomicBool,
    /// 이 PC 의 키를 마지막으로 등록한 때(초). 서버가 늦게 반영할 수 있어 한동안은 401 을 받아도 다시 묻는다.
    pub enrolled_at: AtomicI64,
    /// 주 창이 보이는지. 배포 기록은 화면에만 쓰이므로 창이 숨어 있으면 받지 않는다.
    pub visible: AtomicBool,
}

impl Shared {
    /// 토큰은 아직 읽지 않는다 (`start` 가 읽는다).
    pub fn new(base: String, cursor: Option<String>) -> Arc<Shared> {
        Arc::new(Shared { base: Mutex::new(base), token: Mutex::new(None), generation: AtomicU64::new(0), cursor: Mutex::new(cursor), refresh: AtomicBool::new(false), awaiting_approval: AtomicBool::new(false), enrolled_at: AtomicI64::new(0), visible: AtomicBool::new(false) })
    }
    /// 서버 주소를 바꾼다 (첫 실행 안내에서 입력받았을 때). 그 주소의 토큰을 다시 읽는다.
    pub fn set_base(&self, base: &str) {
        let token = if base.is_empty() { None } else { cred::load_token(base) };
        *self.base.lock().unwrap() = base.to_string();
        self.set_token(token);
    }
    /// 저장해 둔 토큰을 읽어 온다. 그사이 등록하거나 주소를 바꿨으면 읽은 것은 버린다.
    /// `read` 는 사람을 기다릴 수 있다 (macOS 가 키체인을 열어도 되는지 묻는다). 화면 스레드에서 부르지 않는다.
    fn load_saved_token(&self, read: impl FnOnce(&str) -> Option<String>) {
        let (base, _, generation) = self.target();
        let found = if base.is_empty() { None } else { read(&base) };
        let mut token = self.token.lock().unwrap();
        if token.is_none() && self.generation.load(Ordering::SeqCst) == generation {
            *token = found;
            self.generation.fetch_add(1, Ordering::SeqCst);
        }
    }
    pub fn has_token(&self) -> bool {
        self.token.lock().unwrap().is_some()
    }
    pub fn set_token(&self, token: Option<String>) {
        // 세대는 토큰을 잡은 채로 올린다. 뒤늦게 읽은 옛 토큰이 그 틈에 덮어쓰지 못하게 한다.
        let mut held = self.token.lock().unwrap();
        *held = token;
        self.generation.fetch_add(1, Ordering::SeqCst);
    }
    /// 401 이라도 곧 통할 수 있는가: 승인을 기다리는 중이거나, 등록한 지 얼마 되지 않았다.
    fn may_pass_soon(&self) -> bool {
        self.awaiting_approval.load(Ordering::SeqCst) || settling(self.enrolled_at.load(Ordering::SeqCst), now_unix())
    }
    pub fn request_refresh(&self) {
        self.refresh.store(true, Ordering::SeqCst);
    }
    /// 주 창이 보이게 되면 곧바로 한 번 새로 받는다(숨어 있던 동안 받지 않은 배포 기록).
    pub fn set_visible(&self, visible: bool) {
        if !self.visible.swap(visible, Ordering::SeqCst) && visible {
            self.request_refresh();
        }
    }
    fn target(&self) -> (String, Option<String>, u64) {
        (self.base.lock().unwrap().clone(), self.token.lock().unwrap().clone(), self.generation.load(Ordering::SeqCst))
    }
}

/// 등록한 지 10분이 지나지 않았는가. 시계를 되돌렸으면(미래의 시각) 아니라고 본다.
fn settling(enrolled_at: i64, now: i64) -> bool {
    (0..600).contains(&(now - enrolled_at))
}

/// `d` 동안 쉬되, 토큰이 바뀌거나 새로 고침 요청이 오면 바로 깬다.
fn nap(shared: &Shared, generation: u64, d: Duration, wake_on_refresh: bool) {
    let until = Instant::now() + d;
    while Instant::now() < until {
        if shared.generation.load(Ordering::SeqCst) != generation {
            return;
        }
        if wake_on_refresh && shared.refresh.swap(false, Ordering::SeqCst) {
            return;
        }
        std::thread::sleep(Duration::from_millis(200));
    }
}

pub fn start(shared: Arc<Shared>) {
    let s = shared.clone();
    // 읽는 동안 두 스레드는 토큰이 없는 채로 쉬다가, 읽고 나면 세대가 바뀌어 깨어난다.
    std::thread::spawn(move || {
        s.load_saved_token(cred::load_token);
        post(Msg::TokenLoaded);
    });
    let s = shared.clone();
    std::thread::spawn(move || status_loop(s));
    std::thread::spawn(move || events_loop(shared));
}

fn status_loop(shared: Arc<Shared>) {
    // 401 을 받은 때의 세대. 그 토큰이 유효해지기 시작하면 같이 쉬던 알림 쪽도 깨운다.
    let mut denied = None;
    loop {
        let (base, token, mut generation) = shared.target();
        let Some(token) = token else {
            nap(&shared, generation, Duration::from_secs(3600), false);
            continue;
        };
        let status = http::get_json::<Status>(&base, "/status", &token, 20_000);
        let ok = status.is_ok();
        let unauthorized = matches!(status, Err(ApiError::Unauthorized | ApiError::SignerPending | ApiError::SignerDeclined));
        let declined = matches!(status, Err(ApiError::SignerDeclined));
        match status {
            // 서버가 401 의 이유를 알려 준다 (명세 v0.11 끝 항목). 앱을 다시 켜도 대기를 이어 가고, 거부되면 멈춘다.
            Err(ApiError::SignerPending) => shared.awaiting_approval.store(true, Ordering::SeqCst),
            Err(ApiError::SignerDeclined) => shared.awaiting_approval.store(false, Ordering::SeqCst),
            _ => {}
        }
        post(Msg::Status(status.map(Box::new)));
        if unauthorized {
            denied = Some(generation);
        }
        if ok {
            shared.awaiting_approval.store(false, Ordering::SeqCst);
            // 그사이 토큰이나 주소가 바뀌었으면 이미 깨어났다.
            if denied.take() == Some(generation) && shared.generation.compare_exchange(generation, generation + 1, Ordering::SeqCst, Ordering::SeqCst).is_ok() {
                generation += 1;
            }
            if let Ok(s) = http::get_json::<SignerList>(&base, "/signers", &token, 20_000) {
                post(Msg::Signers(s.signers));
                post(Msg::PendingSigners(s.pending));
            }
            // 서명 키 목록은 트레이의 경고(다른 기기의 키가 승인을 기다림)에도 쓰여 항상 받는다.
            if shared.visible.load(Ordering::SeqCst) {
                if let Ok(d) = http::get_json::<DeployList>(&base, "/deploys?limit=50", &token, 20_000) {
                    post(Msg::Deploys(d.deploys));
                }
            }
        }
        if unauthorized && !declined && shared.may_pass_soon() {
            // 서버에서 승인하거나 등록을 반영하면 같은 토큰이 유효해지기 시작한다.
            nap(&shared, generation, Duration::from_secs(30), true);
        } else if unauthorized {
            // 토큰이 바뀌거나 사람이 새로 고칠 때까지 다시 묻지 않는다.
            nap(&shared, generation, Duration::from_secs(86400), true);
        } else {
            nap(&shared, generation, Duration::from_secs(if ok { 60 } else { 30 }), true);
        }
    }
}

/// `/events` 가 401 이었을 때 다시 묻기까지. 승인이나 반영을 기다리는 중이면 같은 토큰이 곧 유효해지므로 30초마다 묻고,
/// 아니면 토큰이 바뀔 때까지 묻지 않는다. `awaiting` 은 `/status` 쪽이 적어서 앱을 켠 직후에는 아직 꺼져 있을 수 있다.
/// 서버가 이 응답에서 바로 알려 준 이유를 먼저 본다.
fn denied_wait(e: &ApiError, awaiting: bool) -> Duration {
    let pending = match e {
        ApiError::SignerPending => true,
        ApiError::SignerDeclined => false,
        _ => awaiting,
    };
    Duration::from_secs(if pending { 30 } else { 86400 })
}

fn events_loop(shared: Arc<Shared>) {
    let mut backoff = 5u64;
    // 앱을 켠 뒤 첫 응답은 꺼져 있던 동안의 이벤트일 수 있다.
    let mut first = true;
    loop {
        let (base, token, generation) = shared.target();
        let Some(token) = token else {
            nap(&shared, generation, Duration::from_secs(3600), false);
            continue;
        };
        let since = shared.cursor.lock().unwrap().clone();
        let path = match &since {
            Some(c) => format!("/events?wait=25&since={c}"),
            None => "/events?wait=25".to_string(),
        };
        let started = Instant::now();
        // 시간 제한은 wait + 10초 이상.
        match http::get_json::<EventBatch>(&base, &path, &token, 40_000) {
            Ok(batch) => {
                backoff = 5;
                let empty = batch.events.is_empty();
                if let Some(c) = &batch.cursor {
                    // 서버 기록이 초기화돼 cursor 가 작아져도 받은 값으로 덮어쓴다.
                    *shared.cursor.lock().unwrap() = Some(c.clone());
                }
                post(Msg::Events { events: batch.events, cursor: batch.cursor, backlog: first && since.is_some() });
                first = false;
                // 기다리지 않고 바로 빈 응답이 왔으면 서버의 대기 자리가 찬 것이다.
                if empty && since.is_some() && started.elapsed() < Duration::from_secs(2) {
                    nap(&shared, generation, Duration::from_secs(1), false);
                }
            }
            Err(e @ (ApiError::Unauthorized | ApiError::SignerPending | ApiError::SignerDeclined)) => {
                let wait = denied_wait(&e, shared.may_pass_soon());
                post(Msg::EventsFailed(e));
                nap(&shared, generation, wait, false);
            }
            Err(e) => {
                post(Msg::EventsFailed(e));
                nap(&shared, generation, Duration::from_secs(backoff), false);
                backoff = (backoff * 2).min(300);
            }
        }
    }
}

/// 배포 기록 하나를 로그와 함께 받는다 (`GET /deploys/{id}`). 읽기만 하고 서버에 시키는 것은 없다.
/// `id` 는 부른 쪽에서 주소에 넣어도 되는 글자인지 확인한 것이어야 한다.
pub fn fetch_deploy(shared: Arc<Shared>, id: String) {
    std::thread::spawn(move || {
        let (base, token, _) = shared.target();
        let result = match token {
            Some(token) => http::get_json::<Deploy>(&base, &format!("/deploys/{id}"), &token, 20_000).map(Box::new).map_err(|e| e.message()),
            None => Err("서버에 등록돼 있지 않습니다".to_string()),
        };
        post(Msg::DeployLog { id, result });
    });
}

pub enum NameCheckResult {
    /// 쓰이지 않는 이름이다 (또는 승인 없이 토큰을 다시 받던 옛 서버). 그대로 등록한다.
    Free,
    /// 이 키가 이미 허용돼 있다. 토큰만 다시 받는 등록이고, 이 키로 서명한 `token_renew` 승인을 붙인다 (v0.13).
    /// `server_id` 는 그 승인의 `server:` 줄, `key_name` 은 그 키가 등록된 이름(0.15.6 서버부터 준다).
    Renew { server_id: String, key_name: Option<String> },
    /// 같은 이름의 다른 기기가 있다. 등록하면 그 기기는 다시 등록해야 한다.
    InUse,
    /// 이 API 서버가 없는 옛 서버(404). 묻지 않고 등록하고 응답의 `replaces` 를 본다.
    OldServer,
    /// 서버가 준 오류 코드.
    Rejected(String),
    Failed(String),
}

/// 등록하기 전에 기기 이름이 쓰이는지 묻는다 (`POST /signers/check`, 별도 스레드, 명세 5.1).
/// 비밀번호는 저장하지 않고, 요청을 보낸 뒤 바로 지운다.
pub fn check_name(shared: Arc<Shared>, username: String, password: Secret, public_key: String, name: String) {
    std::thread::spawn(move || {
        let base = shared.base.lock().unwrap().clone();
        let req = NameCheckRequest { username: &username, password: password.expose(), name: &name, public_key: &public_key };
        let mut body = match serde_json::to_vec(&req) {
            Ok(b) => b,
            Err(e) => return post(Msg::NameCheck { name, result: NameCheckResult::Failed(e.to_string()) }),
        };
        let outcome = http::post_signer_check(&base, &body);
        body.iter_mut().for_each(|b| *b = 0);
        drop(password);
        let result = match outcome {
            Ok(NameCheckOutcome::Checked(c)) if c.same_key == Some(true) && c.server_id.is_some() => {
                NameCheckResult::Renew { server_id: c.server_id.unwrap_or_default(), key_name: c.key_name }
            }
            Ok(NameCheckOutcome::Checked(c)) if c.would_replace() => NameCheckResult::InUse,
            Ok(NameCheckOutcome::Checked(_)) => NameCheckResult::Free,
            Ok(NameCheckOutcome::Rejected(404, _)) => NameCheckResult::OldServer,
            Ok(NameCheckOutcome::Rejected(_, code)) => NameCheckResult::Rejected(code),
            Err(e) => NameCheckResult::Failed(e.message()),
        };
        post(Msg::NameCheck { name, result });
    });
}

pub enum EnrollResult {
    /// `replaces`: 같은 이름의 기존 기기는 조회가 끊긴다 (v0.11).
    Accepted { name: String, replaces: bool },
    OtpRequired,
    /// 서버가 준 오류 코드.
    Rejected(String),
    Failed(String),
}

/// 이 PC 의 공개 키를 등록하고 조회 토큰을 받는다 (별도 스레드).
/// 비밀번호와 OTP 는 저장하지 않고, 요청을 보낸 뒤 바로 지운다.
/// `approval` 은 이미 허용된 키로 토큰을 다시 받을 때의 `token_renew` 승인이다 (v0.13).
pub fn enroll(shared: Arc<Shared>, username: String, password: Secret, otp: Option<String>, public_key: String, name: String, approval: Option<serde_json::Value>) {
    std::thread::spawn(move || {
        let base = shared.base.lock().unwrap().clone();
        let req = EnrollRequest {
            username: &username,
            password: password.expose(),
            otp: otp.as_deref(),
            public_key: &public_key,
            name: &name,
            approval: approval.as_ref(),
        };
        let mut body = match serde_json::to_vec(&req) {
            Ok(b) => b,
            Err(e) => return post(Msg::Enroll(EnrollResult::Failed(e.to_string()))),
        };
        let outcome = http::post_signer(&base, &body);
        body.iter_mut().for_each(|b| *b = 0);
        drop(password);
        match outcome {
            Ok(EnrollOutcome::Accepted(a)) => {
                let Some(mut token) = a.token else {
                    return post(Msg::Enroll(EnrollResult::Failed("서버 응답에 토큰이 없습니다".into())));
                };
                if let Err(e) = cred::save_token(&base, &token) {
                    return post(Msg::Enroll(EnrollResult::Failed(e)));
                }
                let pending = a.approval.as_deref() == Some("pending");
                shared.awaiting_approval.store(pending, Ordering::SeqCst);
                shared.enrolled_at.store(now_unix(), Ordering::SeqCst);
                shared.set_token(Some(token.clone()));
                post(Msg::Enroll(EnrollResult::Accepted { name, replaces: a.replaces == Some(true) }));
                if pending {
                    // 서버에서 승인하기 전에는 목록에 보이지 않는다. 기다리지 않고 그렇게 알린다.
                    signet::util::wipe_string(&mut token);
                    return post(Msg::EnrollPending);
                }
                // 등록은 몇 초 안에 반영된다. 목록에 지문이 보일 때까지 2초 간격으로 최대 30초 확인한다.
                let mut visible = false;
                if let Some(fp) = a.fingerprint {
                    for _ in 0..15 {
                        std::thread::sleep(Duration::from_secs(2));
                        match http::get_json::<SignerList>(&base, "/signers", &token, 15_000) {
                            Ok(list) if list.signers.iter().any(|s| s.fingerprint == fp) => {
                                post(Msg::Signers(list.signers));
                                visible = true;
                                break;
                            }
                            Err(ApiError::SignerDeclined) => break,
                            _ => {}
                        }
                    }
                }
                signet::util::wipe_string(&mut token);
                // 반영되기 전에 조회한 스레드는 401 을 받고 토큰이 바뀔 때까지 쉰다. 깨워서 지금 다시 묻게 한다.
                shared.generation.fetch_add(1, Ordering::SeqCst);
                post(Msg::EnrollVisible(visible));
            }
            Ok(EnrollOutcome::Rejected(_, code)) if code == "otp_required" => post(Msg::Enroll(EnrollResult::OtpRequired)),
            Ok(EnrollOutcome::Rejected(_, code)) => post(Msg::Enroll(EnrollResult::Rejected(code))),
            Err(e) => post(Msg::Enroll(EnrollResult::Failed(e.message()))),
        }
    });
}

/// OTP 를 켜지 않은 계정을 거절했을 때 (`403 otp_setup_required`). 서버가 OTP 필수이거나(0.11),
/// 관리 계정이면 서버 설정과 상관없이 그렇다(0.13). 그 계정도 관리 화면에는 로그인되고,
/// 거기서는 OTP 를 켜는 일만 된다(서버 0.12, `otp_setup_required` 세션).
const OTP_SETUP_TEXT: &str = "이 계정은 OTP를 켜야 쓸 수 있습니다. 관리 화면의 내 계정에서 OTP를 켠 뒤 OTP 코드로 다시 하세요.";

/// 등록 오류 코드를 사람이 읽을 말로.
pub fn enroll_error_text(code: &str) -> String {
    match code {
        "invalid_credentials" => "아이디 또는 비밀번호가 맞지 않습니다.".into(),
        "otp_invalid" => "코드가 틀렸거나 이미 사용한 코드입니다. 새 코드가 나오면 다시 입력하세요.".into(),
        "otp_locked" => "OTP 코드를 여러 번 틀려 잠시 잠겼습니다. 잠시 후 다시 시도하세요.".into(),
        "otp_setup_required" => OTP_SETUP_TEXT.into(),
        "forbidden" => "이 계정은 서명 키를 등록할 권한이 없습니다.".into(),
        "invalid_key" => "등록할 수 없는 키입니다. ed25519 키만 등록할 수 있습니다.".into(),
        "key_pending" => "이 키는 다른 이름이나 계정으로 이미 승인을 기다리고 있습니다. 처음 보낸 이름으로 다시 등록하거나, 관리자에게 그 요청을 거부해 달라고 하세요.".into(),
        "key_revoked" => "서버에서 폐기한 키입니다. 새 서명 키를 만들어 등록하세요.".into(),
        "invalid_name" => "기기 이름은 영문, 숫자, . _ - 만 쓸 수 있습니다 (32자 이내).".into(),
        "bad_request" => "요청이 올바르지 않습니다. 입력한 내용을 확인하세요.".into(),
        "rate_limited" => "시도 횟수를 넘었습니다. 10분 후 다시 시도하세요.".into(),
        "signature_required" => "이미 등록된 키입니다. 이 키로 서명해야 토큰을 다시 받습니다. 다시 '등록'을 누르세요.".into(),
        "key_name" => "이 키는 다른 기기 이름으로 등록돼 있습니다. 처음 등록할 때 쓴 이름으로 다시 하세요.".into(),
        "not_found" => "서버에서 키 등록이 꺼져 있습니다.".into(),
        "unavailable" => "서버가 응답하지 않습니다. 잠시 후 다시 시도하세요.".into(),
        other => format!("등록하지 못했습니다 ({other})."),
    }
}

pub enum SessionResult {
    /// 로그인됐다. 세션은 메모리에만 둔다.
    /// `account`·`role` 은 0.10 서버부터 온다. `can` 은 서버가 주지 않았으면 전부 되는 것으로 채운다.
    Ok { session: Secret, expires_in: u64, account: Option<String>, role: Option<String>, can: Can },
    OtpRequired,
    /// 서버가 준 오류 코드.
    Rejected(String),
    Failed(String),
}

/// 로그인해서 관리 세션을 받는다 (`POST /session`, 별도 스레드).
/// 비밀번호와 OTP 는 저장하지 않고, 요청을 보낸 뒤 바로 지운다.
/// `manage` 에 로그인 번호가 있으면 관리 화면이 받는다 (`Msg::ManageSession`), 아니면 스택 요청 창이 받는다.
pub fn login(shared: Arc<Shared>, username: String, password: Secret, mut otp: Option<String>, manage: Option<u64>) {
    std::thread::spawn(move || {
        let (base, device_token, _) = shared.target();
        let reply = |result| match manage {
            Some(login) => Msg::ManageSession { login, result },
            None => Msg::Session(result),
        };
        let req = SessionRequest { username: &username, password: password.expose(), otp: otp.as_deref() };
        let mut body = match serde_json::to_vec(&req) {
            Ok(b) => b,
            Err(e) => return post(reply(SessionResult::Failed(e.to_string()))),
        };
        let outcome = http::post_session(&base, device_token.as_deref(), &body);
        body.iter_mut().for_each(|b| *b = 0);
        if let Some(o) = &mut otp {
            signet::util::wipe_string(o);
        }
        drop(password);
        // 스택 요청 창은 OTP 를 켜는 세션으로 할 일이 없다. 세션을 바로 끝내고 OTP 를 켜라고 알린다.
        if let Ok(SessionOutcome::Accepted(a)) = &outcome {
            if manage.is_none() && a.otp_setup_required == Some(true) {
                if let Some(s) = a.session.as_deref() {
                    let _ = http::post_with_session(&base, "/session/end", s, b"{}");
                }
                return post(reply(SessionResult::Rejected("otp_setup_required".into())));
            }
        }
        post(reply(match outcome {
            Ok(SessionOutcome::Accepted(a)) => match a.session {
                Some(s) if !s.is_empty() => SessionResult::Ok {
                    session: Secret::new(s),
                    expires_in: a.expires_in.unwrap_or(600),
                    account: a.account,
                    role: a.role,
                    can: a.can.unwrap_or_default(),
                },
                _ => SessionResult::Failed("서버 응답에 세션이 없습니다".into()),
            },
            Ok(SessionOutcome::Rejected(_, code)) if code == "otp_required" => SessionResult::OtpRequired,
            Ok(SessionOutcome::Rejected(_, code)) => SessionResult::Rejected(code),
            Err(e) => SessionResult::Failed(e.message()),
        }));
    });
}

/// 세션을 끝낸다 (`POST /session/end`). 창을 닫을 때 부르고, 결과는 기다리지 않는다.
pub fn end_session(shared: Arc<Shared>, session: Secret) {
    std::thread::spawn(move || {
        let base = shared.base.lock().unwrap().clone();
        let _ = http::post_with_session(&base, "/session/end", session.expose(), b"{}");
    });
}

/// 저장소 목록을 받는다 (`GET /repos`, 조회 토큰).
/// 로그인하면 서버가 목록을 새로 받아 오므로, `fetched_at` 이 로그인 시각(`since`) 이후가 될 때까지
/// 1초 간격으로 최대 15초 다시 묻는다. 그래도 안 바뀌면 있는 목록을 그대로 쓴다.
pub fn fetch_repos(shared: Arc<Shared>, since: i64) {
    std::thread::spawn(move || {
        let (base, token, _) = shared.target();
        let Some(token) = token else {
            return post(Msg::Repos(Err("서버에 등록돼 있지 않습니다".to_string())));
        };
        let deadline = now_unix() + 15;
        let mut last: Result<Box<RepoList>, String> = Err("저장소 목록을 받지 못했습니다".to_string());
        loop {
            match http::get_json::<RepoList>(&base, "/repos", &token, 15_000) {
                Ok(list) => {
                    let fresh = list.fetched_at.as_deref().and_then(parse_utc).is_some_and(|t| t >= since);
                    last = Ok(Box::new(list));
                    if fresh {
                        break;
                    }
                }
                Err(e @ (ApiError::Unauthorized | ApiError::SignerPending | ApiError::SignerDeclined)) => {
                    last = Err(e.message());
                    break;
                }
                // 0.13: admin 이 아닌 계정의 토큰에는 목록을 주지 않는다. 기다리지 않고 빈 목록으로 둔다.
                Err(ApiError::Http(403, _)) => {
                    last = Ok(Box::default());
                    break;
                }
                Err(e) => last = last.or(Err(e.message())),
            }
            if now_unix() >= deadline {
                break;
            }
            std::thread::sleep(Duration::from_secs(1));
        }
        post(Msg::Repos(last));
    });
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum StackOp {
    Add,
    Remove,
    Redeploy,
    Pause,
    Resume,
    Approve,
    Reject,
    Rollback,
    /// 이력을 다시 쓴 마지막 커밋을 새 기준으로 받는다 (v0.14). 이 PC 의 서명 키로 승인한다.
    AcceptHistory,
}

impl StackOp {
    fn path(self) -> &'static str {
        match self {
            StackOp::Add => "/stacks",
            StackOp::Remove => "/stacks/remove",
            StackOp::Redeploy => "/stacks/redeploy",
            StackOp::Pause => "/stacks/pause",
            StackOp::Resume => "/stacks/resume",
            StackOp::Approve | StackOp::Reject => "/deploys/approve",
            StackOp::Rollback => "/stacks/rollback",
            StackOp::AcceptHistory => "/stacks/accept-history",
        }
    }

    /// 이 역할로 보낼 수 있는 요청인가. 서버가 다시 확인하므로 여기서는 쓸데없는 요청만 줄인다.
    /// 스택 추가·제외·되돌리기는 `admin`, 나머지는 `deployer` 이상이다 (명세 6절).
    pub fn allowed(self, can: Can) -> bool {
        match self {
            StackOp::Add | StackOp::Remove | StackOp::Rollback => can.stacks,
            _ => can.redeploy,
        }
    }

    /// 결과가 이벤트로 오는 요청. 재배포는 접수로 끝난다.
    pub fn has_result(self) -> bool {
        self != StackOp::Redeploy
    }
}

/// 스택 요청에 덧붙는 값. 요청마다 쓰는 것만 채운다.
#[derive(Default)]
pub struct StackArgs {
    pub repo: Option<String>,
    pub branch: Option<String>,
    /// 일시정지 사유 (선택).
    pub reason: Option<String>,
    /// 승인·거부·되돌리기·이력 이어 받기의 대상 커밋.
    pub commit: Option<String>,
    /// 서명한 승인 `{payload, signature}` (이력 이어 받기, 서버 0.16 부터는 추가·제외도).
    pub approval: Option<serde_json::Value>,
    /// 제외하면서 정리할 것 (서버 0.16).
    pub cleanup: Option<&'static str>,
}

pub enum StackResult {
    /// 접수됐다(202). 결과는 이벤트로 온다.
    Accepted,
    /// 서버가 준 오류 코드.
    Rejected(String),
    Failed(String),
}

/// 스택 요청을 관리 세션으로 보낸다 (별도 스레드).
pub fn stack_request(shared: Arc<Shared>, op: StackOp, session: Secret, name: String, args: StackArgs) {
    std::thread::spawn(move || {
        let base = shared.base.lock().unwrap().clone();
        let action = match op {
            StackOp::Approve => Some("approve"),
            StackOp::Reject => Some("reject"),
            _ => None,
        };
        let req = StackRequest { name: &name, repo: args.repo.as_deref(), branch: args.branch.as_deref(), reason: args.reason.as_deref(), commit: args.commit.as_deref(), action, approval: args.approval.as_ref(), cleanup: args.cleanup };
        let body = match serde_json::to_vec(&req) {
            Ok(b) => b,
            Err(e) => return post(Msg::StackRequest(StackResult::Failed(e.to_string()))),
        };
        let outcome = http::post_with_session(&base, op.path(), session.expose(), &body);
        drop(session);
        post(Msg::StackRequest(match outcome {
            Ok(StackOutcome::Accepted) => StackResult::Accepted,
            Ok(StackOutcome::Rejected(_, code)) => StackResult::Rejected(code),
            Err(e) => StackResult::Failed(e.message()),
        }));
    });
}

/// 로그인·스택 요청의 오류 코드를 사람이 읽을 말로.
pub fn stack_error_text(code: &str) -> String {
    match code {
        "invalid_credentials" => "아이디 또는 비밀번호가 맞지 않습니다.".into(),
        "otp_required" => "OTP 코드를 입력하세요.".into(),
        "otp_setup_required" => OTP_SETUP_TEXT.into(),
        "otp_invalid" => "코드가 틀렸거나 이미 사용한 코드입니다. 새 코드가 나오면 다시 입력하세요.".into(),
        "otp_locked" => "OTP 코드를 여러 번 틀려 잠시 잠겼습니다. 잠시 후 다시 시도하세요.".into(),
        "session_required" => "로그인 시간이 지났습니다. 다시 로그인하세요.".into(),
        "forbidden" => "권한이 없습니다.".into(),
        "invalid_commit" => "커밋을 확인할 수 없습니다. 새로 고친 뒤 다시 시도하세요.".into(),
        "signature_required" => "이 PC의 서명 키로 승인해야 합니다. 다시 시도하세요.".into(),
        "invalid_name" => "스택 이름은 영문 소문자, 숫자, - 만 쓸 수 있습니다 (32자 이내, 첫 글자는 영문이나 숫자).".into(),
        "invalid_repo" => "등록할 수 없는 저장소입니다. 목록에서 다시 고르세요.".into(),
        "invalid_branch" => "브랜치 이름을 확인하세요.".into(),
        "bad_request" => "요청이 올바르지 않습니다. 입력한 내용을 확인하세요.".into(),
        "rate_limited" => "시도 횟수를 넘었습니다. 10분 후 다시 시도하세요.".into(),
        "not_found" => "서버에서 이 기능이 꺼져 있습니다.".into(),
        "unavailable" | "not_ready" => "서버가 응답하지 않습니다. 잠시 후 다시 시도하세요.".into(),
        other => format!("요청하지 못했습니다 ({other})."),
    }
}

// ───────────────────────── 관리 (명세 6.14) ─────────────────────────

/// 관리 세션으로 읽는 것.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum ManageGet {
    Me,
    Accounts,
    Settings,
}

pub enum ManageData {
    Me(Box<ManageMe>),
    Accounts(AccountList),
    Settings(ManageSettings),
}

/// `GET /manage/*` (별도 스레드). 오류는 서버의 오류 코드(`session_required`, `forbidden` …)나 문장이다.
pub fn manage_get(shared: Arc<Shared>, session: Secret, login: u64, what: ManageGet) {
    std::thread::spawn(move || {
        let base = shared.base.lock().unwrap().clone();
        let s = session.expose();
        let code = |e: ApiError| match e {
            ApiError::Unauthorized | ApiError::SignerPending | ApiError::SignerDeclined => "session_required".to_string(),
            ApiError::Http(_, Some(c)) => c,
            other => other.message(),
        };
        let result = match what {
            ManageGet::Me => http::get_json::<ManageMe>(&base, "/manage/me", s, 20_000).map(|m| ManageData::Me(Box::new(m))),
            ManageGet::Accounts => http::get_json::<AccountList>(&base, "/manage/accounts", s, 20_000).map(ManageData::Accounts),
            ManageGet::Settings => http::get_json::<ManageSettings>(&base, "/manage/settings", s, 20_000).map(ManageData::Settings),
        };
        drop(session);
        post(Msg::ManageData { login, what, result: result.map_err(code) });
    });
}

pub enum ManagePost {
    /// 202 면 `None` (결과는 이벤트로 온다), 200 이면 본문.
    Accepted(Option<serde_json::Value>),
    /// 서버가 준 오류 코드.
    Rejected(String),
    Failed(String),
}

/// `POST /manage/*` (별도 스레드). `body` 에 비밀번호가 들어 있을 수 있어 보낸 뒤 지운다.
pub fn manage_post(shared: Arc<Shared>, session: Secret, login: u64, path: &'static str, mut body: Vec<u8>, op: crate::manage::Op) {
    std::thread::spawn(move || {
        let base = shared.base.lock().unwrap().clone();
        let outcome = http::post_manage(&base, path, session.expose(), &body);
        body.iter_mut().for_each(|b| *b = 0);
        drop(session);
        let result = match outcome {
            Ok(ManageOutcome::Accepted(v)) => ManagePost::Accepted(v),
            Ok(ManageOutcome::Rejected(_, code)) => ManagePost::Rejected(code),
            Err(e) => ManagePost::Failed(e.message()),
        };
        post(Msg::ManagePosted { login, op, result });
    });
}

/// 계정마다 보일 저장소를 고를 목록 (`GET /repos`, 조회 토큰). 서버가 이미 받아 둔 목록을 그대로 쓴다.
pub fn fetch_repo_names(shared: Arc<Shared>) {
    std::thread::spawn(move || {
        let (base, token, _) = shared.target();
        let result = match token {
            None => Err("서버에 등록돼 있지 않습니다".to_string()),
            // 0.13: admin 이 아닌 계정의 토큰이면 403 이다. 오류로 보지 않고 목록을 비운다.
            Some(token) => match http::get_json::<RepoList>(&base, "/repos", &token, 15_000) {
                Err(ApiError::Http(403, _)) => Ok(RepoList::default()),
                other => other,
            }
            .map_err(|e| e.message())
            .map(|l| {
                let mut names: Vec<String> = l.repos.into_iter().map(|r| r.full_name).filter(|n| !n.is_empty()).collect();
                names.sort_by_key(|n| n.to_lowercase());
                names
            }),
        };
        post(Msg::ManageRepos(result));
    });
}

/// 관리 요청의 오류 코드를 사람이 읽을 말로.
pub fn manage_error_text(code: &str) -> String {
    match code {
        "invalid_credentials" => "현재 비밀번호가 맞지 않습니다.".into(),
        "weak_password" => "비밀번호는 10자 이상이어야 합니다.".into(),
        "otp_invalid" => "코드가 맞지 않습니다. 인증 앱에 나온 지금 코드를 넣으세요.".into(),
        "otp_setup_required" => "OTP로 로그인한 세션에서만 할 수 있습니다. OTP 코드로 다시 로그인하세요.".into(),
        "signature_required" => "이 요청에는 서명한 승인이 필요합니다.".into(),
        "self" => "자기 계정은 여기서 바꿀 수 없습니다. 자기 비밀번호는 내 계정 탭에서 바꿉니다.".into(),
        "fixed" => "서버 0.13부터 바꿀 수 없는 설정입니다.".into(),
        "invalid_role" => "역할을 고르세요.".into(),
        "invalid_name" => "이름은 영문, 숫자, . _ - 만 쓸 수 있습니다.".into(),
        "invalid_token" => "GitHub 토큰 형식이 아닙니다 (github_pat_… 또는 ghp_…).".into(),
        "invalid_repo" => "저장소 목록이 올바르지 않습니다.".into(),
        "forbidden" => "이 계정으로는 할 수 없습니다 (admin 전용).".into(),
        "not_found" => "서버가 앱의 관리 요청을 받지 않게 설정돼 있습니다 (remote_admin = false).".into(),
        other => stack_error_text(other),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 저장된 토큰을 읽는 동안(키체인 물음이 떠 있을 수 있다) 등록을 마쳤으면, 늦게 읽은 옛 토큰으로 덮어쓰지 않는다.
    #[test]
    fn late_saved_token_does_not_replace_a_new_one() {
        let url = "https://a.example/ops/v1".to_string();
        let shared = Shared::new(url.clone(), None);
        assert!(!shared.has_token());
        shared.load_saved_token(|base| (base == url).then(|| "old".into()));
        assert_eq!(shared.target().1.as_deref(), Some("old"));

        let shared = Shared::new(url, None);
        shared.load_saved_token(|_| {
            shared.set_token(Some("new".into()));
            Some("old".into())
        });
        assert_eq!(shared.target().1.as_deref(), Some("new"));

        // 주소가 없으면 읽지 않는다.
        Shared::new(String::new(), None).load_saved_token(|_| unreachable!());
    }

    /// 등록을 늦게 반영하는 서버: 한동안은 다시 묻고, 그 뒤에는 멈춘다.
    #[test]
    fn retries_for_a_while_after_enrolling() {
        assert!(settling(1000, 1000) && settling(1000, 1599));
        assert!(!settling(1000, 1600) && !settling(1000, 999) && !settling(0, now_unix()));
    }

    /// 새로 고침은 401 로 쉬던 상태 조회를 깨운다.
    #[test]
    fn refresh_wakes_a_denied_loop() {
        let s = Shared::new(String::new(), None);
        s.request_refresh();
        let t = Instant::now();
        nap(&s, s.generation.load(Ordering::SeqCst), Duration::from_secs(5), true);
        assert!(t.elapsed() < Duration::from_secs(2));
    }

    #[test]
    fn denied_events_retry() {
        let secs = |e, awaiting| denied_wait(&e, awaiting).as_secs();
        // 앱을 켠 직후: 상태 조회가 아직 답을 받지 못했어도 승인 대기면 곧 다시 묻는다
        assert_eq!(secs(ApiError::SignerPending, false), 30);
        assert_eq!(secs(ApiError::SignerPending, true), 30);
        assert_eq!(secs(ApiError::SignerDeclined, true), 86400);
        // 이유를 알려 주지 않는 옛 서버
        assert_eq!(secs(ApiError::Unauthorized, true), 30);
        assert_eq!(secs(ApiError::Unauthorized, false), 86400);
    }
}
