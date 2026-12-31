//! 설정(`settings.json`)과 실행 상태(`state.json`). 비밀 값은 여기에 두지 않는다.

use std::path::Path;

use serde::{de::DeserializeOwned, Deserialize, Serialize};

use crate::api::{event_after, Event};
use crate::paths;

// 서버마다 다른 값은 소스에 적지 않는다. 빌드할 때 저장소 최상위의 `.signet.env` 에서 읽어 넣는다 (`build.rs`).
// 파일이나 키가 없으면 빈 문자열이고, 그때는 기본값이 없는 것으로 다룬다.

/// 빌드에 넣은 값 그대로. 형식이 틀렸을 수 있으니 직접 쓰지 않고 `default_server()` 로 읽는다.
const BUILT_SERVER: &str = match option_env!("SIGNET_SERVER_URL") {
    Some(v) => v,
    None => "",
};

/// 빌드에 넣은 서버 주소. 없거나 형식이 틀렸으면(`build.rs` 가 경고한다) 빈 문자열이고, 그때는 첫 실행 안내에서 주소를 묻는다.
pub fn default_server() -> &'static str {
    usable_server(BUILT_SERVER)
}

fn usable_server(built: &'static str) -> &'static str {
    if valid_server_url(built) {
        built
    } else {
        ""
    }
}

/// 빌드에 올바른 서버 주소가 들어 있으면 앱은 그 주소로 고정된다: 주소를 묻지 않고, `settings.json` 의 값보다 먼저 쓴다.
/// 테스트용 폴더(`SIGNET_HOME`)를 쓸 때만 풀린다. 그때는 `settings.json` 에 가짜 서버 주소를 적어 테스트한다.
pub fn server_locked() -> bool {
    !default_server().is_empty() && std::env::var_os("SIGNET_HOME").is_none()
}

/// 입력받은 서버 주소: `https://호스트[:포트]/…/ops/v1` 만 받는다. 끝의 `/` 는 떼고 넘긴다.
pub fn valid_server_url(url: &str) -> bool {
    let Some(rest) = url.strip_prefix("https://") else { return false };
    let Some((authority, path)) = rest.split_once('/') else { return false };
    let (host, port) = authority.rsplit_once(':').map_or((authority, None), |(h, p)| (h, Some(p)));
    valid_host(host)
        && port.is_none_or(|p| p.parse::<u16>().is_ok())
        && path.ends_with("ops/v1")
        && url.len() <= 200
        && path.bytes().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'/' | b'.' | b'_' | b'-' | b'~'))
}

/// 목록에 보관하는 최근 이벤트 수.
const KEEP_EVENTS: usize = 300;

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(default)]
pub struct Settings {
    /// 화면 테마.
    pub theme: ThemeMode,
    /// 왼쪽 메뉴의 너비 (끌어서 바꾼다).
    pub sidebar_width: f32,
    /// 첫 실행 안내를 마쳤는지.
    pub onboarded: bool,
    /// 개인 키 파일 경로(`.pub` 없는 쪽).
    pub key_path: String,
    /// 서버에 등록한 기기 이름.
    pub device_name: String,
    pub server_url: String,
    /// 마지막 서명 뒤 이 시간이 지나면 잠근다. 0 이면 잠그지 않는다.
    pub auto_lock_minutes: u32,
    pub lock_on_session_lock: bool,
    pub lock_on_sleep: bool,
    /// 키가 풀려 있어 창 없이 서명했을 때 Windows 알림을 띄울지. 내가 하지 않은 서명을 알아채게 한다.
    pub notify_silent_sign: bool,
    /// info 이벤트도 Windows 알림으로 띄울지.
    pub notify_info: bool,
    /// 주 창을 닫으면 끝내지 않고 트레이로 숨길지. 끄면 닫을 때 앱이 끝난다.
    pub close_to_tray: bool,
    pub git: GitIntegration,
}

/// 화면 테마를 무엇에 맞출지.
#[derive(Serialize, Deserialize, Clone, Copy, PartialEq, Eq, Debug, Default)]
#[serde(rename_all = "lowercase")]
pub enum ThemeMode {
    Light,
    Dark,
    /// Windows 의 앱 모드를 따른다. 모르는 값도 이것으로 읽는다.
    #[default]
    #[serde(other)]
    System,
}

pub const SIDEBAR_DEFAULT: f32 = 232.0;
pub const SIDEBAR_MIN: f32 = 190.0;
pub const SIDEBAR_MAX: f32 = 380.0;

/// 왼쪽 메뉴 너비를 쓸 수 있는 범위로 맞춘다. 설정 파일의 이상한 값(NaN 등)은 기본값으로.
pub fn clamp_sidebar(w: f32) -> f32 {
    if w.is_finite() {
        w.clamp(SIDEBAR_MIN, SIDEBAR_MAX).round()
    } else {
        SIDEBAR_DEFAULT
    }
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            theme: ThemeMode::System,
            sidebar_width: SIDEBAR_DEFAULT,
            onboarded: false,
            key_path: String::new(),
            device_name: String::new(),
            server_url: default_server().to_string(),
            // 부팅 뒤 처음 쓸 때 한 번만 묻는다(사용자가 정한 것, HANDOVER 3절 3번). 풀린 동안 창 없이 한 서명은 알림으로 알린다.
            auto_lock_minutes: 0,
            lock_on_session_lock: false,
            lock_on_sleep: false,
            notify_silent_sign: true,
            notify_info: false,
            close_to_tray: true,
            git: GitIntegration::default(),
        }
    }
}

/// `gpg.ssh.program` 에 이 앱을 등록한 기록. 해제할 때 이전 값으로 되돌린다.
#[derive(Serialize, Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct GitIntegration {
    pub global: Option<Registration>,
    /// 서명 설정(`gpg.format` 등)을 처음 적용하기 전에 있던 값. 없던 키는 `None`. "제거"할 때 이 값으로 되돌린다.
    /// 이 기록이 없으면(0.13 전에 적용함) 전처럼 지우기만 한다.
    pub signing_before: Option<Vec<(String, Option<String>)>>,
}

#[derive(Serialize, Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Registration {
    /// 등록하기 전에 있던 값. 없었으면 `None`.
    pub previous: Option<String>,
    /// 등록할 때 적은 값.
    pub program: String,
}

#[derive(Serialize, Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct State {
    /// `/events` 를 이어 받을 위치.
    pub cursor: Option<String>,
    pub events: Vec<Event>,
    /// 사용자가 본 마지막 이벤트 id.
    pub seen_event: Option<String>,
    /// 이미 알린 낯선 커밋 (`스택:해시`).
    pub unknown_notified: Vec<String>,
}

impl State {
    /// 이어 받을 위치를 적는다. 위치가 뒤로 갔으면 서버의 기록이 새로 시작된 것이다(`true`).
    /// 전 기록의 번호는 새 번호와 비교할 수 없어 비운다. 두면 전에 읽은 알림이 다시 안 읽은 것이 된다.
    pub fn set_cursor(&mut self, new: String) -> bool {
        let reset = self.cursor.as_ref().is_some_and(|old| event_after(old, &new));
        if reset {
            self.events.clear();
            self.seen_event = None;
        }
        self.cursor = Some(new);
        reset
    }

    pub fn push_events(&mut self, new: &[Event]) {
        self.events.extend_from_slice(new);
        if self.events.len() > KEEP_EVENTS {
            let cut = self.events.len() - KEEP_EVENTS;
            self.events.drain(..cut);
        }
    }
}

fn load<T: DeserializeOwned + Default>(path: &Path) -> T {
    std::fs::read(path).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default()
}

fn save<T: Serialize>(path: &Path, v: &T) -> std::io::Result<()> {
    let tmp = path.with_extension("tmp");
    std::fs::write(&tmp, serde_json::to_vec_pretty(v).map_err(std::io::Error::other)?)?;
    std::fs::rename(&tmp, path)
}

impl Settings {
    pub fn load() -> Self {
        load(&paths::settings_file())
    }

    /// 고정된 서버 주소를 덮어쓴다. 저장된 값이 달랐으면 `true` (다른 서버의 이벤트 위치를 버려야 한다).
    pub fn apply_server_lock(&mut self) -> bool {
        self.lock_server(server_locked().then_some(default_server()))
    }

    fn lock_server(&mut self, fixed: Option<&str>) -> bool {
        match fixed {
            Some(url) if self.server_url != url => {
                self.server_url = url.to_string();
                true
            }
            _ => false,
        }
    }
    pub fn save(&self) {
        let _ = save(&paths::settings_file(), self);
    }
}

impl State {
    pub fn load() -> Self {
        load(&paths::state_file())
    }
    pub fn save(&self) {
        let _ = save(&paths::state_file(), self);
    }
}

/// 기기 이름 규칙: 영문·숫자·`.`·`_`·`-`, 1~32자, 첫 글자는 영문·숫자.
pub fn valid_device_name(name: &str) -> bool {
    let b = name.as_bytes();
    !b.is_empty()
        && b.len() <= 32
        && b[0].is_ascii_alphanumeric()
        && b.iter().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'_' | b'-'))
}

/// 스택 이름: 영문 소문자·숫자·`-`, 1~32자, 첫 글자는 영문·숫자. 서버에서 배포 폴더 이름이 된다.
pub fn valid_stack_name(name: &str) -> bool {
    let b = name.as_bytes();
    let ok = |c: &u8| c.is_ascii_lowercase() || c.is_ascii_digit();
    !b.is_empty() && b.len() <= 32 && ok(&b[0]) && b.iter().all(|c| ok(c) || *c == b'-')
}

/// `소유자/저장소`. 주소에 넣어도 되는 글자만 받는다.
pub fn valid_repo(repo: &str) -> bool {
    match repo.split_once('/') {
        Some((owner, name)) => {
            let part = |s: &str, max: usize, extra: &[u8]| !s.is_empty() && s.len() <= max && s != "." && s != ".." && s.bytes().all(|c| c.is_ascii_alphanumeric() || extra.contains(&c));
            part(owner, 39, b"-") && part(name, 100, b"._-")
        }
        None => false,
    }
}

pub fn valid_branch(branch: &str) -> bool {
    !branch.is_empty() && branch.len() <= 200 && !branch.starts_with('-') && branch.bytes().all(|c| c.is_ascii_graphic() && !matches!(c, b'~' | b'^' | b':' | b'?' | b'*' | b'[' | b'\\'))
}

/// 저장소 이름과 브랜치에서 스택 이름의 기본값을 만든다: 소문자로 바꾸고 허용되지 않는 글자는 `-` 로.
/// 같은 저장소의 두 번째 브랜치는 `<저장소>-<브랜치>`.
pub fn default_stack_name(repo_name: &str, branch: &str, second: bool) -> String {
    let raw = if second { format!("{repo_name}-{branch}") } else { repo_name.to_string() };
    let mut s: String = raw.to_ascii_lowercase().chars().map(|c| if c.is_ascii_lowercase() || c.is_ascii_digit() { c } else { '-' }).collect();
    while s.contains("--") {
        s = s.replace("--", "-");
    }
    let s = s.trim_matches('-');
    s.chars().take(32).collect::<String>().trim_end_matches('-').to_string()
}

/// 서버가 알려 준 호스트 이름을 브라우저로 열어도 되는지 (도메인 이름으로 쓸 수 있는 글자만).
pub fn valid_host(host: &str) -> bool {
    !host.is_empty() && host.len() <= 253 && host.contains('.') && !host.starts_with(['.', '-']) && host.bytes().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'-'))
}

/// 서버가 알려 준 주소를 브라우저로 열어도 되는지: `https://호스트[/경로]` 만.
pub fn valid_https_url(url: &str) -> bool {
    match url.strip_prefix("https://") {
        Some(rest) => {
            let host = rest.split(['/', '?', '#']).next().unwrap_or("");
            valid_host(host) && url.len() <= 300 && url.bytes().all(|c| c.is_ascii_graphic() && !matches!(c, b'"' | b'\'' | b'<' | b'>' | b'\\' | b'^' | b'`' | b'|'))
        }
        None => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cursor_going_back_starts_over() {
        let ev = |id: &str| Event { id: id.into(), ..Event::default() };
        let mut s = State { cursor: Some("000120".into()), events: vec![ev("000120")], seen_event: Some("000120".into()), ..State::default() };
        assert!(!s.set_cursor("000121".into()) && !s.set_cursor("000121".into()));
        assert_eq!((s.events.len(), s.seen_event.as_deref()), (1, Some("000120")));
        assert!(s.set_cursor("000003".into()));
        assert!(s.events.is_empty() && s.seen_event.is_none());
        assert_eq!(s.cursor.as_deref(), Some("000003"));
        assert!(!State::default().set_cursor("000003".into()), "처음 받는 위치");
    }

    #[test]
    fn device_names() {
        assert!(valid_device_name("dev-pc"));
        assert!(valid_device_name("a.b_c-1"));
        assert!(!valid_device_name(""));
        assert!(!valid_device_name("-pc"));
        assert!(!valid_device_name("내 PC"));
        assert!(!valid_device_name(&"a".repeat(33)));
    }

    #[test]
    fn defaults() {
        // 예전 설정 파일에 남아 있는 항목(없앤 `confirm_branches` 등)은 무시한다.
        let s: Settings = serde_json::from_str(r#"{"confirm_branches":["main"]}"#).unwrap();
        assert_eq!(s.server_url, default_server());
        // 이 항목이 없던 때의 설정 파일도 "닫을 때 트레이로" 로 읽힌다.
        assert!(s.close_to_tray);
        assert_eq!(s.theme, ThemeMode::System);
        assert_eq!(s.sidebar_width, SIDEBAR_DEFAULT);
        // 이 항목이 없던 때의 설정 파일도 창 없이 한 서명을 알린다. 잠금은 부팅 뒤 한 번 그대로다.
        assert!(s.notify_silent_sign);
        assert_eq!((s.auto_lock_minutes, s.lock_on_session_lock, s.lock_on_sleep), (0, false, false));
        assert!(s.git.signing_before.is_none());
    }

    #[test]
    fn theme_and_sidebar() {
        let s: Settings = serde_json::from_str(r#"{"theme":"dark","sidebar_width":300.4}"#).unwrap();
        assert_eq!(s.theme, ThemeMode::Dark);
        assert_eq!(clamp_sidebar(s.sidebar_width), 300.0);
        // 모르는 값은 시스템 따르기로 읽는다.
        let s: Settings = serde_json::from_str(r#"{"theme":"sepia"}"#).unwrap();
        assert_eq!(s.theme, ThemeMode::System);
        assert_eq!(serde_json::to_value(ThemeMode::Light).unwrap(), "light");
        assert_eq!(clamp_sidebar(10.0), SIDEBAR_MIN);
        assert_eq!(clamp_sidebar(9999.0), SIDEBAR_MAX);
        assert_eq!(clamp_sidebar(f32::NAN), SIDEBAR_DEFAULT);
    }

    #[test]
    fn events_are_capped() {
        let mut st = State::default();
        let many: Vec<Event> = (0..KEEP_EVENTS + 20).map(|i| Event { id: format!("{i:06}"), ..Default::default() }).collect();
        st.push_events(&many);
        assert_eq!(st.events.len(), KEEP_EVENTS);
        assert_eq!(st.events[0].id, "000020");
    }

    #[test]
    fn stack_inputs() {
        assert!(valid_stack_name("myapp") && valid_stack_name("shop-dev") && valid_stack_name("9a"));
        assert!(!valid_stack_name("") && !valid_stack_name("-x") && !valid_stack_name("MyApp") && !valid_stack_name("a_b") && !valid_stack_name(&"a".repeat(33)));
        assert!(valid_repo("octocat/Shop") && !valid_repo("Shop") && !valid_repo("a/b/c") && !valid_repo("a b/c"));
        assert!(valid_branch("main") && valid_branch("release/1.0") && !valid_branch("") && !valid_branch("a b") && !valid_branch("-x"));
        assert!(!valid_repo("octocat/..") && !valid_repo("/x") && !valid_repo("x/"));
        assert_eq!(default_stack_name("Shop", "main", false), "shop");
        assert_eq!(default_stack_name("Shop", "dev", true), "shop-dev");
        assert_eq!(default_stack_name("My_App.v2", "main", false), "my-app-v2");
        assert_eq!(default_stack_name("web", "feature/New_UI", true), "web-feature-new-ui");
        assert!(valid_stack_name(&default_stack_name(&"A".repeat(60), "main", false)));
        assert!(valid_server_url("https://example.com/ops/v1") && valid_server_url("https://example.com:8443/x/ops/v1"));
        // 고정된 주소는 저장된 값(다른 서버, 빈 값)을 덮는다. 고정이 없으면 그대로 둔다.
        let mut s = Settings { server_url: "https://old.example/ops/v1".into(), ..Default::default() };
        assert!(s.lock_server(Some("https://new.example/ops/v1")) && s.server_url == "https://new.example/ops/v1");
        assert!(!s.lock_server(Some("https://new.example/ops/v1")));
        let mut e = Settings { server_url: String::new(), ..Default::default() };
        assert!(e.lock_server(Some("https://new.example/ops/v1")));
        assert!(!e.lock_server(None) && e.server_url == "https://new.example/ops/v1");
        // 빌드에 넣은 값의 형식이 틀렸으면 기본값도 고정도 없는 것으로 다룬다. 첫 실행 때 주소를 묻는다.
        assert_eq!(usable_server("https://example.com/ops/v1"), "https://example.com/ops/v1");
        assert_eq!(usable_server("https://example.com"), "");
        assert_eq!(usable_server("example.com/ops/v1"), "");
        assert_eq!(usable_server(""), "");
        assert!(valid_server_url(default_server()) || default_server().is_empty());
        assert!(!valid_server_url("http://example.com/ops/v1") && !valid_server_url("https://example.com") && !valid_server_url("https://example.com/ops/v2"));
        assert!(!valid_server_url("https://example.com/ops/v1?x=1") && !valid_server_url("https:///ops/v1") && !valid_server_url("https://a b/ops/v1"));
        assert!(valid_host("shop.example.com") && !valid_host("localhost") && !valid_host("a b.c") && !valid_host("-x.y"));
        assert!(valid_https_url("https://shop.example.com") && valid_https_url("https://shop.example.com/app?x=1"));
        assert!(!valid_https_url("http://shop.example.com") && !valid_https_url("file:///c:/x") && !valid_https_url("https://a b.c") && !valid_https_url("https://x.y/\"calc"));
    }
}
