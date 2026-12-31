//! 앱의 상태와 동작: 잠금, 서명 요청 처리, 서버에서 받은 정보, 설정.

mod action;
mod gitcfg;
mod input;
mod issues;
mod onboard;
mod server;
mod sign;
mod stack;
mod window;

use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::{Arc, Mutex};

use signet::api::{Deploy, Event, PendingSigner, Repo, RepoList, RollbackTarget, Signer, Status};
use signet::deps;
use signet::http::ApiError;
use signet::settings::{Settings, State, ThemeMode};
use signet::signlog::{self, SignRecord};
use signet::sshkey::KeyInfo;
use signet::util::{now_unix, Secret};

pub use issues::cert_left;

use crate::gfx::{Theme, Tone};
use crate::manage::{ApproveJob, Manage};
use crate::net::{self, EnrollResult};
use crate::signing::{self, SignJob, SignResult, Vault};
use crate::tray::Tray;
use crate::win::{self, Win};

// ───────────────────────── 화면에서 쓰는 이름들 ─────────────────────────

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum View {
    Overview,
    Stacks,
    Events,
    SignLog,
    Keys,
    /// 관리 (서버 0.12): 내 계정, 서명 키 승인, 계정, GitHub, 서버 설정.
    Manage,
    Settings,
}

/// 트레이(macOS 는 메뉴 막대) 아이콘이 알리는 상태.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum TrayState {
    Locked,
    Unlocked,
    /// 확인하지 않은 경보가 있다.
    Alert,
}

/// 운영체제 알림의 무게.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Level {
    Info,
    Warning,
    Critical,
}

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum WinKind {
    Main = 0,
    Prompt = 1,
    Alert = 2,
}

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum EditId {
    PromptPass,
    NewPass,
    NewPass2,
    Device,
    User,
    Password,
    Otp,
    StackName,
    StackBranch,
    /// 일시정지 사유 (선택).
    StackReason,
    /// 첫 실행 안내에서 묻는 서버 주소 (빌드에 기본 주소가 없을 때만).
    ServerUrl,
    // 관리 화면. 비밀번호·토큰 칸은 가려서 보이고, 보낸 뒤와 로그아웃할 때 비운다.
    MCurPass,
    MNewPass,
    MNewPass2,
    MOtpPass,
    MOtpCode,
    MAcctPass,
    MAddName,
    MAddPass,
    MGhToken,
    MOwner,
}

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum ScrollId {
    List,
    Detail,
    Page,
    /// 스택 등록 창의 저장소 목록.
    Repos,
    /// 되돌리기 창의 배포본 목록.
    Targets,
}

#[derive(Clone, PartialEq, Debug)]
pub enum Action {
    Nav(View),
    /// 배포 화면에서 그 스택을 연다 (스택 이름).
    OpenStack(String),
    /// 관리 화면의 동작.
    Manage(crate::manage::MAct),
    Select(usize),
    ToggleLock,
    Refresh,
    Copy(String),
    /// 스택 등록 창을 연다.
    StackAddOpen,
    /// 스택 제외 창을 연다 (스택 이름).
    StackRemoveOpen(String),
    /// 재배포 요청 창을 연다 (스택 이름).
    StackRedeployOpen(String),
    /// 일시정지·재개·승인·거부·되돌리기 창을 연다 (스택 이름).
    StackOpOpen(net::StackOp, String),
    /// 되돌리기 창에서 배포본을 고른다 (목록의 순서).
    StackPickTarget(usize),
    /// 제외 창: 컨테이너도 내릴지, 배포 폴더도 지울지.
    StackToggleDown,
    StackToggleWipe,
    StackSubmit,
    StackClose,
    /// 등록 창에서 저장소를 고른다 (목록의 순서).
    StackPickRepo(usize),
    StackPickBranch(String),
    /// 서버가 알려 준 스택 주소를 브라우저로 연다.
    OpenUrl(String),
    /// GitHub 의 배포 키 등록 화면을 연다 (`소유자/저장소`).
    OpenDeployKeys(String),
    // 창 버튼
    WinMinimize,
    WinMaximize,
    WinClose,
    /// 배포 기록 하나의 로그를 서버에서 받아 연다.
    OpenDeployLog(String),
    CloseDeployLog,
    CopyDeployLog,
    ExportDeployLog,
    OpenDataDir,
    // 설정
    AutoLock(u32),
    ToggleSessionLock,
    ToggleSleepLock,
    ToggleSilentSignNotify,
    ToggleNotifyInfo,
    ToggleAutostart,
    ToggleCloseToTray,
    Theme(ThemeMode),
    /// 왼쪽 메뉴의 경계. 누르는 것이 아니라 끈다 (win.rs 가 따로 다룬다).
    SidebarDrag,
    /// 스크롤 막대. 누르거나 끄는 것은 창이 바로 처리한다.
    ScrollBar(ScrollId),
    GitGlobal(bool),
    /// 빠진 프로그램을 설치한다 (git: winget 이나 Xcode 명령줄 도구, OpenSSH: Windows 기능 또는 내려받기 쪽).
    InstallDep(deps::Dep),
    /// 필요한 프로그램을 다시 확인한다.
    DepsRecheck,
    /// 시스템 설정의 알림 화면을 연다.
    NotifySettings,
    GitApplySigning,
    /// 자동 서명만 끈다 (commit·tag.gpgsign). 키 설정은 남겨 `git commit -S` 는 된다.
    GitDisableSigning,
    /// 앱이 적용한 서명 설정을 모두 지운다.
    GitRemoveSigning,
    Reenroll,
    ChangeKey,
    // 첫 실행 안내
    ObUseExisting,
    ObUseNew,
    ObBrowseKey,
    ObKeyNext,
    ObEnroll,
    /// 같은 이름의 기기가 있을 때: 이름을 바꿔 (다시) 등록한다.
    ObRename,
    ObSkip,
    ObClose,
    ObGitSigning,
    ObGitRegister,
    // 암호·확인 창
    PromptSubmit,
    PromptCancel,
    // 경보 창
    AlertOpen,
    AlertDismiss,
}

/// 배포 상세에서 연 로그 화면.
pub struct DeployLogView {
    pub id: String,
    pub state: LogState,
}

pub enum LogState {
    Loading,
    Loaded(Box<Deploy>),
    Failed(String),
}

// ───────────────────────── 스레드 → 화면 ─────────────────────────

pub enum Msg {
    Sign(Box<SignJob>),
    SignDone(Box<SignResult>),
    UnlockChecked { result: Result<bool, String>, secret: Secret },
    KeyGenerated(Result<String, String>),
    KeyLoaded { path: String, info: Result<KeyInfo, String>, no_passphrase: bool },
    Status(Result<Box<Status>, ApiError>),
    Signers(Vec<Signer>),
    Deploys(Vec<Deploy>),
    DeployLog { id: String, result: Result<Box<Deploy>, String> },
    Events { events: Vec<Event>, cursor: Option<String>, backlog: bool },
    EventsFailed(ApiError),
    /// 등록 전 기기 이름 확인의 결과 (`name` 은 물어본 이름).
    NameCheck { name: String, result: net::NameCheckResult },
    /// 앱을 켤 때 저장해 둔 토큰을 다 읽었다 (없을 수도 있다).
    TokenLoaded,
    Enroll(EnrollResult),
    EnrollVisible(bool),
    /// 등록 요청은 접수됐지만 서버에서 승인해야 한다.
    EnrollPending,
    Session(net::SessionResult),
    Repos(Result<Box<RepoList>, String>),
    StackRequest(net::StackResult),
    /// 관리 화면의 로그인 결과.
    /// `login` 은 로그인을 시작할 때의 번호. 그사이 화면을 떠났거나 다시 로그인했으면 버린다.
    ManageSession { login: u64, result: net::SessionResult },
    /// `login` 은 보낼 때의 로그인 번호 (`Manage::login`). 지금 것과 다르면 버린다.
    ManageData { login: u64, what: net::ManageGet, result: Result<net::ManageData, String> },
    ManagePosted { login: u64, op: crate::manage::Op, result: net::ManagePost },
    /// 계정 만들기·비밀번호 재설정에 넣을 scrypt 기록을 다 계산했다.
    ManageHashed { login: u64, op: crate::manage::Op, body: serde_json::Value, result: Result<signet::pwhash::PwRecord, String> },
    ManageRepos(Result<Vec<String>, String>),
    /// 승인을 기다리는 다른 PC 의 키 (`GET /signers` 의 `pending[]`).
    PendingSigners(Vec<PendingSigner>),
    /// 승인 서명이 끝났다. 성공하면 `ssh-keygen` 이 만든 서명 전체.
    ApproveSigned { result: Result<String, String>, wrong_pass: bool, secret: Secret },
    Git(GitState),
    Deps(deps::Report),
    ShowMain,
}

static QUEUE: Mutex<VecDeque<Msg>> = Mutex::new(VecDeque::new());

/// 다른 스레드에서 화면 스레드로 소식을 보낸다.
pub fn post(m: Msg) {
    QUEUE.lock().unwrap().push_back(m);
    win::wake();
}

pub fn take_msg() -> Option<Msg> {
    QUEUE.lock().unwrap().pop_front()
}

/// 메시지를 돌리는 동안에는 할 수 없어 뒤로 미루는 일 (대화 상자 등).
pub enum Deferred {
    PickKey,
    Open(String),
    /// 저장할 자리를 물어 텍스트를 쓴다: 제안할 파일 이름, 내용.
    SaveText(String, String),
    /// 관리자 권한으로 실행한다 (UAC 창이 뜬다): 실행 파일, 인자.
    #[cfg(windows)]
    RunAs(String, String),
}

// ───────────────────────── 상태 ─────────────────────────

#[derive(Clone, PartialEq, Debug)]
pub enum Conn {
    NoToken,
    Connecting,
    Online,
    Offline(String),
    Unauthorized,
}

/// git 설정에서 읽은 현재 값.
#[derive(Clone, Default, Debug)]
pub struct GitState {
    pub loaded: bool,
    pub available: bool,
    pub global_program: Option<String>,
    pub format: Option<String>,
    pub signing_key: Option<String>,
    pub commit_sign: Option<String>,
    pub tag_sign: Option<String>,
}

/// `gpg.ssh.program` 등록 상태.
#[derive(Clone, PartialEq, Debug)]
pub enum RegStatus {
    Registered,
    /// 등록했는데 다른 프로그램이 값을 바꿨다.
    Displaced(Option<String>),
    NotRegistered(Option<String>),
}

pub struct Prompt {
    /// 서명 요청 때문에 뜬 것이면 그 요청.
    pub job: Option<Box<SignJob>>,
    /// 관리 요청에 붙일 승인에 서명하려고 뜬 것이면 그 요청. 이때는 잠금이 풀려 있어도 항상 암호를 묻는다.
    pub approve: Option<Box<ApproveJob>>,
    pub error: Option<String>,
    pub busy: bool,
    /// 이 창에서 넣은 암호로 커밋에 서명하는 중이다. 창 없이 하는 서명이 끝난 것과 가려낸다.
    pub signing: bool,
    /// 암호를 보낼 때의 `Vault::locks`. 확인이 끝나기 전에 잠갔으면 풀지 않는다.
    pub locks: u64,
}

/// git 서명 설정 (global).
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum SigningState {
    /// 이 키로 커밋·태그에 자동으로 서명한다.
    On,
    /// 이 키가 설정돼 있지만 자동 서명은 꺼져 있다 (`git commit -S` 로만).
    Off,
    /// 이 키로 된 설정이 없다.
    None,
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum ObStep {
    Key,
    Enroll,
    Git,
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum EnrollPhase {
    Idle,
    /// 기기 이름이 쓰이는지 서버에 묻는 중 (명세 5.1).
    Checking,
    /// 같은 이름의 기기가 있다. 덮어쓸지 이름을 바꿀지 고른다.
    ConfirmReplace,
    Sending,
    /// 이미 허용된 키라서 토큰을 다시 받는 승인에 이 키로 서명하는 중 (v0.13).
    Signing,
    /// 접수됐고, 서버 목록에 보이기를 기다린다.
    Waiting,
    Done { visible: bool },
    /// 접수됐고, 서버 관리자가 승인해야 쓸 수 있다.
    Pending,
}

/// 첫 실행 안내 (키 고르기 → 서버 등록 → git 연동). 나중에 한 단계만 따로 열 수도 있다.
pub struct Onboard {
    pub step: ObStep,
    /// 설정에서 한 단계만 연 경우 — 끝나면 닫는다.
    pub single: bool,
    pub use_new: bool,
    pub existing_path: String,
    pub new_path: String,
    pub busy: bool,
    pub error: Option<String>,
    pub need_otp: bool,
    pub phase: EnrollPhase,
    /// 확인을 마친 기기 이름 (쓰이지 않거나, 덮어쓰기로 정했다). 이 이름이면 묻지 않고 등록한다.
    pub checked_name: Option<String>,
    /// 쓰이고 있다고 확인된 기기 이름.
    pub conflict_name: Option<String>,
    /// 등록 응답의 `replaces` — 같은 이름의 기존 기기는 조회가 끊긴다.
    pub replaces: bool,
    pub git_signing: bool,
    /// 서버 주소가 정해져 있지 않아 등록 단계에서 먼저 묻는다.
    pub ask_server: bool,
    /// 이 키가 서버에 이미 허용돼 있어 토큰만 다시 받는다 (v0.13). 승인에 적을 서버 식별자.
    pub renew_server: Option<String>,
    /// 그 등록에 붙일 `token_renew` 승인과 그 승인을 만든 때(서명 창을 띄운 때). 기한(5분)이 지나기 전에만 쓴다.
    pub renew_approval: Option<(serde_json::Value, i64)>,
}

#[derive(Clone, PartialEq, Debug)]
pub enum StackPhase {
    /// 로그인 창. 순서는 로그인 → 저장소 → 브랜치 → 등록이다.
    Login,
    LoggingIn,
    /// 로그인했고, 저장소 목록을 받는 중 (등록할 때만).
    Loading,
    /// 등록: 저장소·브랜치·이름을 고른다. 제외·재배포: 확인한다.
    Ready,
    Sending,
    /// 접수됐고(202), 결과를 알리는 이벤트를 기다린다.
    Waiting,
    Added { title: String, deploy_key: Option<String> },
    Removed,
    /// 재배포 요청이 접수됐다. 뒤따르는 배포는 알림으로 온다.
    Requested,
    /// 일시정지·재개·승인·거부·되돌리기가 반영됐다. 서버가 낸 이벤트의 제목을 그대로 보인다.
    Done { title: String },
    /// 접수는 됐는데 결과 이벤트가 오지 않았다.
    NoResult,
}

/// 스택 요청 창. 등록·제외·재배포, 일시정지·재개, 승인·거부, 되돌리기를 같은 차례(로그인 → 확인 → 결과)로 다룬다.
/// 저장소는 목록에서만 고르고, 소유자·폴더·절차·도메인은 입력받지 않는다.
pub struct StackDialog {
    pub op: net::StackOp,
    /// 대상 스택, 또는 등록 요청에 보낸 이름.
    pub name: String,
    /// `소유자/저장소`.
    pub repo: String,
    pub phase: StackPhase,
    pub error: Option<String>,
    /// 서버가 OTP 를 달라고 했다.
    pub need_otp: bool,
    /// 관리 세션(`sgs_…`). 이 창이 떠 있는 동안 메모리에만 있고, 닫으면 끝낸다.
    session: Option<Secret>,
    session_until: i64,
    login_at: i64,
    sent_at: i64,
    pub repos: Vec<Repo>,
    /// 목록이 오래됐거나 비어 있는 이유.
    pub repos_note: Option<String>,
    pub selected: Option<usize>,
    /// 고른 브랜치 (서버가 브랜치 목록을 준 저장소). 목록이 없으면 입력 칸의 값을 쓴다.
    pub branch: String,
    /// 승인·거부할 커밋. 창을 열 때 서버가 기다리던 그 커밋이다.
    pub commit: String,
    /// 그 커밋의 제목 (있으면).
    pub subject: Option<String>,
    /// 그 스택의 승인자. 없으면 `admin` 역할 전부다.
    approvers: Option<Vec<String>>,
    /// 되돌릴 수 있는 배포본 (창을 열 때의 목록)과 고른 것.
    pub targets: Vec<RollbackTarget>,
    pub target: Option<usize>,
    /// 요청에 붙일 서명한 승인(이력 이어 받기, 추가, 제외). 서명 창이 끝나면 채우고, 보낼 때 비운다.
    approval: Option<serde_json::Value>,
    /// 서명 창에 맡긴 승인의 대상. 서명하는 사이에 고른 것이 바뀌었으면 그 승인을 쓰지 않는다.
    sign_target: Option<String>,
    /// 추가·제외에 서명한 승인을 받는 서버인가 (0.16 부터). 아니면 승인 없이 보내고 정리하는 선택도 없다.
    pub signed: bool,
    /// 제외하면서 컨테이너도 내린다 / 배포 폴더도 지운다.
    pub down: bool,
    pub wipe: bool,
}

impl StackDialog {
    /// 이 창이 그 대상의 승인을 기다리는가. 서명하는 사이에 닫고 다른 창을 열었으면 아니다.
    pub fn awaits_approval(&self, target: &str) -> bool {
        self.phase == StackPhase::Ready && self.sign_target.as_deref() == Some(target)
    }

    /// 제외하면서 정리할 것 (명세 6.4). 예전 서버에는 보내지 않는다.
    pub fn cleanup(&self) -> &'static str {
        match (self.signed, self.wipe, self.down) {
            (false, _, _) => "none",
            (_, true, _) => "all",
            (_, _, true) => "containers",
            _ => "none",
        }
    }

    pub fn picked(&self) -> Option<&Repo> {
        self.selected.and_then(|i| self.repos.get(i))
    }

    /// 개발용 미리 보기: 로그인을 마친 스택 요청 창 (커밋 하나에 대한 요청).
    #[cfg(debug_assertions)]
    pub(crate) fn preview_op(op: net::StackOp, name: &str, commit: &str, subject: Option<String>) -> Self {
        let mut d = Self::preview_add(Vec::new(), None, "");
        d.op = op;
        d.name = name.to_string();
        d.commit = commit.to_string();
        d.subject = subject;
        d
    }

    /// 개발용 미리 보기: 로그인을 마치고 저장소 목록을 받은 스택 등록 창.
    #[cfg(debug_assertions)]
    pub(crate) fn preview_add(repos: Vec<Repo>, selected: Option<usize>, branch: &str) -> Self {
        StackDialog {
            op: net::StackOp::Add,
            name: String::new(),
            repo: String::new(),
            phase: StackPhase::Ready,
            error: None,
            need_otp: false,
            session: None,
            session_until: 0,
            login_at: 0,
            sent_at: 0,
            repos,
            repos_note: None,
            selected,
            branch: branch.to_string(),
            commit: String::new(),
            subject: None,
            approvers: None,
            targets: Vec::new(),
            target: None,
            approval: None,
            sign_target: None,
            signed: true,
            down: true,
            wipe: false,
        }
    }
}

/// 이 저장소·브랜치로 이미 등록된 스택의 이름.
pub fn taken_by<'a>(repo: &'a Repo, branch: &str) -> Option<&'a str> {
    repo.stacks.iter().find(|s| s.branch.as_deref().unwrap_or("main") == branch).map(|s| s.name.as_str())
}

/// 접수된 스택 요청의 결과 이벤트를 이 시간 동안 기다린다 (보통 몇 초 안에 온다).
const STACK_RESULT_WAIT_SECS: i64 = 60;
/// 되돌리기는 배포 프로세스가 다음 주기에 실행하므로 더 기다린다.
const ROLLBACK_RESULT_WAIT_SECS: i64 = 150;

/// 요청이 반영됐을 때 서버가 내는 이벤트 (명세 6.10~6.12).
fn done_event(op: net::StackOp) -> Option<&'static str> {
    match op {
        net::StackOp::Pause => Some("stack_paused"),
        net::StackOp::Resume => Some("stack_resumed"),
        net::StackOp::Approve => Some("deploy_approved"),
        net::StackOp::Reject => Some("deploy_approval_declined"),
        net::StackOp::Rollback => Some("deploy_rollback"),
        net::StackOp::AcceptHistory => Some("history_accept_requested"),
        _ => None,
    }
}

/// 경고 하나.
pub struct Issue {
    pub tone: Tone,
    pub text: String,
    /// 누르면 할 일 (화면 옮기기, 그 스택 열기).
    pub nav: Option<Action>,
}

/// 조회가 401 인 이유 (`Conn::Unauthorized`). 화면마다 같은 이유를 말하도록 여기서 정한다.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum AuthIssue {
    /// 이 PC 의 키가 관리자의 승인을 기다린다. 승인되면 자동으로 풀린다.
    Pending,
    /// 등록 요청이 거부됐다.
    Declined,
    /// 토큰이 폐기됐거나 맞지 않는다.
    Revoked,
}

/// 이 키(`fp`)의 요청이 거부됐다는 이벤트의 자리. 거부된 뒤에 같은 키가 등록됐으면 지난 일이다.
fn declined_event(events: &[Event], fp: Option<&str>) -> Option<usize> {
    let fp = fp?;
    let last = events.iter().rposition(|e| matches!(e.kind.as_str(), "signer_declined" | "signer_added") && e.extra_str("fingerprint") == Some(fp))?;
    (events[last].kind == "signer_declined").then_some(last)
}

fn auth_issue(declined: bool, awaiting: bool) -> AuthIssue {
    match (declined, awaiting) {
        (true, _) => AuthIssue::Declined,
        (_, true) => AuthIssue::Pending,
        _ => AuthIssue::Revoked,
    }
}

/// 최근 것이 위에 오는 목록(알림·기록)에 `added` 개가 더 왔을 때 고른 줄. 보고 있던 항목을 그대로 둔다.
/// 그 화면을 보고 있지 않았으면 선택을 풀어 다음에 가장 최근 것부터 보인다.
fn shifted_row(sel: Option<usize>, old_len: usize, added: usize, shown: bool) -> Option<usize> {
    (shown && old_len > 0).then(|| sel.unwrap_or(0).min(old_len - 1) + added)
}

/// 닫을 때까지 떠 있는 경보.
#[derive(Clone)]
pub struct Alert {
    pub title: String,
    pub detail: String,
    /// "알림 보기"를 누르면 갈 화면. 없으면 알림 화면.
    pub nav: Option<View>,
    /// `nav` 가 관리 화면일 때 열 탭.
    pub tab: Option<crate::manage::Tab>,
}

pub struct App {
    pub settings: Settings,
    pub state: State,
    pub theme: Theme,
    pub wins: [Option<Win>; 3],
    pub tray: Tray,

    pub view: View,
    pub selected: HashMap<View, usize>,
    pub scroll: HashMap<ScrollId, f32>,
    pub toast: Option<String>,
    pub deferred: Vec<Deferred>,
    sidebar_drag: bool,
    /// 끌고 있는 스크롤 막대와, 막대의 위쪽 끝에서 잡은 곳까지의 거리.
    scroll_drag: Option<(ScrollId, f32)>,

    pub vault: Arc<Vault>,
    pub key_path: Arc<Mutex<String>>,
    pub key: Option<KeyInfo>,
    pub key_error: Option<String>,
    pub key_no_passphrase: bool,
    /// 이 PC 의 키 등록 요청이 거부됐다는 이벤트(`signer_declined`)을 받았다. 다시 등록하면 지운다.
    pub declined: bool,
    pub last_use: i64,

    pub jobs: VecDeque<Box<SignJob>>,
    pub signing: bool,
    pub prompt: Option<Prompt>,
    pub sign_log: Vec<SignRecord>,
    pub signed: HashSet<String>,

    pub net: Arc<net::Shared>,
    pub conn: Conn,
    pub status: Option<Status>,
    pub signers: Option<Vec<Signer>>,
    pub deploys: Vec<Deploy>,
    /// 열어 둔 배포 로그. 다른 항목을 고르거나 화면을 옮기면 닫힌다.
    pub deploy_log: Option<DeployLogView>,
    pub alerts: Vec<Alert>,

    pub git: GitState,
    /// 필요한 프로그램(git, OpenSSH) 확인 결과. 아직 확인 전이면 없다.
    pub deps: Option<deps::Report>,
    /// 마지막으로 확인을 시작한 때. 빠진 것이 있으면 tick 에서 가끔 다시 본다.
    pub deps_checked_at: i64,
    pub autostart: bool,
    pub onboard: Option<Onboard>,
    pub stack_dlg: Option<StackDialog>,
    pub manage: Manage,
    pub pending_signers: Vec<PendingSigner>,
}

impl App {
    pub fn new(wins: [Option<Win>; 3], tray: Tray, theme: Theme) -> App {
        let mut settings = Settings::load();
        let mut state = State::load();
        // 빌드에 넣은 서버 주소로 고정한다. 예전에 다른 주소를 썼으면 그 서버의 이벤트 위치와 목록은 버린다.
        // 그 서버의 조회 토큰도 지운다: 이 빌드로는 다시 쓸 수 없는데 자격 증명 관리자에 남는다.
        let old_server = settings.server_url.clone();
        if settings.apply_server_lock() {
            if !old_server.is_empty() {
                signet::cred::forget_server(&old_server);
            }
            state.cursor = None;
            state.events.clear();
            state.seen_event = None;
            settings.save();
            state.save();
        }
        let sign_log = signlog::load_all();
        let signed = sign_log.iter().filter_map(|r| r.object.clone()).collect();
        let vault = Arc::new(Vault::default());
        let key_path = Arc::new(Mutex::new(settings.key_path.clone()));
        let net = net::Shared::new(settings.server_url.clone(), state.cursor.clone());
        // 토큰이 있는지는 `start` 뒤에 안다. 없으면 `Msg::TokenLoaded` 가 바로잡는다.
        let conn = if settings.server_url.is_empty() { Conn::NoToken } else { Conn::Connecting };
        let mut app = App {
            theme,
            wins,
            tray,
            view: View::Overview,
            selected: HashMap::new(),
            scroll: HashMap::new(),
            toast: None,
            deferred: Vec::new(),
            sidebar_drag: false,
            scroll_drag: None,
            vault,
            key_path,
            key: None,
            key_error: None,
            key_no_passphrase: false,
            declined: false,
            last_use: now_unix(),
            jobs: VecDeque::new(),
            signing: false,
            prompt: None,
            sign_log,
            signed,
            net,
            conn,
            status: None,
            signers: None,
            deploys: Vec::new(),
            deploy_log: None,
            stack_dlg: None,
            alerts: Vec::new(),
            git: GitState::default(),
            deps: None,
            deps_checked_at: 0,
            autostart: win::autostart_get(),
            onboard: None,
            manage: Manage::default(),
            pending_signers: Vec::new(),
            settings,
            state,
        };
        if !app.settings.onboarded {
            app.onboard = Some(app.new_onboard(ObStep::Key, false));
        }
        app
    }

    /// 스레드들을 띄운다. 창이 다 만들어진 뒤에 부른다.
    pub fn start(&mut self) -> std::io::Result<()> {
        // 서명 요청을 받는 통로부터 연다. 나머지가 늦어도 커밋은 된다.
        signing::start_pipe(self.vault.clone(), self.key_path.clone())?;
        net::start(self.net.clone());
        self.load_key();
        self.refresh_git();
        self.update_tray();
        Ok(())
    }
}
