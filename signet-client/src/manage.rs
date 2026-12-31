//! 관리 화면의 상태와 흐름 (서버 0.12, 명세 6.14).
//!
//! 웹 화면은 보기만 하고, 계정·서명 키·GitHub·서버 설정의 관리는 앱이 한다.
//! - 관리 세션(`POST /session`)은 이 화면에 있는 동안 메모리에만 둔다. 다른 화면으로 옮기면 끝낸다.
//! - 쓰기는 전부 `202` 로 접수되고 결과는 이벤트로 온다. 관리 이벤트는 admin 에게만 보이므로,
//!   누구나 하는 일(내 비밀번호, 내 OTP)은 접수로 끝내고, admin 의 일은 이벤트를 기다린다.
//! - 믿는 범위를 넓히거나 무언가를 발급하는 일(서명 키 승인, 저장소 소유자 추가, 보안 설정 끄기, 계정 만들기,
//!   admin 으로 올리기, 다른 admin·승인자의 재설정)은 이 PC 의 서명 키로 서명한 승인을 붙인다 (서버 0.13).
//!   서명 창에 무엇을 승인하는지 보이고, 매번 키 암호를 묻는다.
//! - 계정 만들기와 비밀번호 재설정은 비밀번호를 보내지 않고 앱이 계산한 scrypt 기록(`pw`)을 보낸다.
//!   승인이 그 해시에 묶이기 때문이다 (`signet::pwhash`).

use serde_json::{json, Value};
use signet::api::{self, AccountInfo, AccountList, Event, ManageMe, ManageSettings, OtpBegin};
use signet::pwhash::{self, PwRecord};
use signet::util::{iso_utc, now_unix, random_hex, Secret};

use crate::app::{Alert, App, EditId, View, WinKind};
use crate::net::{self, ManageData, ManageGet, ManagePost};

/// 서버의 역할 이름 (`accounts.ROLES`). 화면에는 `role_label` 로 적는다.
pub const ROLES: [&str; 3] = ["viewer", "deployer", "admin"];
/// 접수한 뒤 결과 이벤트를 기다리는 시간.
const RESULT_WAIT_SECS: i64 = 60;
/// 승인 서명의 기한. 서버는 10분 안을 받는다.
pub(crate) const APPROVE_TTL_SECS: i64 = 300;

pub fn role_label(role: &str) -> &'static str {
    match role {
        "admin" => "관리자",
        "deployer" => "배포 담당",
        "viewer" => "보기 전용",
        _ => "알 수 없음",
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Tab {
    #[default]
    Me,
    Signers,
    Accounts,
    Github,
    Server,
}

/// 서버에 보내는 관리 요청 하나.
#[derive(Clone, PartialEq, Debug)]
pub enum Op {
    Password,
    OtpBegin,
    OtpConfirm,
    SignerApprove { fp: String, name: String, replaces: bool },
    SignerReject { fp: String, name: String },
    /// 같은 이름의 키가 둘일 수 있어 지문으로 고른다 (서버 0.15.7).
    SignerRemove { fp: String, name: String },
    /// `op` 는 `add`·`role`·`passwd`·`clear_otp`·`remove`·`repos`. `role` 은 `add`·`role` 에만.
    Account { op: &'static str, name: String, role: Option<String> },
    GhToken,
    OwnerAdd(String),
    OwnerRemove(String),
    Setting { key: &'static str, value: bool },
}

pub fn setting_label(key: &str) -> &'static str {
    match key {
        "signer_approval" => "서명 키 등록 시 관리자 승인",
        "require_otp" => "OTP 필수",
        _ => "설정",
    }
}

impl Op {
    pub fn label(&self) -> String {
        match self {
            Op::Password => "비밀번호 변경".into(),
            Op::OtpBegin | Op::OtpConfirm => "OTP 켜기".into(),
            Op::SignerApprove { name, .. } => format!("서명 키 승인: {name}"),
            Op::SignerReject { name, .. } => format!("서명 키 거부: {name}"),
            Op::SignerRemove { name, .. } => format!("서명 키 제거: {name}"),
            Op::Account { op, name, role } => match *op {
                "add" => format!("계정 추가: {name}"),
                "role" => format!("역할 변경: {name} → {}", role_label(role.as_deref().unwrap_or(""))),
                "passwd" => format!("비밀번호 재설정: {name}"),
                "clear_otp" => format!("OTP 해제: {name}"),
                "remove" => format!("계정 삭제: {name}"),
                "repos" => format!("보이는 저장소 변경: {name}"),
                other => format!("{other}: {name}"),
            },
            Op::GhToken => "GitHub 토큰 교체".into(),
            Op::OwnerAdd(o) => format!("저장소 소유자 추가: {o}"),
            Op::OwnerRemove(o) => format!("저장소 소유자 삭제: {o}"),
            Op::Setting { key, value } => format!("{} {}", setting_label(key), if *value { "켜기" } else { "끄기" }),
        }
    }

    fn path(&self) -> &'static str {
        match self {
            Op::Password => "/manage/password",
            Op::OtpBegin | Op::OtpConfirm => "/manage/otp",
            Op::SignerApprove { .. } | Op::SignerReject { .. } => "/manage/signers/approve",
            Op::SignerRemove { .. } => "/manage/signers/remove",
            Op::Account { .. } => "/manage/accounts",
            Op::GhToken | Op::OwnerAdd(_) | Op::OwnerRemove(_) => "/manage/github",
            Op::Setting { .. } => "/manage/settings",
        }
    }

    /// 성공하면 나는 이벤트. `None` 이면 접수로 끝낸다 (admin 이 아닌 계정에는 관리 이벤트가 오지 않는다).
    fn done_kind(&self) -> Option<&'static str> {
        Some(match self {
            Op::Password | Op::OtpBegin | Op::OtpConfirm => return None,
            Op::SignerApprove { .. } => "signer_added",
            Op::SignerReject { .. } => "signer_declined",
            Op::SignerRemove { .. } => "signer_removed",
            Op::Account { op: "add", .. } => "account_added",
            Op::Account { op: "remove", .. } => "account_removed",
            Op::Account { .. } => "account_changed",
            Op::GhToken => "gh_token_changed",
            Op::OwnerAdd(_) | Op::OwnerRemove(_) => "owners_changed",
            Op::Setting { .. } => "settings_changed",
        })
    }

    /// 이 이벤트가 이 요청의 결과인가. `me` 는 요청한 계정이다. 다른 관리자의 일이 끝난 것은 `None`.
    /// `Some(true)` 는 반영, `Some(false)` 는 거부.
    fn outcome(&self, e: &Event, me: Option<&str>) -> Option<bool> {
        let by_me = |e: &Event| me.is_none_or(|m| e.is_about("account", m));
        if e.kind == "admin_rejected" {
            return by_me(e).then_some(false);
        }
        if Some(e.kind.as_str()) != self.done_kind() {
            return None;
        }
        // 계정 이벤트의 account 는 대상 계정이고, 설정·토큰·소유자 이벤트의 account 는 바꾼 계정이다.
        let mine = match self {
            Op::Account { name, .. } => e.is_about("account", name),
            Op::SignerApprove { fp, .. } | Op::SignerReject { fp, .. } => e.is_about("fingerprint", fp),
            Op::SignerRemove { fp, name } => e.is_about("principal", name) && e.is_about("fingerprint", fp),
            _ => by_me(e),
        };
        mine.then_some(true)
    }

    /// 비밀번호를 앱에서 scrypt 로 계산해 `pw` 로 보내는 일 (계정 만들기, 비밀번호 재설정).
    pub fn hashes_password(&self) -> bool {
        matches!(self, Op::Account { op: "add" | "passwd", .. })
    }

    /// 서명한 승인이 필요한 일이면 `(action, target)` (명세 6.14 의 표).
    /// `protected` 는 대상 계정이 admin 이거나 어느 스택의 승인자인지(재설정에만 쓴다).
    /// `pw` 는 계정 만들기·재설정에서 보낼 scrypt 기록이다. 승인이 그 해시 앞 16자에 묶인다.
    pub fn approval(&self, protected: bool, pw: Option<&str>) -> Option<(&'static str, String)> {
        let pw = pw.unwrap_or("");
        match self {
            Op::SignerApprove { fp, .. } => Some(("signer_approve", fp.clone())),
            Op::OwnerAdd(o) => Some(("owner_add", o.clone())),
            Op::Setting { key, value: false } => Some(("setting_off", key.to_string())),
            Op::Account { op: "add", name, role } => Some(("account_add", format!("{name}:{}:{pw}", role.as_deref().unwrap_or("")))),
            Op::Account { op: "role", name, role } if role.as_deref() == Some("admin") => Some(("account_admin", name.clone())),
            Op::Account { op: "passwd", name, .. } if protected => Some(("account_reset", format!("passwd:{name}:{pw}"))),
            Op::Account { op: "clear_otp", name, .. } if protected => Some(("account_reset", format!("clear_otp:{name}"))),
            _ => None,
        }
    }

    /// 보내기 전에 한 번 더 묻는 일.
    pub fn needs_confirm(&self) -> bool {
        matches!(
            self,
            Op::SignerReject { .. } | Op::SignerRemove { .. } | Op::OwnerRemove(_) | Op::Account { op: "remove" | "clear_otp" | "role", .. }
        ) || matches!(self, Op::SignerApprove { replaces: true, .. })
    }

    /// 확인을 물을 때 적는 말.
    pub fn confirm_text(&self) -> String {
        match self {
            Op::SignerApprove { name, .. } => {
                format!("같은 이름({name})의 기존 기기가 있습니다. 승인하면 그 기기는 조회가 끊기고 다시 등록해야 합니다. 승인할까요?")
            }
            Op::SignerReject { name, .. } => format!("{name}의 등록 요청을 거부합니다. 그 PC는 다시 등록해야 합니다."),
            Op::SignerRemove { fp, name } => format!("서명 키 {name}({})을(를) 허용 목록에서 뺍니다. 그 키로 서명한 커밋은 더 배포되지 않고, 그 PC의 조회 토큰도 끊깁니다. 뺀 키는 다시 등록할 수 없습니다.", crate::dialogs::short_fp(fp)),
            Op::OwnerRemove(o) => format!("저장소 소유자 {o}을(를) 뺍니다. 그 소유자의 저장소는 새로 추가할 수 없습니다."),
            Op::Account { op: "remove", name, .. } => format!("계정 {name}을(를) 지웁니다. 그 계정으로 등록한 서명 키는 그대로 남습니다."),
            Op::Account { op: "clear_otp", name, .. } => format!("{name}의 OTP를 해제합니다. 그 계정은 비밀번호만으로 로그인하게 됩니다."),
            Op::Account { op: "role", name, role } => format!("{name}의 역할을 '{}'(으)로 바꿉니다.", role_label(role.as_deref().unwrap_or(""))),
            other => format!("{}을(를) 진행할까요?", other.label()),
        }
    }
}

/// 관리 화면에서 일어나는 동작.
#[derive(Clone, PartialEq, Debug)]
pub enum MAct {
    Tab(Tab),
    Login,
    Logout,
    Reload,
    /// 요청을 고른다. 확인이 필요하면 묻고, 아니면 바로 보낸다.
    Go(Op),
    Confirm,
    CancelConfirm,
    OtpCancel,
    CloseNotice,
    /// 계정 하나를 펼쳐 고친다. 같은 것을 다시 누르면 접는다.
    AcctSelect(String),
    AcctRepoToggle(String),
    /// 보이는 저장소를 전부로 / 고른 것만으로.
    AcctReposAll(bool),
    AddRole(&'static str),
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Phase {
    #[default]
    Login,
    LoggingIn,
    Ready,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum NoticeKind {
    Ok,
    Info,
    Error,
}

/// 승인에 서명한 뒤 할 일.
pub enum ApproveFor {
    /// 관리 요청에 붙여 보낸다.
    /// 관리 요청은 서명하는 사이에 로그인이 끝났거나 바뀌었으면 보내지 않는다 (`Manage::login`).
    Manage { login: u64, op: Op, body: Value },
    /// 이미 허용된 이 키로 조회 토큰을 다시 받는다 (등록 화면, `token_renew`).
    Renew,
    /// 스택 요청 창의 승인: 이력 이어 받기(`history_accept`), 추가(`stack_add`), 제외(`stack_remove`).
    /// 세션은 창이 들고 있다. 같은 대상(`target`)을 기다리는 창에만 붙인다.
    Stack { name: String, target: String, title: &'static str },
}

/// 서명한 승인을 기다리는 요청. 서명 창이 이것을 들고 있다.
pub struct ApproveJob {
    pub purpose: ApproveFor,
    pub payload: String,
    /// 승인을 만든 때. 기한은 여기서부터 센다.
    pub issued: i64,
    /// 서명 창에 적는 말: 무엇을, 무엇에, 어느 서버에.
    pub what: String,
    pub target: String,
    /// 새 서명 키를 승인할 때 그 지문 전체. 사람이 새 PC 의 지문과 견준다.
    pub fp: Option<String>,
    pub server: String,
}

impl ApproveJob {
    /// 서명 창을 오래 띄워 두어 보내도 서버가 기한으로 거부할 승인인가. 가는 시간을 빼고 센다.
    fn too_late(&self, now: i64) -> bool {
        now - self.issued >= APPROVE_TTL_SECS - 30
    }

    /// 오류 알림 앞에 붙이는 이름.
    pub fn label(&self) -> String {
        match &self.purpose {
            ApproveFor::Manage { op, .. } => op.label(),
            ApproveFor::Renew => "토큰 다시 받기".into(),
            ApproveFor::Stack { .. } => self.what.clone(),
        }
    }

    /// 서명 창의 제목.
    pub fn title(&self) -> &'static str {
        match &self.purpose {
            ApproveFor::Manage { .. } => "관리 요청을 승인합니다",
            ApproveFor::Renew => "이 키로 토큰을 다시 받습니다",
            ApproveFor::Stack { title, .. } => title,
        }
    }
}

/// 저장소 이름은 대소문자를 가리지 않는다: 서버는 소문자로 저장하고, 목록은 GitHub 의 표기 그대로 온다.
pub fn has_repo(list: &[String], repo: &str) -> bool {
    list.iter().any(|r| r.eq_ignore_ascii_case(repo))
}

fn toggle_repo(list: &mut Vec<String>, repo: String) {
    if has_repo(list, &repo) {
        list.retain(|r| !r.eq_ignore_ascii_case(&repo));
    } else {
        list.push(repo);
    }
}

/// 로그인을 끝낼 때 아직 결과를 모르던 요청. 화면을 떠났거나 다시 로그인했어도 결과는 알린다.
struct Left {
    login: u64,
    op: Op,
    /// 요청한 계정.
    me: Option<String>,
    at: i64,
}

#[derive(Default)]
pub struct Manage {
    pub phase: Phase,
    pub need_otp: bool,
    /// 로그인 창의 오류.
    pub error: Option<String>,
    session: Option<Secret>,
    session_until: i64,
    /// 로그인 번호. 세션을 끝낼 때마다 는다. 앞 로그인의 뒤늦은 답을 가려낸다.
    login: u64,
    pub tab: Tab,
    pub me: Option<ManageMe>,
    pub accounts: Option<AccountList>,
    pub settings: Option<ManageSettings>,
    /// 데이터마다 읽지 못한 이유. 그 데이터를 다시 읽으면 지운다.
    pub load_errors: Vec<(ManageGet, String)>,
    /// OTP 켜기의 첫 단계 응답 (QR 과 비밀값).
    pub otp_setup: Option<OtpBegin>,
    /// 서버로 가는 중인 요청.
    pub sending: Option<Op>,
    /// 접수됐고 결과 이벤트를 기다리는 요청과 보낸 때.
    pub waiting: Option<(Op, i64)>,
    pub notice: Option<(NoticeKind, String)>,
    /// 보내기 전에 확인을 묻는 요청.
    pub confirm: Option<Op>,
    /// 계정마다 보일 저장소를 고르는 목록 (`/repos`).
    pub repo_names: Option<Result<Vec<String>, String>>,
    /// 펼친 계정과, 그 계정에서 고르고 있는 저장소 (`None` 이면 전부).
    pub acct: Option<String>,
    pub acct_repos: Option<Vec<String>>,
    pub add_role: Option<&'static str>,
    /// 앞 로그인에서 보냈고 아직 결과를 모르는 요청.
    left: Vec<Left>,
}

impl Manage {
    /// 로그인을 끝낸 상태. 고르던 탭과 알림, 결과를 모르는 요청은 남긴다.
    fn ended(&mut self, why: Option<String>, now: i64) -> Manage {
        let mut left = std::mem::take(&mut self.left);
        let me = self.me.as_ref().and_then(|m| m.account.clone());
        let open = self.sending.take().or(self.waiting.take().map(|(op, _)| op));
        left.extend(open.map(|op| Left { login: self.login, op, me, at: now }));
        Manage { tab: self.tab, notice: self.notice.take(), login: self.login + 1, error: why, left, ..Manage::default() }
    }

    /// 앞 로그인의 요청이면 목록에서 꺼낸다.
    fn take_left(&mut self, login: u64, op: &Op) -> Option<Left> {
        let i = self.left.iter().position(|l| l.login == login && &l.op == op)?;
        Some(self.left.remove(i))
    }

    /// 이 이벤트가 앞 로그인의 요청 하나의 결과면 꺼낸다.
    fn left_outcome(&mut self, e: &Event) -> Option<(Op, bool)> {
        let (i, ok) = self.left.iter().enumerate().find_map(|(i, l)| Some((i, l.op.outcome(e, l.me.as_deref())?)))?;
        Some((self.left.remove(i).op, ok))
    }

    /// 개발용 미리 보기: 서버 없이 로그인한 것처럼 둔다.
    #[cfg(debug_assertions)]
    pub fn preview_login(&mut self, me: ManageMe) {
        self.session = Some(Secret::new("preview".to_string()));
        self.phase = Phase::Ready;
        self.error = None;
        self.need_otp = false;
        self.me = Some(me);
    }

    pub fn logged_in(&self) -> bool {
        self.session.is_some()
    }

    pub fn busy(&self) -> bool {
        self.sending.is_some() || self.waiting.is_some()
    }

    /// 지금과 같은 역할로 바꾸는 요청인가. 바뀌는 것이 없으니 묻지도 보내지도 않는다.
    fn is_current_role(&self, op: &Op) -> bool {
        let Op::Account { op: "role", name, role } = op else { return false };
        self.accounts.iter().flat_map(|l| &l.accounts).any(|a| &a.name == name && a.role.is_some() && &a.role == role)
    }

    /// 계정 탭에서 고를 저장소: `/repos` 의 목록에, 그 계정에 이미 허용됐지만 목록에 없는 것을 더한 것.
    /// 목록에 없는 것(지웠거나 이름을 바꾼 저장소)도 보여야 뺄 수 있다.
    pub fn repo_choices(&self, a: &AccountInfo) -> Vec<String> {
        let mut names = match &self.repo_names {
            Some(Ok(v)) => v.clone(),
            _ => Vec::new(),
        };
        for r in a.repos.iter().flatten() {
            if !has_repo(&names, r) {
                names.push(r.clone());
            }
        }
        names
    }

    /// 데이터 하나를 읽은 결과를 적는다. 다른 데이터의 오류는 그대로 둔다.
    fn set_load(&mut self, what: ManageGet, error: Option<String>) {
        self.load_errors.retain(|(w, _)| *w != what);
        self.load_errors.extend(error.map(|e| (what, e)));
    }

    /// 화면에 보일 오류. 같은 말은 한 번만.
    pub fn load_error_texts(&self) -> Vec<&str> {
        let mut out: Vec<&str> = Vec::new();
        for (_, e) in &self.load_errors {
            if !out.contains(&e.as_str()) {
                out.push(e);
            }
        }
        out
    }

    pub fn is_admin(&self) -> bool {
        // OTP 를 켜는 세션이면 관리자라도 다른 탭을 열지 않는다 (서버가 막는다).
        self.me.as_ref().is_some_and(|m| m.is_admin() && !m.setup_only())
    }
}

impl App {
    fn mg_notice(&mut self, kind: NoticeKind, text: impl Into<String>) {
        self.manage.notice = Some((kind, text.into()));
        self.invalidate(WinKind::Main);
    }

    /// 앞 로그인에서 보낸 요청의 소식. 다른 화면에 있어도 보이게 알린다.
    fn mg_late(&mut self, kind: NoticeKind, text: String) {
        if self.view != View::Manage {
            self.toast(&text);
        }
        self.mg_notice(kind, text);
    }

    /// 관리 세션을 끝내고 로그인 창으로 돌아간다. 고르던 탭과 알림은 남긴다.
    pub fn manage_logout(&mut self, why: Option<String>) {
        let m = &mut self.manage;
        if let Some(s) = m.session.take() {
            net::end_session(self.net.clone(), s);
        }
        *m = m.ended(why, now_unix());
        for id in MANAGE_SECRETS {
            self.set_edit(WinKind::Main, *id, "");
        }
        self.set_edit(WinKind::Main, EditId::Password, "");
        self.set_edit(WinKind::Main, EditId::Otp, "");
        self.invalidate(WinKind::Main);
    }

    /// 관리 화면으로 들어왔다. 로그인돼 있으면 데이터를 새로 읽는다.
    pub fn manage_enter(&mut self) {
        if self.manage.logged_in() {
            self.manage_reload();
        } else if self.manage.phase == Phase::Login {
            self.focus_edit(WinKind::Main, EditId::User);
        }
    }

    fn manage_reload(&mut self) {
        let Some(s) = self.manage.session.as_ref().map(Secret::duplicate) else { return };
        net::manage_get(self.net.clone(), s, self.manage.login, ManageGet::Me);
        self.net.request_refresh();
    }

    fn manage_login(&mut self) {
        let m = WinKind::Main;
        if self.manage.phase != Phase::Login {
            return;
        }
        let user = self.edit_text(m, EditId::User).trim().to_string();
        let password = Secret::new(self.edit_text(m, EditId::Password));
        let otp = self.edit_text(m, EditId::Otp).trim().to_string();
        if user.is_empty() || password.is_empty() {
            self.manage.error = Some("아이디와 비밀번호를 입력하세요.".into());
            return;
        }
        if self.manage.need_otp && otp.is_empty() {
            self.manage.error = Some("OTP 코드를 입력하세요.".into());
            return;
        }
        self.manage.error = None;
        self.manage.phase = Phase::LoggingIn;
        // 코드는 한 번만 쓸 수 있다. 보낸 코드는 칸에서 지운다.
        self.set_edit(m, EditId::Otp, "");
        let need_otp = self.manage.need_otp;
        net::login(self.net.clone(), user, password, need_otp.then_some(otp), Some(self.manage.login));
    }

    pub fn on_manage_session(&mut self, login: u64, r: net::SessionResult) {
        let m = WinKind::Main;
        if login != self.manage.login || self.manage.phase != Phase::LoggingIn {
            // 그사이 화면을 떠났다. 받은 세션은 바로 끝낸다.
            if let net::SessionResult::Ok { session, .. } = r {
                net::end_session(self.net.clone(), session);
            }
            return;
        }
        match r {
            net::SessionResult::Ok { session, expires_in, .. } => {
                self.manage.session = Some(session);
                self.manage.session_until = now_unix() + expires_in as i64;
                self.manage.phase = Phase::Ready;
                self.manage.need_otp = false;
                self.manage.error = None;
                self.set_edit(m, EditId::Password, "");
                self.manage_reload();
            }
            net::SessionResult::OtpRequired => {
                self.manage.need_otp = true;
                self.manage.phase = Phase::Login;
                self.focus_edit(m, EditId::Otp);
            }
            net::SessionResult::Rejected(code) => {
                self.manage.phase = Phase::Login;
                self.manage.error = Some(net::stack_error_text(&code));
                // OTP 코드만 다시 물을 때는 비밀번호를 남긴다. 그 밖에는 비밀번호도 다시 입력한다.
                let otp_only = code == "otp_invalid" || code == "otp_locked";
                if !otp_only {
                    self.set_edit(m, EditId::Password, "");
                }
                self.focus_edit(m, if otp_only { EditId::Otp } else { EditId::Password });
            }
            net::SessionResult::Failed(e) => {
                self.manage.phase = Phase::Login;
                self.set_edit(m, EditId::Password, "");
                self.manage.error = Some(format!("로그인하지 못했습니다. {e}"));
            }
        }
        self.invalidate(m);
    }

    pub fn on_manage_data(&mut self, login: u64, what: ManageGet, result: Result<ManageData, String>) {
        if !self.manage.logged_in() || login != self.manage.login {
            return;
        }
        if result.is_ok() {
            self.manage.set_load(what, None);
        }
        match result {
            Ok(ManageData::Me(me)) => {
                let admin = me.is_admin() && !me.setup_only();
                self.manage.me = Some(*me);
                if admin {
                    if let Some(s) = self.manage.session.as_ref().map(Secret::duplicate) {
                        net::manage_get(self.net.clone(), s, login, ManageGet::Accounts);
                    }
                    if let Some(s) = self.manage.session.as_ref().map(Secret::duplicate) {
                        net::manage_get(self.net.clone(), s, login, ManageGet::Settings);
                    }
                    // 로그인할 때와 "새로 고침" 때마다 새로 받는다.
                    self.manage_fetch_repos();
                } else if self.manage.tab != Tab::Me {
                    self.manage.tab = Tab::Me;
                }
            }
            Ok(ManageData::Accounts(a)) => self.manage.accounts = Some(a),
            Ok(ManageData::Settings(s)) => self.manage.settings = Some(s),
            Err(code) if code == "session_required" => {
                self.manage_logout(Some(net::stack_error_text("session_required")));
            }
            Err(code) => {
                let text = match code.as_str() {
                    "otp_setup_required" => "이 계정은 OTP를 켜야 관리 기능을 쓸 수 있습니다. OTP를 켜고 OTP 코드로 다시 로그인하세요.".to_string(),
                    _ if what == ManageGet::Me => format!("계정 정보를 읽지 못했습니다. {}", net::manage_error_text(&code)),
                    _ => net::manage_error_text(&code),
                };
                self.manage.set_load(what, Some(text));
            }
        }
        self.invalidate(WinKind::Main);
    }

    /// 저장소 이름 목록을 받는다. 전에 받지 못했으면 그 오류를 지우고 다시 묻는다.
    fn manage_fetch_repos(&mut self) {
        if matches!(self.manage.repo_names, Some(Err(_))) {
            self.manage.repo_names = None;
        }
        net::fetch_repo_names(self.net.clone());
    }

    pub fn on_manage_repos(&mut self, r: Result<Vec<String>, String>) {
        // 새로 받지 못했으면 전에 받은 목록을 그대로 쓴다.
        if r.is_ok() || !matches!(self.manage.repo_names, Some(Ok(_))) {
            self.manage.repo_names = Some(r);
        }
        self.invalidate(WinKind::Main);
    }

    pub fn manage_action(&mut self, a: MAct) {
        let m = WinKind::Main;
        match a {
            MAct::Tab(t) => {
                if self.manage.tab != t {
                    self.manage.tab = t;
                    self.manage.confirm = None;
                    self.scroll.remove(&crate::app::ScrollId::Page);
                }
            }
            MAct::Login => self.manage_login(),
            MAct::Logout => self.manage_logout(None),
            MAct::Reload => {
                self.manage_reload();
                self.toast("새로 고침 중");
            }
            MAct::Go(op) => {
                if self.manage.busy() || self.manage.is_current_role(&op) {
                    return;
                }
                if op.needs_confirm() {
                    self.manage.confirm = Some(op);
                } else {
                    self.manage_start(op);
                }
            }
            MAct::Confirm => {
                if let Some(op) = self.manage.confirm.take() {
                    self.manage_start(op);
                }
            }
            MAct::CancelConfirm => self.manage.confirm = None,
            MAct::OtpCancel => {
                self.manage.otp_setup = None;
                self.set_edit(m, EditId::MOtpCode, "");
            }
            MAct::CloseNotice => self.manage.notice = None,
            MAct::AcctSelect(name) => {
                if self.manage.acct.as_deref() == Some(name.as_str()) {
                    self.manage.acct = None;
                } else {
                    self.manage.acct_repos = self.manage.accounts.as_ref().and_then(|l| l.accounts.iter().find(|a| a.name == name)).and_then(|a| a.repos.clone());
                    self.manage.acct = Some(name);
                    self.set_edit(m, EditId::MAcctPass, "");
                    if !matches!(self.manage.repo_names, Some(Ok(_))) {
                        self.manage_fetch_repos();
                    }
                }
                self.manage.confirm = None;
            }
            MAct::AcctRepoToggle(repo) => {
                toggle_repo(self.manage.acct_repos.get_or_insert_with(Vec::new), repo);
            }
            MAct::AcctReposAll(true) => self.manage.acct_repos = None,
            // 이미 "고른 것만" 이면 고른 것을 그대로 둔다.
            MAct::AcctReposAll(false) => {
                self.manage.acct_repos.get_or_insert_with(Vec::new);
            }
            MAct::AddRole(r) => self.manage.add_role = Some(r),
        }
        self.invalidate(m);
    }

    /// 입력 칸과 고른 값으로 요청의 본문을 만든다. 부족한 것이 있으면 사람이 읽을 수 있는 이유.
    fn manage_body(&self, op: &Op) -> Result<Value, String> {
        let m = WinKind::Main;
        let text = |id| self.edit_text(m, id);
        Ok(match op {
            Op::Password => {
                let (cur, new, again) = (text(EditId::MCurPass), text(EditId::MNewPass), text(EditId::MNewPass2));
                if cur.is_empty() {
                    return Err("현재 비밀번호를 입력하세요.".into());
                }
                if new.chars().count() < 10 {
                    return Err("새 비밀번호는 10자 이상이어야 합니다.".into());
                }
                if new != again {
                    return Err("새 비밀번호 두 칸이 서로 다릅니다.".into());
                }
                json!({ "current": cur, "new": new })
            }
            Op::OtpBegin => {
                let cur = text(EditId::MOtpPass);
                if cur.is_empty() {
                    return Err("비밀번호를 입력하세요.".into());
                }
                json!({ "op": "begin", "current": cur })
            }
            Op::OtpConfirm => {
                let code: String = text(EditId::MOtpCode).chars().filter(|c| !c.is_whitespace()).collect();
                if code.len() != 6 || !code.chars().all(|c| c.is_ascii_digit()) {
                    return Err("인증 앱에 나온 6자리 코드를 입력하세요.".into());
                }
                json!({ "op": "confirm", "code": code })
            }
            Op::SignerApprove { fp, .. } => json!({ "action": "approve", "fingerprint": fp }),
            Op::SignerReject { fp, .. } => json!({ "action": "reject", "fingerprint": fp }),
            Op::SignerRemove { fp, name } => json!({ "name": name, "fingerprint": fp }),
            Op::Account { op: "add", .. } => {
                let name = text(EditId::MAddName).trim().to_string();
                let pw = text(EditId::MAddPass);
                let Some(role) = self.manage.add_role else { return Err("역할을 고르세요.".into()) };
                if name.is_empty() {
                    return Err("계정 이름을 입력하세요.".into());
                }
                if pw.chars().count() < pwhash::MIN_CHARS {
                    return Err("비밀번호는 10자 이상이어야 합니다.".into());
                }
                // 비밀번호는 보내지 않는다. `pw`(scrypt 기록)는 manage_start 가 계산해 넣는다.
                json!({ "op": "add", "name": name, "role": role })
            }
            Op::Account { op: "passwd", name, .. } => {
                let pw = text(EditId::MAcctPass);
                if pw.chars().count() < pwhash::MIN_CHARS {
                    return Err("새 비밀번호는 10자 이상이어야 합니다.".into());
                }
                json!({ "op": "passwd", "name": name })
            }
            Op::Account { op: "role", name, role } => json!({ "op": "role", "name": name, "role": role }),
            Op::Account { op: "repos", name, .. } => {
                let repos = self.manage.acct_repos.clone();
                if repos.as_ref().is_some_and(|r| r.is_empty()) {
                    return Err("저장소를 하나 이상 고르거나 '전부'를 고르세요.".into());
                }
                json!({ "op": "repos", "name": name, "repos": repos })
            }
            Op::Account { op, name, .. } => json!({ "op": op, "name": name }),
            Op::GhToken => {
                let token = text(EditId::MGhToken).trim().to_string();
                if token.is_empty() {
                    return Err("토큰을 붙여 넣으세요.".into());
                }
                json!({ "op": "token", "token": token })
            }
            Op::OwnerAdd(o) => json!({ "op": "owner_add", "owner": o }),
            Op::OwnerRemove(o) => json!({ "op": "owner_remove", "owner": o }),
            Op::Setting { key, value } => json!({ "key": key, "value": value }),
        })
    }

    /// 요청을 시작한다. 서명한 승인이 필요하면 서명 창을 먼저 띄운다.
    fn manage_start(&mut self, op: Op) {
        if !self.manage.logged_in() || self.manage.busy() {
            return;
        }
        // 서명을 기다리는 요청이 있으면 그것부터 끝낸다. 서명이 끝나 보낼 때 이 요청의 결과를 덮어쓴다.
        let signing = self.prompt.as_ref().and_then(|p| p.approve.as_ref()).filter(|j| matches!(j.purpose, ApproveFor::Manage { .. })).map(|j| j.label());
        if let Some(label) = signing {
            return self.mg_notice(NoticeKind::Info, format!("{label}의 서명 창이 떠 있습니다. 그 창에서 서명하거나 취소한 뒤 다시 하세요."));
        }
        // 소유자 추가는 입력 칸에서 이름을 읽는다.
        let op = match op {
            Op::OwnerAdd(o) if o.is_empty() => Op::OwnerAdd(self.edit_text(WinKind::Main, EditId::MOwner).trim().to_string()),
            Op::Account { op: "add", .. } => {
                Op::Account { op: "add", name: self.edit_text(WinKind::Main, EditId::MAddName).trim().to_string(), role: self.manage.add_role.map(String::from) }
            }
            other => other,
        };
        if matches!(&op, Op::OwnerAdd(o) if o.is_empty()) {
            return self.mg_notice(NoticeKind::Error, "추가할 소유자(GitHub 사용자나 조직 이름)를 입력하세요.");
        }
        let body = match self.manage_body(&op) {
            Ok(b) => b,
            Err(e) => return self.mg_notice(NoticeKind::Error, e),
        };
        self.manage.notice = None;
        let protected = self.reset_protected(&op);
        // 승인이 필요한 일인데 낼 수 없으면 비밀번호를 계산하기 전에 알린다.
        if op.approval(protected, None).is_some() {
            if let Err(why) = self.approve_blocker() {
                return self.mg_notice(NoticeKind::Error, why);
            }
        }
        if op.hashes_password() {
            // scrypt 는 32MB 를 쓰고 잠시 걸린다. 다른 스레드에서 계산하고 ManageHashed 로 이어 간다.
            let id = if matches!(op, Op::Account { op: "add", .. }) { EditId::MAddPass } else { EditId::MAcctPass };
            let password = Secret::new(self.edit_text(WinKind::Main, id));
            self.manage.sending = Some(op.clone());
            self.invalidate(WinKind::Main);
            let login = self.manage.login;
            std::thread::spawn(move || {
                let result = pwhash::hash_password(password.expose());
                drop(password);
                crate::app::post(crate::app::Msg::ManageHashed { login, op, body, result });
            });
            return;
        }
        self.manage_continue(op, body, protected, None);
    }

    /// 비밀번호의 scrypt 기록을 다 계산했다. 본문에 넣고 승인으로 이어 간다.
    pub fn on_manage_hashed(&mut self, login: u64, op: Op, mut body: Value, result: Result<PwRecord, String>) {
        if login != self.manage.login || self.manage.sending.as_ref() != Some(&op) {
            if self.manage.take_left(login, &op).is_some() {
                self.mg_late(NoticeKind::Error, format!("{}: 준비하는 사이에 로그인이 끝나 보내지 않았습니다. 다시 로그인해서 하세요.", op.label()));
            }
            return;
        }
        self.manage.sending = None;
        let rec = match result {
            Ok(r) => r,
            Err(e) => return self.mg_notice(NoticeKind::Error, format!("{}: {e}", op.label())),
        };
        let prefix = rec.hash_prefix().to_string();
        body["pw"] = json!(rec);
        let protected = self.reset_protected(&op);
        self.manage_continue(op, body, protected, Some(prefix));
    }

    /// 승인이 필요하면 서명 창을 띄우고, 아니면 바로 보낸다.
    fn manage_continue(&mut self, op: Op, body: Value, protected: bool, pw: Option<String>) {
        let Some((action, target)) = op.approval(protected, pw.as_deref()) else {
            return self.manage_send(self.manage.login, op, body);
        };
        if let Err(why) = self.approve_blocker() {
            return self.mg_notice(NoticeKind::Error, why);
        }
        // 이름과 지문은 서버가 준 값이다. 형식이 틀리면 화면의 글자로 사람을 속이려는 것일 수 있으니 서명하지 않는다.
        if let Op::SignerApprove { fp, name, .. } = &op {
            if !crate::dialogs::valid_fp(fp) || !signet::settings::valid_device_name(name) {
                return self.mg_notice(NoticeKind::Error, "서버가 준 키의 이름이나 지문이 올바르지 않아 승인하지 않았습니다");
            }
        }
        let server_id = self.manage.me.as_ref().and_then(|m| m.server_id.clone()).unwrap_or_default();
        let issued = now_unix();
        let payload = api::approval_payload(&server_id, action, &target, &random_hex(16), &iso_utc(issued + APPROVE_TTL_SECS));
        let (what, shown) = match &op {
            Op::SignerApprove { name, .. } => ("서명 키 승인".to_string(), name.clone()),
            Op::OwnerAdd(o) => ("저장소 소유자 추가".into(), o.clone()),
            Op::Setting { key, .. } => ("보안 설정 끄기".into(), setting_label(key).to_string()),
            Op::Account { op: "add", name, role } => (format!("계정 만들기 ({})", role_label(role.as_deref().unwrap_or(""))), name.clone()),
            Op::Account { op: "role", name, .. } => ("관리자로 올리기".into(), name.clone()),
            Op::Account { op: "passwd", name, .. } => ("비밀번호 재설정".into(), name.clone()),
            Op::Account { op: "clear_otp", name, .. } => ("OTP 해제".into(), name.clone()),
            _ => ("승인".into(), target.clone()),
        };
        let server = self.server_label();
        let fp = matches!(op, Op::SignerApprove { .. }).then(|| target.clone());
        self.open_approve(ApproveJob { purpose: ApproveFor::Manage { login: self.manage.login, op, body }, payload, issued, what, target: shown, fp, server });
    }

    /// 서명 창에 적는 서버 이름.
    pub fn server_label(&self) -> String {
        self.status
            .as_ref()
            .and_then(|s| s.server_name.clone())
            .unwrap_or_else(|| self.settings.server_url.trim_start_matches("https://").trim_start_matches("http://").split('/').next().unwrap_or("").to_string())
    }

    /// 그 계정의 비밀번호·OTP 를 바꾸려면 승인이 필요한가: admin 이거나 어느 스택의 승인자 (HANDOVER 4절).
    /// 모르면 필요하다고 본다(서버는 필요 없는 승인을 보지 않는다).
    fn reset_protected(&self, op: &Op) -> bool {
        match op {
            Op::Account { op: "passwd" | "clear_otp", name, .. } => self.account_protected(name),
            _ => false,
        }
    }

    /// 그 계정이 admin 이거나 어느 스택의 배포 승인자인가. 계정 목록이나 상태를 아직 모르면 그렇다고 본다.
    pub fn account_protected(&self, name: &str) -> bool {
        let role = self.manage.accounts.as_ref().and_then(|l| l.accounts.iter().find(|a| a.name == name)).and_then(|a| a.role.as_deref());
        let Some(status) = &self.status else { return true };
        role.is_none_or(|r| r == "admin")
            || status.stacks.iter().any(|st| st.approval.as_ref().and_then(|a| a.approvers.as_ref()).is_some_and(|v| v.iter().any(|x| x == name)))
    }

    /// 서명한 승인을 낼 수 없는 이유. 이 PC 의 키가 서버에서 허용돼 있어야 한다.
    pub fn approve_blocker(&self) -> Result<(), String> {
        let id = self.manage.me.as_ref().and_then(|m| m.server_id.as_deref()).unwrap_or("");
        self.approve_key_blocker(id)
    }

    /// `approve_blocker` 에서 서버 식별자를 따로 받는 것. 스택 요청 창은 `/status` 의 값을 쓴다.
    pub fn approve_key_blocker(&self, server_id: &str) -> Result<(), String> {
        if self.settings.key_path.is_empty() || self.key.is_none() {
            return Err("이 PC에 서명 키가 없습니다.".into());
        }
        if self.key_registered() != Some(true) {
            return Err("이 PC의 키가 승인된 뒤에 할 수 있습니다.".into());
        }
        if server_id.len() == 32 && server_id.bytes().all(|b| b.is_ascii_hexdigit()) {
            Ok(())
        } else {
            Err("서버 식별자를 받지 못했습니다. 새로 고친 뒤 다시 시도하세요.".into())
        }
    }

    /// 승인 서명이 끝났다. 서명을 붙여 보낸다.
    pub fn approve_signed(&mut self, job: ApproveJob, signature: String) {
        if job.too_late(now_unix()) {
            let why = format!("{}: 서명 창을 오래 띄워 두어 승인의 기한(5분)이 지났습니다. 보내지 않았으니 다시 하세요.", job.label());
            return self.approve_failed(job, why);
        }
        let ApproveJob { purpose, payload, issued, .. } = job;
        let approval = json!({ "payload": payload, "signature": signature });
        match purpose {
            ApproveFor::Manage { login, op, mut body } => {
                body["approval"] = approval;
                self.manage_send(login, op, body);
            }
            ApproveFor::Renew => self.ob_renew_signed(approval, issued),
            ApproveFor::Stack { name, target, .. } => self.stack_signed(&name, &target, approval),
        }
    }

    pub fn approve_failed(&mut self, job: ApproveJob, why: String) {
        match job.purpose {
            ApproveFor::Manage { .. } => self.mg_notice(NoticeKind::Error, why),
            ApproveFor::Renew => self.ob_renew_failed(why),
            ApproveFor::Stack { name, target, .. } => self.stack_sign_failed(&name, &target, why),
        }
    }

    fn manage_send(&mut self, login: u64, op: Op, body: Value) {
        let session = self.manage.session.as_ref().filter(|_| login == self.manage.login).map(Secret::duplicate);
        let Some(s) = session else {
            // 서명 창을 띄워 둔 사이에 로그인이 끝났다. 다른 화면에 있어도 보이게 알린다.
            self.toast("로그인이 끝나 요청을 보내지 않았습니다");
            return self.mg_notice(NoticeKind::Error, format!("{}: 서명하는 사이에 로그인이 끝나 보내지 않았습니다. 다시 로그인해서 하세요.", op.label()));
        };
        let bytes = match serde_json::to_vec(&body) {
            Ok(b) => b,
            Err(e) => return self.mg_notice(NoticeKind::Error, e.to_string()),
        };
        drop(body);
        // 보낸 비밀번호·OTP 코드·토큰은 결과를 기다리지 않고 칸에서 지운다. 거절되면 다시 입력한다.
        self.manage_clear_inputs(&op, true);
        self.manage.sending = Some(op.clone());
        net::manage_post(self.net.clone(), s, login, op.path(), bytes, op);
        self.invalidate(WinKind::Main);
    }

    pub fn on_manage_posted(&mut self, login: u64, op: Op, result: ManagePost) {
        let m = WinKind::Main;
        if login != self.manage.login || self.manage.sending.as_ref() != Some(&op) {
            return self.on_late_posted(login, op, result);
        }
        self.manage.sending = None;
        match result {
            ManagePost::Accepted(body) => {
                self.manage_clear_inputs(&op, false);
                match (&op, op.done_kind()) {
                    (Op::OtpBegin, _) => {
                        let setup = body.and_then(|v| serde_json::from_value::<OtpBegin>(v).ok()).filter(|o| !o.qr.is_empty() || o.secret.is_some());
                        match setup {
                            Some(s) => {
                                self.manage.otp_setup = Some(s);
                                self.focus_edit(m, EditId::MOtpCode);
                            }
                            None => self.mg_notice(NoticeKind::Error, "서버가 OTP 설정 정보를 주지 않았습니다."),
                        }
                    }
                    (Op::OtpConfirm, _) => {
                        // 켠 뒤에는 세션을 버리고 OTP 로 다시 로그인한다 (명세 6.1).
                        self.manage.notice = Some((NoticeKind::Ok, "OTP를 켰습니다. 이제 OTP 코드로 다시 로그인하세요.".into()));
                        self.manage_logout(None);
                        self.manage.need_otp = true;
                    }
                    (Op::Password, _) => self.mg_notice(NoticeKind::Ok, "비밀번호를 바꿨습니다. 다음 로그인부터 새 비밀번호를 쓰세요."),
                    (_, Some(_)) => {
                        self.manage.waiting = Some((op.clone(), now_unix()));
                        self.mg_notice(NoticeKind::Info, format!("{} 요청을 보냈습니다. 서버가 반영하기를 기다립니다…", op.label()));
                    }
                    (_, None) => self.mg_notice(NoticeKind::Ok, format!("{} 요청을 보냈습니다.", op.label())),
                }
            }
            ManagePost::Rejected(code) if code == "session_required" => {
                self.manage_logout(Some(net::stack_error_text("session_required")));
            }
            ManagePost::Rejected(code) if op == Op::OtpConfirm && code == "bad_request" => {
                // 서버에 시작한 설정이 없다(10분이 지났거나 그사이 비밀번호가 바뀌었다). 보이는 QR 은 쓸 수 없다.
                self.manage.otp_setup = None;
                self.mg_notice(NoticeKind::Error, "OTP를 켜지 못했습니다. 시간이 지났거나 비밀번호가 바뀌었습니다. 비밀번호부터 다시 입력하세요.");
            }
            ManagePost::Rejected(code) => {
                self.mg_notice(NoticeKind::Error, format!("{}: {}", op.label(), net::manage_error_text(&code)));
            }
            ManagePost::Failed(e) => self.mg_notice(NoticeKind::Error, format!("{}: 보내지 못했습니다. {e}", op.label())),
        }
        self.invalidate(m);
    }

    /// 로그인을 끝낸 뒤에 온 답. 받아들인 요청은 결과 이벤트를 이어 기다리고, 나머지는 바로 알린다.
    fn on_late_posted(&mut self, login: u64, op: Op, result: ManagePost) {
        let Some(left) = self.manage.take_left(login, &op) else { return };
        let label = op.label();
        match result {
            ManagePost::Accepted(_) if op.done_kind().is_some() => {
                self.manage.left.push(Left { at: now_unix(), ..left });
                self.mg_late(NoticeKind::Info, format!("{label} 요청을 보냈습니다. 서버가 반영하기를 기다립니다…"));
            }
            // 첫 단계의 QR 은 로그인한 화면에서만 쓴다. 아직 켜진 것이 아니므로 알릴 것이 없다.
            ManagePost::Accepted(_) if op == Op::OtpBegin => {}
            ManagePost::Accepted(_) if op == Op::OtpConfirm => self.mg_late(NoticeKind::Ok, "OTP를 켰습니다. 이제 OTP 코드로 로그인하세요.".into()),
            ManagePost::Accepted(_) => self.mg_late(NoticeKind::Ok, if op == Op::Password { "비밀번호를 바꿨습니다. 다음 로그인부터 새 비밀번호를 쓰세요.".into() } else { format!("{label} 요청을 보냈습니다.") }),
            ManagePost::Rejected(code) if code == "session_required" => {
                self.mg_late(NoticeKind::Error, format!("{label}: 로그인이 먼저 끝나 서버가 받지 않았습니다. 다시 로그인해서 하세요."));
            }
            ManagePost::Rejected(code) => self.mg_late(NoticeKind::Error, format!("{label}: {}", net::manage_error_text(&code))),
            ManagePost::Failed(e) => self.mg_late(NoticeKind::Error, format!("{label}: 보내지 못했습니다. {e}")),
        }
    }

    /// 보낸 요청의 입력 칸을 지운다. `secrets_only` 면 비밀번호·OTP 코드·토큰 칸만 지우고 이름 칸은 남긴다.
    fn manage_clear_inputs(&mut self, op: &Op, secrets_only: bool) {
        let m = WinKind::Main;
        let ids: &[EditId] = match op {
            Op::Password => &[EditId::MCurPass, EditId::MNewPass, EditId::MNewPass2],
            Op::OtpBegin => &[EditId::MOtpPass],
            Op::OtpConfirm => &[EditId::MOtpCode],
            Op::Account { op: "add", .. } => &[EditId::MAddName, EditId::MAddPass],
            Op::Account { op: "passwd", .. } => &[EditId::MAcctPass],
            Op::GhToken => &[EditId::MGhToken],
            Op::OwnerAdd(_) => &[EditId::MOwner],
            _ => &[],
        };
        for id in ids.iter().filter(|id| !secrets_only || MANAGE_SECRETS.contains(*id)) {
            self.set_edit(m, *id, "");
        }
        if !secrets_only && matches!(op, Op::Account { op: "add", .. }) {
            self.manage.add_role = None;
        }
    }

    /// 이벤트가 왔다. 기다리던 요청의 결과를 가려내고, 관리 데이터가 바뀌었으면 새로 읽는다.
    pub fn manage_on_events(&mut self, events: &[Event]) {
        // 앞 로그인의 요청이 먼저다. 이벤트 하나는 요청 하나의 결과로만 센다.
        let mut rest = Vec::new();
        for e in events {
            match self.manage.left_outcome(e) {
                Some((op, true)) => self.mg_late(NoticeKind::Ok, format!("{}: 반영됐습니다.", op.label())),
                Some((op, false)) => self.mg_late(NoticeKind::Error, format!("{}: 서버가 거부했습니다. {}", op.label(), e.detail)),
                None => rest.push(e),
            }
        }
        if let Some((op, _)) = self.manage.waiting.clone() {
            let me = self.manage.me.as_ref().and_then(|m| m.account.clone());
            for e in rest {
                let outcome = op.outcome(e, me.as_deref());
                if outcome == Some(false) {
                    self.manage.waiting = None;
                    self.mg_notice(NoticeKind::Error, format!("{}: 서버가 거부했습니다. {}", op.label(), e.detail));
                    break;
                }
                if outcome == Some(true) {
                    self.manage.waiting = None;
                    if let Op::Account { name, .. } = &op {
                        if self.manage.acct.as_deref() == Some(name.as_str()) && matches!(op, Op::Account { op: "remove", .. }) {
                            self.manage.acct = None;
                        }
                    }
                    self.mg_notice(NoticeKind::Ok, format!("{}: 반영됐습니다.", op.label()));
                    break;
                }
            }
        }
        const CHANGES: [&str; 9] = [
            "account_added",
            "account_changed",
            "account_removed",
            "settings_changed",
            "signer_added",
            "signer_removed",
            "signer_declined",
            "gh_token_changed",
            "owners_changed",
        ];
        if self.manage.logged_in() && events.iter().any(|e| CHANGES.contains(&e.kind.as_str())) {
            self.manage_reload();
        }
    }

    /// 주기적으로: 세션 만료와 결과를 기다리는 시간.
    pub fn manage_tick(&mut self) {
        if self.manage.logged_in() && now_unix() >= self.manage.session_until {
            self.manage_logout(Some(net::stack_error_text("session_required")));
        }
        let now = now_unix();
        while let Some(i) = self.manage.left.iter().position(|l| now - l.at >= RESULT_WAIT_SECS) {
            let label = self.manage.left.remove(i).op.label();
            self.mg_late(NoticeKind::Info, format!("{label}: 결과를 아직 받지 못했습니다. 로그인해서 확인하세요."));
        }
        if let Some((op, at)) = &self.manage.waiting {
            if now_unix() - at >= RESULT_WAIT_SECS {
                let text = format!("{}: 결과를 아직 받지 못했습니다. 잠시 후 새로 고쳐 확인하세요.", op.label());
                self.manage.waiting = None;
                self.mg_notice(NoticeKind::Info, text);
            }
        }
    }

    /// 다른 PC 의 키가 승인을 기다린다는 알림. 누르면 관리 화면의 서명 키로 간다.
    pub fn pending_alert(e: &Event) -> Alert {
        Alert { title: e.title.clone(), detail: e.detail.clone(), nav: Some(View::Manage), tab: Some(Tab::Signers) }
    }

    /// GitHub 토큰의 소유자가 바뀌었다는 알림 (`gh_token_owner_changed`). 새 소유자는 서명해 소유자로 더해야 믿는다.
    /// 누르면 관리 화면의 GitHub(저장소 소유자)로 간다.
    pub fn owner_changed_alert(e: &Event) -> Alert {
        let owner = e.extra_str("owner").unwrap_or("새 소유자");
        let detail = format!("{} {owner}의 저장소를 쓰려면 관리 화면의 GitHub에서 서명해 소유자로 더하세요.", e.detail);
        Alert { title: e.title.clone(), detail: detail.trim().to_string(), nav: Some(View::Manage), tab: Some(Tab::Github) }
    }

}

/// 관리 화면에서 Enter: 입력하던 칸이 속한 일을 보낸다.
pub fn enter_action(m: &Manage, focused: Option<EditId>) -> Option<MAct> {
    match m.phase {
        Phase::Login => return Some(MAct::Login),
        Phase::LoggingIn => return None,
        Phase::Ready => {}
    }
    let op = match focused? {
        EditId::MCurPass | EditId::MNewPass | EditId::MNewPass2 => Op::Password,
        EditId::MOtpPass => Op::OtpBegin,
        EditId::MOtpCode => Op::OtpConfirm,
        EditId::MAddName | EditId::MAddPass => Op::Account { op: "add", name: String::new(), role: None },
        EditId::MAcctPass => Op::Account { op: "passwd", name: m.acct.clone()?, role: None },
        EditId::MGhToken => Op::GhToken,
        EditId::MOwner => Op::OwnerAdd(String::new()),
        _ => return None,
    };
    Some(MAct::Go(op))
}

/// 비밀번호·OTP 코드·토큰이 들어가는 관리 화면의 칸. 요청을 보낼 때와 세션을 끝낼 때 비운다.
const MANAGE_SECRETS: &[EditId] = &[
    EditId::MCurPass,
    EditId::MNewPass,
    EditId::MNewPass2,
    EditId::MOtpPass,
    EditId::MOtpCode,
    EditId::MAcctPass,
    EditId::MAddPass,
    EditId::MGhToken,
];

#[cfg(test)]
mod tests {
    use super::*;

    fn acct(op: &'static str, name: &str, role: Option<&str>) -> Op {
        Op::Account { op, name: name.into(), role: role.map(String::from) }
    }

    /// 기다리는 동안 온 다른 관리자의 이벤트를 내 요청의 결과로 보지 않는다.
    #[test]
    fn outcome_is_for_this_request() {
        let ev = |kind: &str, extra: Value| -> Event {
            let mut v = json!({ "id": "000001", "type": kind });
            v.as_object_mut().unwrap().extend(extra.as_object().unwrap().clone());
            serde_json::from_value(v).unwrap()
        };
        let me = Some("boss");
        let passwd = acct("passwd", "bob", None);
        assert_eq!(passwd.outcome(&ev("account_changed", json!({ "account": "bob" })), me), Some(true));
        assert_eq!(passwd.outcome(&ev("account_changed", json!({ "account": "amy" })), me), None);
        assert_eq!(passwd.outcome(&ev("account_removed", json!({ "account": "bob" })), me), None);
        assert_eq!(passwd.outcome(&ev("admin_rejected", json!({ "account": "boss" })), me), Some(false));
        assert_eq!(passwd.outcome(&ev("admin_rejected", json!({ "account": "root1" })), me), None);
        assert_eq!(passwd.outcome(&ev("admin_rejected", json!({})), me), Some(false), "옛 서버는 누구의 것인지 주지 않는다");
        let approve = Op::SignerApprove { fp: "SHA256:a".into(), name: "pc1".into(), replaces: false };
        assert_eq!(approve.outcome(&ev("signer_added", json!({ "fingerprint": "SHA256:a" })), me), Some(true));
        assert_eq!(approve.outcome(&ev("signer_added", json!({ "fingerprint": "SHA256:b" })), me), None);
        let remove = Op::SignerRemove { fp: "SHA256:a".into(), name: "pc1".into() };
        assert_eq!(remove.outcome(&ev("signer_removed", json!({ "principal": "pc2" })), me), None);
        assert_eq!(remove.outcome(&ev("signer_removed", json!({ "principal": "pc1", "fingerprint": "SHA256:b" })), me), None, "이름이 같은 다른 키");
        assert_eq!(remove.outcome(&ev("signer_removed", json!({ "principal": "pc1", "fingerprint": "SHA256:a" })), me), Some(true));
        assert_eq!(Op::GhToken.outcome(&ev("gh_token_changed", json!({ "account": "root1" })), me), None);
        assert_eq!(Op::GhToken.outcome(&ev("gh_token_changed", json!({ "account": "boss" })), me), Some(true));
    }

    /// 화면을 떠난 뒤에 온 답과 결과도 그 요청의 것으로 가려낸다.
    #[test]
    fn results_after_leaving() {
        let ev = |kind: &str, extra: Value| -> Event {
            let mut v = json!({ "id": "000001", "type": kind });
            v.as_object_mut().unwrap().extend(extra.as_object().unwrap().clone());
            serde_json::from_value(v).unwrap()
        };
        let me = || serde_json::from_value::<ManageMe>(json!({ "account": "boss" })).unwrap();
        let mut m = Manage { login: 3, me: Some(me()), sending: Some(Op::GhToken), notice: Some((NoticeKind::Info, "x".into())), ..Manage::default() };
        m = m.ended(None, 100);
        assert!((m.login, m.busy(), m.left.len()) == (4, false, 1) && m.notice.is_some() && m.me.is_none());
        // 같은 일을 새 로그인에서 또 보냈어도 섞이지 않는다
        assert!(m.take_left(4, &Op::GhToken).is_none());
        let l = m.take_left(3, &Op::GhToken).unwrap();
        m.left.push(l);
        m.waiting = Some((Op::OwnerAdd("acme".into()), 100));
        m.me = Some(me());
        m = m.ended(Some("만료".into()), 200);
        assert_eq!((m.left.len(), m.login), (2, 5));
        assert!(m.left_outcome(&ev("gh_token_changed", json!({ "account": "amy" }))).is_none(), "다른 관리자의 일");
        assert_eq!(m.left_outcome(&ev("gh_token_changed", json!({ "account": "boss" }))), Some((Op::GhToken, true)));
        assert_eq!(m.left_outcome(&ev("admin_rejected", json!({ "account": "boss" }))), Some((Op::OwnerAdd("acme".into()), false)));
        assert!(m.left.is_empty() && m.ended(None, 0).left.is_empty());
    }

    /// 서명 창을 오래 띄워 두면 기한이 지난 승인을 보내지 않는다. 기한은 승인을 만든 때부터 센다.
    #[test]
    fn late_approvals_are_not_sent() {
        let job = ApproveJob { purpose: ApproveFor::Renew, payload: String::new(), issued: 1000, what: String::new(), target: String::new(), fp: None, server: String::new() };
        assert!(!job.too_late(1000) && !job.too_late(1269));
        assert!(job.too_late(1270) && job.too_late(1300));
    }

    /// 데이터 하나를 읽었다고 다른 데이터의 오류까지 지우지 않고, 읽힌 데이터의 오류는 남기지 않는다.
    #[test]
    fn load_errors_are_kept_per_item() {
        let mut m = Manage::default();
        m.set_load(ManageGet::Me, Some("끊김".into()));
        m.set_load(ManageGet::Accounts, Some("끊김".into()));
        m.set_load(ManageGet::Settings, Some("거부".into()));
        assert_eq!(m.load_error_texts(), ["끊김", "거부"]);
        m.set_load(ManageGet::Settings, None);
        assert_eq!(m.load_error_texts(), ["끊김"]);
        m.set_load(ManageGet::Accounts, None);
        m.set_load(ManageGet::Me, None);
        assert!(m.load_error_texts().is_empty());
    }

    /// 서버는 저장소 이름을 소문자로 저장한다. GitHub 의 표기와 달라도 켜져 보이고, 끄면 빠진다.
    #[test]
    fn repo_names_ignore_case() {
        let mut list = vec!["octocat/shop".to_string(), "octocat/blog".to_string()];
        assert!(has_repo(&list, "octocat/Shop"));
        toggle_repo(&mut list, "octocat/Shop".into());
        assert_eq!(list, ["octocat/blog"]);
        toggle_repo(&mut list, "octocat/Shop".into());
        toggle_repo(&mut list, "octocat/SHOP".into());
        assert_eq!(list, ["octocat/blog"]);
    }

    /// 목록에 없는 저장소도 이미 허용돼 있으면 보인다. 목록을 받지 못했어도 그렇다.
    #[test]
    fn allowed_repos_are_always_listed() {
        let a = AccountInfo { repos: Some(vec!["octocat/gone".into(), "octocat/shop".into()]), ..Default::default() };
        let mut m = Manage { repo_names: Some(Ok(vec!["octocat/Shop".into(), "octocat/web".into()])), ..Default::default() };
        assert_eq!(m.repo_choices(&a), ["octocat/Shop", "octocat/web", "octocat/gone"]);
        m.repo_names = Some(Err("offline".into()));
        assert_eq!(m.repo_choices(&a), ["octocat/gone", "octocat/shop"]);
    }

    #[test]
    fn same_role_is_not_a_change() {
        let accounts = vec![AccountInfo { name: "bob".into(), role: Some("deployer".into()), ..Default::default() }];
        let m = Manage { accounts: Some(AccountList { accounts, max: None }), ..Default::default() };
        assert!(m.is_current_role(&acct("role", "bob", Some("deployer"))));
        assert!(!m.is_current_role(&acct("role", "bob", Some("admin"))));
        assert!(!m.is_current_role(&acct("remove", "bob", None)));
    }

    /// 서버 0.13 의 승인 표 (명세 6.14).
    #[test]
    fn approval_targets() {
        let pw = Some("0123456789abcdef");
        assert_eq!(acct("add", "bob", Some("deployer")).approval(false, pw), Some(("account_add", "bob:deployer:0123456789abcdef".into())));
        assert_eq!(acct("role", "bob", Some("admin")).approval(false, None), Some(("account_admin", "bob".into())));
        assert_eq!(acct("role", "bob", Some("deployer")).approval(false, None), None, "admin 이 아닌 역할로 바꾸는 것은 서명 없이");
        assert_eq!(acct("passwd", "bob", None).approval(true, pw), Some(("account_reset", "passwd:bob:0123456789abcdef".into())));
        assert_eq!(acct("passwd", "bob", None).approval(false, pw), None);
        assert_eq!(acct("clear_otp", "bob", None).approval(true, None), Some(("account_reset", "clear_otp:bob".into())));
        assert_eq!(acct("clear_otp", "bob", None).approval(false, None), None);
        assert_eq!(acct("remove", "bob", None).approval(true, None), None);
        assert_eq!(Op::Setting { key: "require_otp", value: false }.approval(false, None), Some(("setting_off", "require_otp".into())));
        assert_eq!(Op::Setting { key: "require_otp", value: true }.approval(false, None), None);
        assert!(acct("add", "bob", None).hashes_password() && acct("passwd", "bob", None).hashes_password());
        assert!(!acct("clear_otp", "bob", None).hashes_password());
    }
}
