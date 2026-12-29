//! macOS: URLSession. 시스템의 프록시 설정과 인증서 신뢰를 그대로 쓴다.
//!
//! 요청 하나마다 세션을 새로 만들고 버린다. 쿠키·캐시·자격 증명은 남기지 않는다.

use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

use block2::DynBlock;
use objc2::rc::{autoreleasepool, Retained};
use objc2::runtime::ProtocolObject;
use objc2::{define_class, msg_send, AnyThread, DefinedClass};
use objc2_foundation::*;

use super::{Response, Url, MAX_BODY};

#[derive(Default)]
struct Progress {
    status: u32,
    body: Vec<u8>,
    too_big: bool,
    /// 끝났으면 결과. 실패했으면 오류 번호와 설명.
    done: Option<Result<(), (isize, String)>>,
}

type Shared = Arc<(Mutex<Progress>, Condvar)>;

define_class!(
    #[unsafe(super(NSObject))]
    #[name = "SignetHttpDelegate"]
    #[ivars = Shared]
    struct Delegate;

    unsafe impl NSObjectProtocol for Delegate {}
    unsafe impl NSURLSessionDelegate for Delegate {}

    unsafe impl NSURLSessionTaskDelegate for Delegate {
        /// 토큰이 다른 주소로 따라가지 않도록 리디렉션을 따르지 않는다. 받은 3xx 응답이 그대로 결과가 된다.
        #[unsafe(method(URLSession:task:willPerformHTTPRedirection:newRequest:completionHandler:))]
        fn redirect(&self, _s: &NSURLSession, _t: &NSURLSessionTask, _r: &NSHTTPURLResponse, _n: &NSURLRequest, answer: &DynBlock<dyn Fn(*mut NSURLRequest)>) {
            answer.call((std::ptr::null_mut(),));
        }

        #[unsafe(method(URLSession:task:didCompleteWithError:))]
        fn complete(&self, _s: &NSURLSession, task: &NSURLSessionTask, error: Option<&NSError>) {
            let (lock, cond) = &**self.ivars();
            let mut p = lock.lock().unwrap();
            if let Some(r) = task.response().and_then(|r| r.downcast::<NSHTTPURLResponse>().ok()) {
                p.status = r.statusCode() as u32;
            }
            p.done = Some(match error {
                Some(e) => Err((e.code(), e.localizedDescription().to_string())),
                None => Ok(()),
            });
            cond.notify_all();
        }
    }

    unsafe impl NSURLSessionDataDelegate for Delegate {
        #[unsafe(method(URLSession:dataTask:didReceiveData:))]
        fn data(&self, _s: &NSURLSession, task: &NSURLSessionDataTask, data: &NSData) {
            let mut p = self.ivars().0.lock().unwrap();
            if p.body.len() + data.len() > MAX_BODY {
                p.too_big = true;
                drop(p);
                task.cancel();
                return;
            }
            p.body.extend_from_slice(&data.to_vec());
        }
    }
);

impl Delegate {
    fn new(shared: Shared) -> Retained<Self> {
        let this = Self::alloc().set_ivars(shared);
        unsafe { msg_send![super(this), init] }
    }
}

fn describe(code: isize, text: &str) -> String {
    let hint = match code {
        -1001 => "시간 초과",
        -1003 => "서버 주소를 찾지 못함",
        -1004 => "서버 연결 안 됨",
        -1005 => "연결이 끊김",
        -1009 => "인터넷에 연결되어 있지 않음",
        -1206..=-1200 => "TLS 인증서 확인 실패",
        _ => text,
    };
    format!("{hint} (오류 {code})")
}

pub(super) fn send(method: &str, u: &Url, bearer: Option<&str>, json_body: Option<&[u8]>, receive_timeout_ms: i32) -> Result<Response, String> {
    autoreleasepool(|_| {
        let scheme = if u.secure { "https" } else { "http" };
        let url = NSURL::URLWithString(&NSString::from_str(&format!("{scheme}://{}:{}{}", u.host, u.port, u.path))).ok_or("주소를 읽지 못함")?;
        let req = NSMutableURLRequest::requestWithURL(&url);
        // 이 시간 동안 아무것도 오지 않으면 끊는다.
        let idle = (receive_timeout_ms.max(15_000) as f64) / 1000.0;
        req.setTimeoutInterval(idle);
        req.setCachePolicy(NSURLRequestCachePolicy::ReloadIgnoringLocalCacheData);
        req.setHTTPMethod(&NSString::from_str(method));
        let header = |name: &str, value: &str| req.setValue_forHTTPHeaderField(Some(&NSString::from_str(value)), &NSString::from_str(name));
        header("Accept", "application/json");
        header("User-Agent", "signet-client");
        if let Some(b) = json_body {
            header("Content-Type", "application/json");
            req.setHTTPBody(Some(&NSData::with_bytes(b)));
        }
        if let Some(t) = bearer {
            header("Authorization", &format!("Bearer {t}"));
        }

        let config = NSURLSessionConfiguration::ephemeralSessionConfiguration();
        config.setURLCache(None);
        config.setHTTPCookieStorage(None);
        config.setHTTPShouldSetCookies(false);
        config.setURLCredentialStorage(None);
        config.setTimeoutIntervalForRequest(idle);

        let shared: Shared = Arc::default();
        let delegate = Delegate::new(shared.clone());
        let session = unsafe { NSURLSession::sessionWithConfiguration_delegate_delegateQueue(&config, Some(ProtocolObject::from_ref(&*delegate)), None) };
        let task = session.dataTaskWithRequest(&req);
        task.resume();

        let (lock, cond) = &*shared;
        // 위의 시간 제한이 먼저 걸린다. 이것은 응답이 조금씩 끝없이 올 때를 막는다.
        let limit = Duration::from_secs_f64(idle * 2.0 + 30.0);
        let (mut p, timeout) = cond.wait_timeout_while(lock.lock().unwrap(), limit, |p| p.done.is_none()).unwrap();
        let result = match p.done.take() {
            _ if p.too_big => Err("응답이 너무 큽니다".to_string()),
            None if timeout.timed_out() => Err("시간 초과".to_string()),
            None => Err("응답을 받지 못함".to_string()),
            Some(Err((code, text))) => Err(describe(code, &text)),
            Some(Ok(())) => Ok(Response { status: p.status, body: std::mem::take(&mut p.body) }),
        };
        drop(p);
        // 세션은 끝낼 때까지 위임 객체를 붙들고 있다.
        session.invalidateAndCancel();
        result
    })
}
