//! 앱의 상태와 동작: 잠금, 서명 요청 처리, 서버에서 받은 정보, 설정.

use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::atomic::{AtomicIsize, Ordering};
use std::sync::{Arc, Mutex};

use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::UI::WindowsAndMessaging::{PostMessageW, WM_APP};

use signet::api::{event_after, Deploy, Event, PendingSigner, RemoteStacks, Repo, RepoList, RollbackTarget, Severity, SigStatus, Signer, StackState, Status};
use signet::deps;
use signet::git;
use signet::http::ApiError;
use signet::ipc::Response;
use signet::settings::{self, Registration, Settings, State, ThemeMode};
use signet::signlog::{self, Outcome, SignRecord};
use signet::sshkey::{self, KeyInfo};
use signet::util::{self, now_unix, Secret};
use signet::paths;

use crate::gfx::{Gfx, Input, Theme, Tone};
use crate::manage::{ApproveJob, Manage};
use crate::net::{self, EnrollResult};
use crate::signing::{self, SignJob, SignResult, Vault};
use crate::tray::{Level, Tray, TrayState};
use crate::win::{self, Win};
use crate::{dialogs, views};

pub const WM_APP_MSG: u32 = WM_APP + 1;
pub const WM_APP_TRAY: u32 = WM_APP + 2;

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
}

#[derive(Clone, PartialEq, Debug)]
pub enum Action {
    Nav(View),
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
    StackSubmit,
    StackClose,
    /// 등록 창에서 저장소를 고른다 (목록의 순서).
    StackPickRepo(usize),
    StackPickBranch(String),
    /// 서버가 알려 준 스택 주소를 브라우저로 연다.
    OpenUrl(String),
    /// GitHub 의 배포 키 등록 화면을 연다 (`소유자/저장소`).
    OpenDeployKeys(String),
    // 창 단추
    WinMinimize,
    WinMaximize,
    WinClose,
    /// 배포 기록 하나의 로그를 서버에서 받아 연다.
    OpenDeployLog(String),
    CloseDeployLog,
    CopyDeployLog,
    OpenDataDir,
    // 설정
    AutoLock(u32),
    ToggleSessionLock,
    ToggleSleepLock,
    ToggleNotifyInfo,
    ToggleAutostart,
    ToggleCloseToTray,
    Theme(ThemeMode),
    /// 왼쪽 메뉴의 경계. 누르는 것이 아니라 끈다 (win.rs 가 따로 다룬다).
    SidebarDrag,
    GitGlobal(bool),
    /// 빠진 프로그램을 설치한다 (git: winget, OpenSSH: Windows 기능 또는 내려받기 쪽).
    InstallDep(deps::Dep),
    /// 필요한 프로그램을 다시 확인한다.
    DepsRecheck,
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
    Enroll(EnrollResult),
    EnrollVisible(bool),
    /// 등록 요청은 접수됐지만 서버에서 승인해야 한다.
    EnrollPending,
    Session(net::SessionResult),
    Repos(Result<Box<RepoList>, String>),
    StackRequest(net::StackResult),
    /// 관리 화면의 로그인 결과.
    ManageSession(net::SessionResult),
    ManageData { what: net::ManageGet, result: Result<net::ManageData, String> },
    ManagePosted { op: crate::manage::Op, result: net::ManagePost },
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
static MAIN_HWND: AtomicIsize = AtomicIsize::new(0);

pub fn set_main_hwnd(h: HWND) {
    MAIN_HWND.store(h.0 as isize, Ordering::SeqCst);
}

/// 다른 스레드에서 화면 스레드로 소식을 보낸다.
pub fn post(m: Msg) {
    QUEUE.lock().unwrap().push_back(m);
    let h = MAIN_HWND.load(Ordering::SeqCst);
    if h != 0 {
        unsafe {
            let _ = PostMessageW(Some(HWND(h as *mut _)), WM_APP_MSG, WPARAM(0), LPARAM(0));
        }
    }
}

pub fn take_msg() -> Option<Msg> {
    QUEUE.lock().unwrap().pop_front()
}

/// 메시지를 돌리는 동안에는 할 수 없어 뒤로 미루는 일 (대화 상자 등).
pub enum Deferred {
    PickKey,
    Open(String),
    /// 관리자 권한으로 실행한다 (UAC 창이 뜬다): 실행 파일, 인자.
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
    /// 관리 요청에 붙일 승인에 서명하려고 뜬 것이면 그 요청. 이때는 잠금이 풀려 있어도 늘 암호를 묻는다.
    pub approve: Option<Box<ApproveJob>>,
    pub error: Option<String>,
    pub busy: bool,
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
    /// 접수됐고(202), 결과를 알리는 사건을 기다린다.
    Waiting,
    Added { title: String, deploy_key: Option<String> },
    Removed,
    /// 재배포 요청이 접수됐다. 뒤따르는 배포는 알림으로 온다.
    Requested,
    /// 일시정지·재개·승인·거부·되돌리기가 반영됐다. 서버가 낸 사건의 제목을 그대로 보인다.
    Done { title: String },
    /// 접수는 됐는데 결과 사건이 오지 않았다.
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
    /// 목록이 오래됐거나 비어 있는 까닭.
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
}

impl StackDialog {
    pub fn picked(&self) -> Option<&Repo> {
        self.selected.and_then(|i| self.repos.get(i))
    }
}

/// 이 저장소·브랜치로 이미 등록된 스택의 이름.
pub fn taken_by<'a>(repo: &'a Repo, branch: &str) -> Option<&'a str> {
    repo.stacks.iter().find(|s| s.branch.as_deref().unwrap_or("main") == branch).map(|s| s.name.as_str())
}

/// 접수된 스택 요청의 결과 사건을 이 시간 동안 기다린다 (보통 몇 초 안에 온다).
const STACK_RESULT_WAIT_SECS: i64 = 60;
/// 되돌리기는 배포 부품이 다음 주기에 실행하므로 더 기다린다.
const ROLLBACK_RESULT_WAIT_SECS: i64 = 150;

/// 요청이 반영됐을 때 서버가 내는 사건 (명세 6.10~6.12).
fn done_event(op: net::StackOp) -> Option<&'static str> {
    match op {
        net::StackOp::Pause => Some("stack_paused"),
        net::StackOp::Resume => Some("stack_resumed"),
        net::StackOp::Approve => Some("deploy_approved"),
        net::StackOp::Reject => Some("deploy_approval_declined"),
        net::StackOp::Rollback => Some("deploy_rollback"),
        _ => None,
    }
}

/// 경고 하나.
pub struct Issue {
    pub tone: Tone,
    pub text: String,
    pub nav: Option<View>,
}

/// 닫을 때까지 떠 있는 경보.
#[derive(Clone)]
pub struct Alert {
    pub title: String,
    pub detail: String,
    /// "알림 보기"를 누르면 갈 화면. 없으면 알림 화면.
    pub nav: Option<View>,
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

    pub vault: Arc<Vault>,
    pub key_path: Arc<Mutex<String>>,
    pub key: Option<KeyInfo>,
    pub key_error: Option<String>,
    pub key_no_passphrase: bool,
    /// 이 PC 의 키 등록 요청이 거부됐다는 사건(`signer_declined`)을 받았다. 다시 등록하면 지운다.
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
        // 빌드에 넣은 서버 주소로 고정한다. 예전에 다른 주소를 썼으면 그 서버의 사건 위치와 목록은 버린다.
        if settings.apply_server_lock() {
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
        let conn = if net.has_token() { Conn::Connecting } else { Conn::NoToken };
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
        signing::start_pipe(self.vault.clone(), self.key_path.clone())?;
        net::start(self.net.clone());
        self.load_key();
        self.refresh_git();
        self.update_tray();
        Ok(())
    }

    // ── 창 ──

    pub fn hwnd(&self, k: WinKind) -> Option<HWND> {
        self.wins[k as usize].as_ref().map(|w| w.hwnd)
    }

    pub fn invalidate(&self, k: WinKind) {
        if let Some(h) = self.hwnd(k) {
            win::invalidate(h);
        }
    }

    pub fn paint(&mut self, k: WinKind, gfx: &mut Gfx) {
        let Some(mut w) = self.wins[k as usize].take() else { return };
        let input = Input { mouse: w.mouse, down: w.down, scroll: if k == WinKind::Main { self.scroll.clone() } else { HashMap::new() } };
        let mut again = false;
        let zoomed = win::is_zoomed(w.hwnd);
        if let Some(mut ui) = w.surface.begin(gfx, self.theme, input) {
            match k {
                WinKind::Main if self.onboard.is_some() => dialogs::onboard(&mut ui, self),
                WinKind::Main if self.stack_dlg.is_some() => dialogs::stack(&mut ui, self),
                WinKind::Main => views::main(&mut ui, self),
                WinKind::Prompt => dialogs::prompt(&mut ui, self),
                WinKind::Alert => dialogs::alert(&mut ui, self),
            }
            if k == WinKind::Main {
                views::caption_buttons(&mut ui, zoomed);
            }
            let (hits, scrolls, edits) = w.surface.end(ui);
            w.hits = hits;
            w.scrolls = scrolls;
            w.place_edits(&edits);
            for s in &w.scrolls {
                let max = (s.content - s.rect.h).max(0.0);
                if let Some(o) = self.scroll.get_mut(&s.id) {
                    if *o > max {
                        *o = max;
                        again = true;
                    }
                }
            }
        }
        let hwnd = w.hwnd;
        self.wins[k as usize] = Some(w);
        if again {
            win::invalidate(hwnd);
        }
    }

    /// 이 자리를 잡고 끌면 창이 움직이는가 (제목 표시줄 노릇을 하는 자리). 단추 같은 것이 있는 자리는 부르는 쪽에서 먼저 걸러 낸다.
    pub fn is_caption(&self, k: WinKind, p: (f32, f32)) -> bool {
        match k {
            WinKind::Main => {
                let in_sidebar_head = self.onboard.is_none() && self.stack_dlg.is_none() && p.1 < views::SIDEBAR_HEAD_H && p.0 < settings::clamp_sidebar(self.settings.sidebar_width);
                p.1 < views::CAPTION_H || in_sidebar_head
            }
            // 암호 창은 작아서 바탕 어디든 잡을 수 있게 한다.
            WinKind::Prompt => true,
            WinKind::Alert => false,
        }
    }

    pub(crate) fn edit_text(&self, k: WinKind, id: EditId) -> String {
        self.wins[k as usize].as_ref().map(|w| w.edit_text(id)).unwrap_or_default()
    }

    pub(crate) fn set_edit(&self, k: WinKind, id: EditId, s: &str) {
        if let Some(w) = self.wins[k as usize].as_ref() {
            w.set_edit_text(id, s);
        }
    }

    pub(crate) fn focus_edit(&self, k: WinKind, id: EditId) {
        if let Some(w) = self.wins[k as usize].as_ref() {
            w.focus_edit(id);
        }
    }

    pub fn show_main(&mut self) {
        if let Some(h) = self.hwnd(WinKind::Main) {
            win::show(h, true);
        }
        self.invalidate(WinKind::Main);
    }

    pub fn main_visible(&self) -> bool {
        self.hwnd(WinKind::Main).is_some_and(win::is_visible)
    }

    /// 왼쪽 메뉴의 경계를 끄는 중: 마우스의 x 가 새 너비다.
    pub fn drag_sidebar(&mut self, x: f32) {
        self.sidebar_drag = true;
        let w = settings::clamp_sidebar(x);
        if w != self.settings.sidebar_width {
            self.settings.sidebar_width = w;
            self.invalidate(WinKind::Main);
        }
    }

    /// 지금 경계를 끌고 있는지 (끄는 동안 경계를 강조해 그린다).
    pub fn sidebar_dragging(&self) -> bool {
        self.sidebar_drag
    }

    pub fn drag_sidebar_end(&mut self) {
        self.sidebar_drag = false;
        self.settings.save();
    }

    pub fn set_theme(&mut self, theme: Theme) {
        self.theme = theme;
        win::set_edit_theme(&theme);
        self.tray.set_dark(theme.dark);
        let (small, big) = self.tray.window_icons();
        for k in [WinKind::Main, WinKind::Prompt, WinKind::Alert] {
            if let Some(h) = self.hwnd(k) {
                win::set_window_icons(h, small, big);
                win::apply_dark_title(h, theme.dark);
                win::invalidate(h);
            }
        }
    }

    // ── 키와 잠금 ──

    pub fn unlocked(&self) -> bool {
        self.vault.is_unlocked()
    }

    pub fn key_name(&self) -> String {
        let p = &self.settings.key_path;
        if p.is_empty() {
            return String::new();
        }
        std::path::Path::new(p).file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_else(|| p.clone())
    }

    fn load_key(&mut self) {
        let path = self.settings.key_path.clone();
        *self.key_path.lock().unwrap() = path.clone();
        if path.is_empty() {
            self.key = None;
            self.key_error = None;
            return;
        }
        std::thread::spawn(move || {
            let info = sshkey::key_info(&path);
            let no_passphrase = info.is_ok() && sshkey::has_no_passphrase(&path);
            post(Msg::KeyLoaded { path, info, no_passphrase });
        });
    }

    pub fn lock(&mut self) {
        self.vault.lock();
        self.update_tray();
        self.invalidate(WinKind::Main);
    }

    fn update_tray(&mut self) {
        let state = if !self.alerts.is_empty() || self.unread_critical() > 0 {
            TrayState::Alert
        } else if self.unlocked() {
            TrayState::Unlocked
        } else {
            TrayState::Locked
        };
        let tip = if self.unlocked() { "Signet · 잠금 해제됨" } else { "Signet · 잠김" };
        self.tray.update(state, tip);
    }

    /// 암호 창을 띄운다. 풀려 있을 때는 창 없이 바로 서명하므로, 이 창은 잠금을 풀 때만 뜬다.
    fn open_prompt(&mut self, job: Option<Box<SignJob>>, error: Option<String>) {
        let has_job = job.is_some();
        self.prompt = Some(Prompt { job, approve: None, error, busy: false });
        self.show_prompt(if has_job { 486.0 } else { 336.0 });
    }

    /// 관리 요청에 붙일 승인에 서명하는 창. 풀려 있어도 암호를 묻는다: 승인 하나하나를 사람이 확인하게 한다.
    pub(crate) fn open_approve(&mut self, job: ApproveJob) {
        if self.prompt.is_some() {
            self.toast("서명 창이 이미 떠 있습니다");
            return;
        }
        self.prompt = Some(Prompt { job: None, approve: Some(Box::new(job)), error: None, busy: false });
        self.show_prompt(486.0);
    }

    fn show_prompt(&mut self, height: f32) {
        self.set_edit(WinKind::Prompt, EditId::PromptPass, "");
        if let Some(h) = self.hwnd(WinKind::Prompt) {
            win::place_prompt(h, 440.0, height);
            win::show(h, true);
        }
        self.focus_edit(WinKind::Prompt, EditId::PromptPass);
        self.invalidate(WinKind::Prompt);
    }

    fn close_prompt(&mut self) {
        self.prompt = None;
        self.set_edit(WinKind::Prompt, EditId::PromptPass, "");
        if let Some(h) = self.hwnd(WinKind::Prompt) {
            win::hide(h);
        }
    }

    /// 기다리는 서명 요청이 있으면 다음 것을 처리한다.
    fn pump_jobs(&mut self) {
        if self.signing {
            return;
        }
        if let Some(p) = &mut self.prompt {
            // 손으로 잠금 해제 창을 띄워 둔 사이에 요청이 오면 그 창에 요청을 싣는다 (승인 서명 창에는 싣지 않는다).
            if p.job.is_none() && p.approve.is_none() && !p.busy {
                if let Some(job) = self.jobs.pop_front() {
                    self.open_prompt(Some(job), None);
                }
            }
            return;
        }
        let Some(job) = self.jobs.pop_front() else { return };
        match self.vault.secret() {
            None => self.open_prompt(Some(job), None),
            // 풀려 있으면 어느 브랜치든 묻지 않고 서명한다.
            Some(secret) => {
                self.signing = true;
                signing::run_sign(job, secret, self.vault.clone());
            }
        }
    }

    fn record(&mut self, job: &SignJob, outcome: Outcome, object: Option<String>) {
        let rec = SignRecord {
            at: util::iso_utc(now_unix()),
            repo: job.repo.toplevel.clone(),
            branch: job.repo.branch.clone(),
            kind: job.payload.kind,
            subject: job.payload.subject.clone(),
            object: object.clone(),
            fingerprint: self.key.as_ref().map(|k| k.fingerprint.clone()),
            outcome,
        };
        signlog::append(&rec);
        if let Some(o) = object {
            self.signed.insert(o);
        }
        self.sign_log.push(rec);
    }

    fn on_approve_signed(&mut self, result: Result<String, String>, wrong_pass: bool, secret: Secret) {
        drop(secret);
        let Some(p) = &mut self.prompt else { return };
        if p.approve.is_none() {
            return;
        }
        p.busy = false;
        match result {
            Ok(sig) => {
                let job = p.approve.take();
                self.close_prompt();
                if let Some(job) = job {
                    self.approve_signed(*job, sig);
                }
                self.pump_jobs();
            }
            Err(_) if wrong_pass => {
                p.error = Some("암호가 맞지 않습니다.".into());
                self.focus_edit(WinKind::Prompt, EditId::PromptPass);
                self.invalidate(WinKind::Prompt);
            }
            Err(e) => {
                let label = p.approve.take().map(|a| a.op.label()).unwrap_or_default();
                self.close_prompt();
                self.approve_failed(format!("{label}: 승인에 서명하지 못했습니다. {e}"));
                self.pump_jobs();
            }
        }
    }

    fn on_sign_done(&mut self, r: SignResult) {
        self.signing = false;
        if r.code == 0 {
            if !self.unlocked() {
                self.vault.unlock(r.secret);
            }
            self.last_use = now_unix();
            self.record(&r.job, Outcome::Signed, r.object);
            let _ = r.job.reply.send(Response::Signed { code: 0, stdout: r.stdout, stderr: r.stderr });
            self.close_prompt();
        } else if r.wrong_pass {
            // 보관해 둔 암호가 더는 맞지 않으면(키가 바뀜) 잠근다.
            self.vault.lock();
            self.open_prompt(Some(Box::new(r.job)), Some("암호가 맞지 않습니다.".into()));
            self.update_tray();
            self.invalidate(WinKind::Main);
            return;
        } else {
            self.record(&r.job, Outcome::Failed, None);
            let _ = r.job.reply.send(Response::Signed { code: r.code, stdout: r.stdout, stderr: r.stderr });
            self.close_prompt();
        }
        self.update_tray();
        self.invalidate(WinKind::Main);
        self.pump_jobs();
    }

    fn prompt_submit(&mut self) {
        let Some(p) = &mut self.prompt else { return };
        if p.busy {
            return;
        }
        let secret = Secret::new(self.wins[WinKind::Prompt as usize].as_ref().map(|w| w.edit_text(EditId::PromptPass)).unwrap_or_default());
        if secret.is_empty() {
            p.error = Some("암호를 입력하세요.".into());
            self.invalidate(WinKind::Prompt);
            return;
        }
        p.busy = true;
        p.error = None;
        if let Some(job) = &p.approve {
            signing::run_approve(self.settings.key_path.clone(), job.payload.clone(), secret, self.vault.clone());
            self.set_edit(WinKind::Prompt, EditId::PromptPass, "");
            self.invalidate(WinKind::Prompt);
            return;
        }
        match p.job.take() {
            Some(job) => {
                self.signing = true;
                signing::run_sign(job, secret, self.vault.clone());
            }
            None => signing::run_check(self.settings.key_path.clone(), secret, self.vault.clone()),
        }
        self.set_edit(WinKind::Prompt, EditId::PromptPass, "");
        self.invalidate(WinKind::Prompt);
    }

    fn prompt_cancel(&mut self) {
        let Some(p) = &mut self.prompt else { return };
        if p.busy {
            return;
        }
        let approving = p.approve.take().map(|a| a.op.label());
        if let Some(job) = p.job.take() {
            self.record(&job, Outcome::Denied, None);
            let _ = job.reply.send(Response::Denied { message: "서명 요청을 거부했습니다.".into() });
        }
        self.close_prompt();
        if let Some(label) = approving {
            self.approve_failed(format!("{label}: 승인을 취소했습니다."));
        }
        self.invalidate(WinKind::Main);
        self.pump_jobs();
    }

    // ── 서버 ──

    pub fn unread(&self) -> usize {
        match &self.state.seen_event {
            Some(seen) => self.state.events.iter().filter(|e| event_after(&e.id, seen)).count(),
            None => self.state.events.len(),
        }
    }

    pub fn unread_critical(&self) -> usize {
        let seen = self.state.seen_event.as_deref().unwrap_or("");
        self.state.events.iter().filter(|e| e.severity == Severity::Critical && event_after(&e.id, seen)).count()
    }

    fn mark_events_seen(&mut self) {
        let last = self.state.events.last().map(|e| e.id.clone());
        if last.is_some() && last != self.state.seen_event {
            self.state.seen_event = last;
            self.state.save();
            self.update_tray();
        }
    }

    /// 서버 정보가 오래됐는지 (`generated_at` 이 3분 넘게 지남). 지난 초를 돌려준다.
    pub fn stale_secs(&self) -> Option<i64> {
        let t = util::parse_utc(self.status.as_ref()?.generated_at.as_deref()?)?;
        let age = now_unix() - t;
        (age > 180).then_some(age)
    }

    /// 이 PC 의 키가 서버의 허용 목록에 있는지. 아직 모르면 `None`.
    pub fn key_registered(&self) -> Option<bool> {
        let fp = &self.key.as_ref()?.fingerprint;
        Some(self.signers.as_ref()?.iter().any(|s| &s.fingerprint == fp))
    }

    /// 이 스택의 마지막 커밋이 이 PC 의 서명 기록에 없는지. `Some(true)` 면 내 키로 서명됐는데도 기록에 없다.
    pub fn unknown_tip(&self, stack: &signet::api::Stack) -> Option<bool> {
        let tip = stack.github_tip.as_ref()?;
        if self.signed.contains(tip) {
            return None;
        }
        let mine = stack.signature.status == SigStatus::Valid
            && self.key.as_ref().is_some_and(|k| stack.signature.fingerprint.as_deref() == Some(k.fingerprint.as_str()));
        Some(mine)
    }

    fn check_unknown_commits(&mut self) {
        let Some(st) = &self.status else { return };
        let mut found = Vec::new();
        for s in &st.stacks {
            if self.unknown_tip(s) == Some(true) {
                let tip = s.github_tip.clone().unwrap_or_default();
                let key = format!("{}:{}", s.name, tip);
                if !self.state.unknown_notified.contains(&key) {
                    found.push((key, s.name.clone(), tip));
                }
            }
        }
        for (key, name, tip) in found {
            self.state.unknown_notified.push(key);
            let alert = Alert {
                title: format!("낯선 커밋: {name}"),
                detail: format!("{}: 내 키로 서명됐는데 이 PC의 서명 기록에 없습니다. 키가 다른 곳에서 쓰였을 수 있습니다.", util::short_hash(&tip)),
                nav: None,
            };
            // 앱의 알림 창으로만 알린다 (Windows 알림과 겹치지 않게).
            self.raise_alert(alert);
        }
        if self.state.unknown_notified.len() > 200 {
            let cut = self.state.unknown_notified.len() - 200;
            self.state.unknown_notified.drain(..cut);
        }
        self.state.save();
    }

    fn raise_alert(&mut self, a: Alert) {
        self.alerts.push(a);
        if let Some(h) = self.hwnd(WinKind::Alert) {
            win::place_alert(h, 392.0, 176.0);
            win::show(h, false);
            win::invalidate(h);
        }
        self.update_tray();
    }

    fn on_events(&mut self, events: Vec<Event>, cursor: Option<String>, backlog: bool) {
        if matches!(self.conn, Conn::Connecting | Conn::Offline(_)) {
            self.conn = Conn::Online;
        }
        if let Some(c) = cursor {
            self.state.cursor = Some(c);
        }
        if events.is_empty() {
            self.state.save();
            return;
        }
        self.state.push_events(&events);
        self.state.save();
        // 이 PC 의 키 요청이 거부됐으면 승인 대기를 멈춘다 (서버 0.11).
        let my_fp = self.key.as_ref().map(|k| k.fingerprint.clone());
        let declined_mine = |e: &Event| e.kind == "signer_declined" && my_fp.is_some() && e.extra_str("fingerprint") == my_fp.as_deref();
        if events.iter().any(declined_mine) {
            self.net.awaiting_approval.store(false, std::sync::atomic::Ordering::SeqCst);
            self.declined = true;
            if let Some(ob) = self.onboard.as_mut().filter(|o| o.phase == EnrollPhase::Pending) {
                ob.error = Some("요청이 거부되었습니다. 필요하면 다시 등록하세요.".into());
            }
        }
        if backlog && events.len() > 3 {
            // 꺼져 있던 동안의 사건은 하나씩 알리지 않고 요약한다.
            let critical = events.iter().filter(|e| e.severity == Severity::Critical).count();
            let warning = events.iter().filter(|e| e.severity == Severity::Warning).count();
            let level = if critical > 0 { Level::Critical } else if warning > 0 { Level::Warning } else { Level::Info };
            let text = format!("긴급 {critical}건 · 주의 {warning}건 · 기타 {}건", events.len() - critical - warning);
            // 긴급이 있으면 앱의 알림 창으로만 알린다. Windows 알림까지 띄우면 같은 내용이 두 번 보인다.
            if critical > 0 {
                self.raise_alert(Alert { title: format!("꺼져 있는 동안 긴급 알림 {critical}건"), detail: text, nav: None });
            } else {
                self.tray.notify(&format!("꺼져 있는 동안 알림 {}건", events.len()), &text, level);
            }
        } else {
            for e in &events {
                if declined_mine(e) {
                    self.tray.notify("요청이 거부되었습니다", "이 PC의 서명 키 등록 요청을 관리자가 거부했습니다.", Level::Warning);
                    continue;
                }
                match e.severity {
                    // 긴급은 닫을 때까지 떠 있는 앱의 알림 창으로 알린다 (Windows 알림은 띄우지 않는다: 중복).
                    // 다른 PC 의 키가 승인을 기다리면 관리 화면의 서명 키로 바로 간다.
                    Severity::Critical if e.kind == "signer_pending" => self.raise_alert(App::pending_alert(e)),
                    Severity::Critical => self.raise_alert(Alert { title: e.title.clone(), detail: e.detail.clone(), nav: None }),
                    Severity::Warning => self.tray.notify(&e.title, &e.detail, Level::Warning),
                    _ => {
                        if self.settings.notify_info {
                            self.tray.notify(&e.title, &e.detail, Level::Info);
                        }
                    }
                }
            }
        }
        self.stack_result(&events);
        self.manage_on_events(&events);
        if self.view == View::Events && self.main_visible() && self.onboard.is_none() {
            self.mark_events_seen();
        }
        self.update_tray();
        // 사건이 왔으면 상태도 바뀌었을 가능성이 높다.
        self.net.request_refresh();
        self.invalidate(WinKind::Main);
    }

    // ── 스택 등록·제외·재배포 ──

    /// 서버가 앱에서 스택을 관리하게 해 두었으면 그 설정.
    pub fn remote_stacks(&self) -> Option<&RemoteStacks> {
        self.status.as_ref().map(|s| &s.remote_stacks).filter(|r| r.enabled)
    }

    /// 일시정지·승인·되돌리기 요청을 받는 서버인가 (0.10 부터).
    pub fn has_controls(&self) -> bool {
        self.status.as_ref().is_some_and(|s| s.has_controls())
    }

    /// 창을 연다. 세션은 창마다 새로 받으므로 언제나 로그인부터 한다.
    fn stack_open(&mut self, op: net::StackOp, name: Option<String>) {
        use net::StackOp::*;
        let supported = match op {
            Add | Remove | Redeploy => self.remote_stacks().is_some(),
            Pause | Resume | Approve | Reject | Rollback => self.has_controls(),
        };
        if !supported || self.onboard.is_some() || self.stack_dlg.is_some() {
            return;
        }
        let m = WinKind::Main;
        let stack = name.as_ref().and_then(|n| self.status.as_ref()?.stacks.iter().find(|st| &st.name == n));
        let repo = stack.and_then(|st| st.repo.clone()).unwrap_or_default();
        // 승인·거부는 서버가 지금 기다리는 커밋 하나에 대한 것이고, 되돌리기는 서버가 준 목록에서만 고른다.
        let pending = stack.and_then(|st| st.approval.as_ref()).filter(|a| a.pending_commit().is_some());
        let commit = pending.and_then(|a| a.commit.clone()).unwrap_or_default();
        let subject = stack.filter(|st| st.github_tip.as_deref() == Some(commit.as_str())).and_then(|st| st.github_tip_subject.clone());
        let approvers = pending.and_then(|a| a.approvers.clone());
        let targets = if op == Rollback && self.status.as_ref().is_some_and(|s| s.remote_rollback) { stack.map(|st| st.rollback_to.clone()).unwrap_or_default() } else { Vec::new() };
        if (matches!(op, Approve | Reject) && commit.is_empty()) || (op == Rollback && targets.is_empty()) {
            return;
        }
        for id in [EditId::StackName, EditId::StackBranch, EditId::StackReason, EditId::Password, EditId::Otp] {
            self.set_edit(m, id, "");
        }
        self.scroll.remove(&ScrollId::Repos);
        self.stack_dlg = Some(StackDialog {
            op,
            name: name.unwrap_or_default(),
            repo,
            phase: StackPhase::Login,
            error: None,
            need_otp: false,
            session: None,
            session_until: 0,
            login_at: 0,
            sent_at: 0,
            repos: Vec::new(),
            repos_note: None,
            selected: None,
            branch: String::new(),
            commit,
            subject,
            approvers,
            target: if targets.len() == 1 { Some(0) } else { None },
            targets,
        });
        self.focus_edit(m, EditId::User);
        self.invalidate(m);
    }

    fn stack_close(&mut self) {
        // 요청을 보내는 중에는 닫지 않는다: 답을 받아야 어떻게 됐는지 알 수 있다.
        if self.stack_dlg.as_ref().is_none_or(|d| matches!(d.phase, StackPhase::LoggingIn | StackPhase::Sending)) {
            return;
        }
        let m = WinKind::Main;
        for id in [EditId::Password, EditId::Otp] {
            self.set_edit(m, id, "");
        }
        // 창을 닫을 때 세션을 끝낸다.
        if let Some(session) = self.stack_dlg.take().and_then(|mut d| d.session.take()) {
            net::end_session(self.net.clone(), session);
        }
        self.net.request_refresh();
        self.invalidate(m);
    }

    fn stack_error(&mut self, phase: StackPhase, e: impl Into<String>) {
        if let Some(d) = &mut self.stack_dlg {
            d.error = Some(e.into());
            d.phase = phase;
        }
        self.invalidate(WinKind::Main);
    }

    fn stack_submit(&mut self) {
        let Some(d) = &self.stack_dlg else { return };
        match d.phase {
            StackPhase::Login => self.stack_login(),
            StackPhase::Ready => self.stack_send(),
            StackPhase::LoggingIn | StackPhase::Loading | StackPhase::Sending | StackPhase::Waiting => {}
            _ => self.stack_close(),
        }
    }

    fn stack_login(&mut self) {
        let Some(d) = &self.stack_dlg else { return };
        let need_otp = d.need_otp;
        let m = WinKind::Main;
        let user = self.edit_text(m, EditId::User).trim().to_string();
        let password = Secret::new(self.edit_text(m, EditId::Password));
        let otp = self.edit_text(m, EditId::Otp).trim().to_string();
        if user.is_empty() || password.is_empty() {
            return self.stack_error(StackPhase::Login, "아이디와 비밀번호를 입력하세요.");
        }
        if need_otp && otp.is_empty() {
            return self.stack_error(StackPhase::Login, "OTP 코드를 입력하세요.");
        }
        if let Some(d) = &mut self.stack_dlg {
            d.error = None;
            d.phase = StackPhase::LoggingIn;
            d.login_at = now_unix();
        }
        // 코드는 한 번만 쓸 수 있다. 보낸 코드는 칸에서 지워 같은 코드를 다시 보내지 않게 한다.
        self.set_edit(m, EditId::Otp, "");
        net::login(self.net.clone(), user, password, need_otp.then_some(otp), false);
        self.invalidate(m);
    }

    fn on_session(&mut self, r: net::SessionResult) {
        let m = WinKind::Main;
        let Some(d) = &mut self.stack_dlg else {
            // 창이 이미 닫혔다. 받은 세션은 쓰지 않고 바로 끝낸다.
            if let net::SessionResult::Ok { session, .. } = r {
                net::end_session(self.net.clone(), session);
            }
            return;
        };
        match r {
            // 이 계정의 역할로 할 수 없는 일이면 보내지 않는다. 다른 계정으로 로그인할 수 있게 로그인 창에 둔다.
            net::SessionResult::Ok { session, account, role, can, .. }
                if !d.op.allowed(can)
                    || (matches!(d.op, net::StackOp::Approve | net::StackOp::Reject) && !signet::api::may_approve(d.approvers.as_deref(), account.as_deref(), role.as_deref())) =>
            {
                net::end_session(self.net.clone(), session);
                self.set_edit(m, EditId::Password, "");
                self.stack_error(StackPhase::Login, net::stack_error_text("forbidden"));
                self.focus_edit(m, EditId::User);
            }
            net::SessionResult::Ok { session, expires_in, .. } => {
                d.session = Some(session);
                d.session_until = now_unix() + expires_in as i64;
                d.error = None;
                d.need_otp = false;
                let (adding, pausing, since) = (d.op == net::StackOp::Add, d.op == net::StackOp::Pause, d.login_at - 2);
                d.phase = if adding { StackPhase::Loading } else { StackPhase::Ready };
                self.set_edit(m, EditId::Password, "");
                if adding {
                    // 로그인하면 서버가 저장소 목록을 새로 받아 온다. 그 목록이 올 때까지 기다린다.
                    net::fetch_repos(self.net.clone(), since);
                }
                if pausing {
                    self.focus_edit(m, EditId::StackReason);
                }
            }
            net::SessionResult::OtpRequired => {
                d.need_otp = true;
                d.error = None;
                d.phase = StackPhase::Login;
                self.focus_edit(m, EditId::Otp);
            }
            net::SessionResult::Rejected(code) => {
                self.stack_error(StackPhase::Login, net::stack_error_text(&code));
                self.focus_edit(m, if code == "otp_invalid" { EditId::Otp } else { EditId::Password });
            }
            net::SessionResult::Failed(e) => self.stack_error(StackPhase::Login, format!("로그인하지 못했습니다. {e}")),
        }
        self.invalidate(m);
    }

    fn on_repos(&mut self, r: Result<Box<RepoList>, String>) {
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Loading {
            return;
        }
        d.selected = None;
        d.phase = StackPhase::Ready;
        match r {
            Ok(list) => {
                d.repos_note = match list.error.as_deref() {
                    None => None,
                    Some("not_ready") => Some("서버가 아직 저장소 목록을 받아 오지 못했습니다. 잠시 후 다시 열어 보세요.".into()),
                    Some(_) => Some("GitHub에서 목록을 새로 받지 못했습니다. 전에 받은 목록입니다.".into()),
                };
                d.repos = list.repos;
            }
            Err(e) => {
                d.repos = Vec::new();
                d.repos_note = Some(format!("저장소 목록을 받지 못했습니다. {e}"));
            }
        }
        self.invalidate(WinKind::Main);
    }

    /// 스택 이름 칸을 지금 고른 저장소·브랜치의 기본값으로 채운다.
    fn stack_fill_name(&mut self) {
        let Some(d) = &self.stack_dlg else { return };
        let Some(repo) = d.picked() else { return };
        let branch = if repo.branches.is_some() { d.branch.clone() } else { repo.default_branch.clone().unwrap_or_else(|| "main".into()) };
        let name = settings::default_stack_name(&repo.name, &branch, !repo.stacks.is_empty());
        self.set_edit(WinKind::Main, EditId::StackName, &name);
    }

    fn stack_pick_repo(&mut self, i: usize) {
        let m = WinKind::Main;
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Ready || d.op != net::StackOp::Add || d.selected == Some(i) {
            return;
        }
        let Some(repo) = d.repos.get(i) else { return };
        d.selected = Some(i);
        d.error = None;
        // 아직 등록되지 않은 첫 브랜치를 고른다 (기본 브랜치가 맨 앞이다).
        let known = repo.branches.clone();
        let default = repo.default_branch.clone().unwrap_or_else(|| "main".into());
        d.branch = match &known {
            Some(list) => list.iter().find(|b| taken_by(repo, b).is_none()).or(list.first()).cloned().unwrap_or_default(),
            None => String::new(),
        };
        if known.is_none() {
            // 서버가 이 저장소의 브랜치를 읽지 못한다: 기본 브랜치를 채우고 직접 입력도 받는다.
            self.set_edit(m, EditId::StackBranch, &default);
        }
        self.stack_fill_name();
        self.invalidate(m);
    }

    fn stack_pick_target(&mut self, i: usize) {
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Ready || d.op != net::StackOp::Rollback || i >= d.targets.len() {
            return;
        }
        d.target = Some(i);
        d.error = None;
        self.invalidate(WinKind::Main);
    }

    fn stack_pick_branch(&mut self, branch: String) {
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Ready || d.picked().is_none_or(|r| taken_by(r, &branch).is_some()) {
            return;
        }
        d.branch = branch;
        d.error = None;
        self.stack_fill_name();
        self.invalidate(WinKind::Main);
    }

    fn stack_send(&mut self) {
        let m = WinKind::Main;
        let Some(d) = &self.stack_dlg else { return };
        let op = d.op;
        // 세션은 10분이다. 지났으면 보내지 않고 다시 로그인하게 한다.
        let Some(session) = d.session.as_ref().filter(|_| now_unix() < d.session_until).map(|s| s.duplicate()) else {
            return self.stack_relogin();
        };
        let mut args = net::StackArgs::default();
        match op {
            net::StackOp::Pause => {
                let reason: String = self.edit_text(m, EditId::StackReason).trim().chars().filter(|c| !c.is_control()).take(200).collect();
                args.reason = Some(reason).filter(|r| !r.is_empty());
            }
            net::StackOp::Approve | net::StackOp::Reject => args.commit = Some(d.commit.clone()),
            net::StackOp::Rollback => {
                let Some(t) = d.target.and_then(|i| d.targets.get(i)) else {
                    return self.stack_error(StackPhase::Ready, "되돌릴 배포본을 고르세요.");
                };
                args.commit = Some(t.commit.clone());
            }
            _ => {}
        }
        let (name, repo, branch) = if op == net::StackOp::Add {
            let Some(r) = d.picked() else {
                return self.stack_error(StackPhase::Ready, "저장소를 고르세요.");
            };
            let branch = if r.branches.is_some() { d.branch.clone() } else { self.edit_text(m, EditId::StackBranch).trim().to_string() };
            let name = self.edit_text(m, EditId::StackName).trim().to_string();
            if !settings::valid_repo(&r.full_name) {
                return self.stack_error(StackPhase::Ready, net::stack_error_text("invalid_repo"));
            }
            if !settings::valid_branch(&branch) {
                return self.stack_error(StackPhase::Ready, "브랜치를 고르거나 입력하세요.");
            }
            if let Some(stack) = taken_by(r, &branch) {
                return self.stack_error(StackPhase::Ready, format!("이 브랜치는 이미 {stack} 스택으로 등록돼 있습니다."));
            }
            if !settings::valid_stack_name(&name) {
                return self.stack_error(StackPhase::Ready, net::stack_error_text("invalid_name"));
            }
            (name, Some(r.full_name.clone()), Some(branch))
        } else {
            (d.name.clone(), None, None)
        };
        if let Some(d) = &mut self.stack_dlg {
            d.name = name.clone();
            if let Some(r) = &repo {
                d.repo = r.clone();
            }
            d.error = None;
            d.phase = StackPhase::Sending;
        }
        args.repo = repo;
        args.branch = branch;
        net::stack_request(self.net.clone(), op, session, name, args);
        self.invalidate(m);
    }

    /// 세션이 없거나 만료됐다: 로그인 창으로 돌아간다.
    fn stack_relogin(&mut self) {
        let m = WinKind::Main;
        if let Some(d) = &mut self.stack_dlg {
            d.session = None;
            d.need_otp = false;
        }
        self.set_edit(m, EditId::Password, "");
        self.set_edit(m, EditId::Otp, "");
        self.stack_error(StackPhase::Login, net::stack_error_text("session_required"));
        self.focus_edit(m, EditId::Password);
    }

    fn on_stack_request(&mut self, r: net::StackResult) {
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Sending {
            return;
        }
        match r {
            net::StackResult::Accepted => {
                // 접수일 뿐이다. 등록·제외의 결과는 사건으로 확인한다.
                d.sent_at = now_unix();
                d.phase = if d.op.has_result() { StackPhase::Waiting } else { StackPhase::Requested };
                self.net.request_refresh();
            }
            net::StackResult::Rejected(code) if code == "session_required" => self.stack_relogin(),
            net::StackResult::Rejected(code) => self.stack_error(StackPhase::Ready, net::stack_error_text(&code)),
            net::StackResult::Failed(e) => self.stack_error(StackPhase::Ready, format!("요청하지 못했습니다. {e}")),
        }
        self.invalidate(WinKind::Main);
    }

    /// 새로 온 사건 중에 기다리던 스택 요청의 결과가 있는지 본다.
    fn stack_result(&mut self, events: &[Event]) {
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Waiting {
            return;
        }
        for e in events {
            let mine = e.extra_str("stack") == Some(d.name.as_str());
            match e.kind.as_str() {
                "stack_added" if mine && d.op == net::StackOp::Add => {
                    let deploy_key = e.extra_str("deploy_key").filter(|k| !k.trim().is_empty()).map(str::to_string);
                    d.phase = StackPhase::Added { title: e.title.clone(), deploy_key };
                }
                "stack_removed" if mine && d.op == net::StackOp::Remove => d.phase = StackPhase::Removed,
                kind if mine && done_event(d.op) == Some(kind) => d.phase = StackPhase::Done { title: e.title.clone() },
                // 거부 사건에는 스택 이름이 없다. 기다리는 동안 온 것을 이 요청의 답으로 보고, 사유는 서버가 준 대로 보여 준다.
                "stack_rejected" | "approval_rejected" | "rollback_rejected" => {
                    d.error = Some(if e.detail.is_empty() { e.title.clone() } else { e.detail.clone() });
                    d.phase = StackPhase::Ready;
                }
                _ => continue,
            }
            break;
        }
    }

    // ── git 연동 ──

    pub fn refresh_git(&mut self) {
        self.deps_checked_at = now_unix();
        std::thread::spawn(move || {
            // 먼저 프로그램을 확인한다. 막 설치한 git 이 PATH 에 없으면 여기서 경로를 잡는다.
            post(Msg::Deps(deps::check()));
            let available = git::available();
            let state = GitState {
                loaded: true,
                available,
                global_program: git::config_get("gpg.ssh.program"),
                format: git::config_get("gpg.format"),
                signing_key: git::config_get("user.signingkey"),
                commit_sign: git::config_get("commit.gpgsign"),
                tag_sign: git::config_get("tag.gpgsign"),
            };
            post(Msg::Git(state));
        });
    }

    /// 빠진 프로그램을 설치한다. 설치는 사용자가 보는 창에서 하고(진행·동의 질문을 직접 본다), 끝나면 tick 이 알아서 다시 확인한다.
    fn install_dep(&mut self, dep: deps::Dep) {
        use std::os::windows::process::CommandExt;
        const CREATE_NEW_CONSOLE: u32 = 0x0000_0010;
        let Some(d) = &self.deps else { return };
        match dep {
            deps::Dep::Git if d.winget => {
                let r = std::process::Command::new("cmd.exe")
                    .args(["/k", "winget", "install", "--id", "Git.Git", "-e", "--source", "winget"])
                    .creation_flags(CREATE_NEW_CONSOLE)
                    .spawn();
                match r {
                    Ok(_) => self.toast("새 창에서 git을 설치합니다. 끝나면 알아서 다시 확인합니다"),
                    Err(_) => {
                        self.deferred.push(Deferred::Open(deps::GIT_DOWNLOAD.into()));
                        self.toast("winget을 실행하지 못해 git 내려받기 페이지를 엽니다");
                    }
                }
            }
            deps::Dep::Git => {
                self.deferred.push(Deferred::Open(deps::GIT_DOWNLOAD.into()));
                self.toast("git 내려받기 페이지를 엽니다");
            }
            deps::Dep::OpenSsh if d.ssh.health == deps::Health::Missing => {
                // Windows 기능이라 관리자 권한이 있어야 켤 수 있다. UAC 창이 뜬다.
                let cmd = format!("-NoProfile -NoExit -Command \"Add-WindowsCapability -Online -Name {}\"", deps::OPENSSH_CAPABILITY);
                self.deferred.push(Deferred::RunAs("powershell.exe".into(), cmd));
                self.toast("관리자 권한으로 OpenSSH 클라이언트를 켭니다");
            }
            deps::Dep::OpenSsh => {
                // 옛 판(Windows 10 의 7.7)은 Windows 기능으로 올릴 수 없다. Win32-OpenSSH 를 받아 Program Files 에 깐다.
                self.deferred.push(Deferred::Open(deps::OPENSSH_DOWNLOAD.into()));
                self.toast("OpenSSH 내려받기 페이지를 엽니다 (OpenSSH-Win64.msi)");
            }
        }
    }

    fn reg_status(current: &Option<String>, registered: bool) -> RegStatus {
        let ours = paths::normalize(&paths::to_git_path(&paths::relay_exe()));
        match current {
            Some(v) if paths::normalize(v) == ours => RegStatus::Registered,
            other if registered => RegStatus::Displaced(other.clone()),
            other => RegStatus::NotRegistered(other.clone()),
        }
    }

    pub fn global_reg(&self) -> RegStatus {
        Self::reg_status(&self.git.global_program, self.settings.git.global.is_some())
    }

    /// `gpg.ssh.program` 에 중계 프로그램을 등록한다. 이전 값을 돌려준다.
    fn register() -> Result<Registration, String> {
        let program = paths::to_git_path(&paths::relay_exe());
        if !paths::relay_exe().exists() {
            return Err("signet-sign.exe를 찾지 못했습니다. signet.exe와 같은 폴더에 있어야 합니다.".into());
        }
        let current = git::config_get("gpg.ssh.program");
        let previous = current.filter(|v| paths::normalize(v) != paths::normalize(&program));
        git::config_set("gpg.ssh.program", &program)?;
        Ok(Registration { previous, program })
    }

    /// 등록을 해제하고 이전 값으로 되돌린다. 다른 프로그램이 값을 바꿔 놓았으면 건드리지 않는다.
    fn unregister(reg_program: &str, previous: &Option<String>) -> Result<(), String> {
        let current = git::config_get("gpg.ssh.program");
        let ours_now = paths::normalize(&paths::to_git_path(&paths::relay_exe()));
        let is_ours = current.as_deref().is_some_and(|v| {
            let n = paths::normalize(v);
            n == ours_now || n == paths::normalize(reg_program)
        });
        if !is_ours {
            return Ok(());
        }
        match previous {
            Some(p) => git::config_set("gpg.ssh.program", p),
            None => git::config_unset("gpg.ssh.program"),
        }
    }

    fn git_global(&mut self, on: bool) -> Result<(), String> {
        if on {
            let mut reg = Self::register()?;
            // 다시 등록하는 경우에는 처음에 저장해 둔 이전 값을 지킨다.
            if let Some(old) = &self.settings.git.global {
                if reg.previous.is_none() || self.global_reg() != RegStatus::Registered {
                    reg.previous = old.previous.clone().or(reg.previous);
                }
            }
            self.settings.git.global = Some(reg);
        } else {
            let reg = self.settings.git.global.clone().unwrap_or_else(|| Registration { previous: None, program: paths::to_git_path(&paths::relay_exe()) });
            Self::unregister(&reg.program, &reg.previous)?;
            self.settings.git.global = None;
        }
        self.settings.save();
        self.refresh_git();
        Ok(())
    }

    fn git_apply_signing(&mut self) -> Result<(), String> {
        let key = paths::to_git_path(std::path::Path::new(&sshkey::pub_path(&self.settings.key_path)));
        if self.settings.key_path.is_empty() {
            return Err("먼저 서명 키를 설정하세요".into());
        }
        git::config_set("gpg.format", "ssh")?;
        git::config_set("user.signingkey", &key)?;
        git::config_set("commit.gpgsign", "true")?;
        git::config_set("tag.gpgsign", "true")?;
        self.refresh_git();
        Ok(())
    }

    /// 커밋·태그 자동 서명만 끈다. `gpg.format`·`user.signingkey` 는 남겨 `git commit -S` 로 한 번씩 서명할 수 있고,
    /// "켜기"로 바로 되돌린다.
    fn git_disable_signing(&mut self) -> Result<(), String> {
        git::config_unset("commit.gpgsign")?;
        git::config_unset("tag.gpgsign")?;
        self.refresh_git();
        Ok(())
    }

    /// 앱이 적용한 서명 설정(`gpg.format`·`user.signingkey`·`commit.gpgsign`·`tag.gpgsign`)을 지운다.
    /// 다른 키를 가리키는 설정은 이 앱이 한 것이 아니므로 건드리지 않는다.
    fn git_remove_signing(&mut self) -> Result<(), String> {
        if self.signing_state() == SigningState::None {
            return Err("이 키로 적용된 git 서명 설정이 없습니다".into());
        }
        for key in ["commit.gpgsign", "tag.gpgsign", "user.signingkey", "gpg.format"] {
            git::config_unset(key)?;
        }
        self.refresh_git();
        Ok(())
    }

    /// git 서명 설정이 이 앱의 키를 가리키는지, 자동 서명이 켜져 있는지.
    pub fn signing_state(&self) -> SigningState {
        let g = &self.git;
        let ours = !self.settings.key_path.is_empty()
            && g.format.as_deref() == Some("ssh")
            && g.signing_key.as_deref().is_some_and(|k| sshkey::same_key(k, &self.settings.key_path));
        match (ours, g.commit_sign.as_deref() == Some("true")) {
            (true, true) => SigningState::On,
            (true, false) => SigningState::Off,
            (false, _) => SigningState::None,
        }
    }

    // ── 경고 ──

    pub fn issues(&self) -> Vec<Issue> {
        let mut v = Vec::new();
        let mut add = |tone, text: String, nav| v.push(Issue { tone, text, nav });
        if self.settings.key_path.is_empty() {
            add(Tone::Danger, "서명 키가 없습니다.".into(), Some(View::Keys));
        } else if let Some(e) = &self.key_error {
            add(Tone::Danger, format!("서명 키를 읽지 못했습니다: {e}"), Some(View::Keys));
        } else if self.key_no_passphrase {
            add(Tone::Warn, "서명 키에 암호가 없습니다. 잠가도 키가 보호되지 않습니다.".into(), Some(View::Keys));
        }
        match &self.conn {
            Conn::NoToken => add(Tone::Warn, "서버에 등록하지 않아 배포 상태와 알림을 받지 못합니다.".into(), Some(View::Keys)),
            Conn::Unauthorized if self.declined => {
                add(Tone::Danger, "이 PC의 서명 키 등록 요청이 거부되었습니다. 필요하면 다시 등록하세요.".into(), Some(View::Keys))
            }
            Conn::Unauthorized if self.net.awaiting_approval.load(std::sync::atomic::Ordering::SeqCst) => {
                add(Tone::Warn, "이 PC의 서명 키가 관리자 승인을 기다리고 있습니다.".into(), Some(View::Keys))
            }
            Conn::Unauthorized => add(Tone::Danger, "토큰 확인 필요. 서버에 다시 등록하세요.".into(), Some(View::Keys)),
            Conn::Offline(m) => add(Tone::Warn, format!("서버에 연결할 수 없습니다. {m}"), None),
            _ => {}
        }
        if let Some(age) = self.stale_secs() {
            add(Tone::Warn, format!("서버 정보가 {}분 전 것입니다.", age / 60), None);
        }
        if self.key_registered() == Some(false) {
            add(Tone::Warn, "이 PC의 키가 서버에 등록돼 있지 않습니다.".into(), Some(View::Keys));
        }
        // 다른 PC 의 키가 승인을 기다린다 (admin 이 관리 화면에서 승인한다).
        let mine = self.key.as_ref().map(|k| k.fingerprint.as_str());
        let others = self.pending_signers.iter().filter(|p| Some(p.fingerprint.as_str()) != mine).count();
        if others > 0 {
            add(Tone::Warn, format!("서명 키 {others}개가 관리자 승인을 기다립니다."), Some(View::Manage));
        }
        // 관리 화면에 로그인한 계정에 OTP 가 없으면 켜라고 이끈다. 관리자 계정은 더 눈에 띄게.
        if let Some(me) = self.manage.me.as_ref().filter(|m| !m.otp_set) {
            let tone = if me.is_admin() { Tone::Danger } else { Tone::Warn };
            add(tone, "로그인한 계정에 OTP가 꺼져 있습니다. 관리 화면에서 OTP를 켜세요.".into(), Some(View::Manage));
        }
        if let Some(d) = &self.deps {
            for (dep, name) in [(deps::Dep::OpenSsh, "OpenSSH"), (deps::Dep::Git, "git")] {
                let tool = d.tool(dep);
                let min = match dep {
                    deps::Dep::Git => deps::GIT_MIN,
                    deps::Dep::OpenSsh => deps::SSH_MIN,
                };
                match tool.health {
                    deps::Health::Missing => add(Tone::Danger, format!("{name}이(가) 설치돼 있지 않아 서명할 수 없습니다. 설정에서 설치하세요."), Some(View::Settings)),
                    deps::Health::TooOld => add(
                        Tone::Danger,
                        format!("{name} {}은(는) 너무 낮은 판입니다. {}.{} 이상이 있어야 서명할 수 있습니다.", tool.version.as_deref().unwrap_or(""), min.0, min.1),
                        Some(View::Settings),
                    ),
                    deps::Health::Ok => {}
                }
            }
        }
        if self.git.loaded {
            if !self.git.available {
                if self.deps.as_ref().is_some_and(|d| d.git.ok()) {
                    add(Tone::Danger, "git을 실행하지 못했습니다. PATH를 확인하세요.".into(), Some(View::Settings));
                }
            } else {
                match self.global_reg() {
                    RegStatus::Displaced(_) => add(Tone::Warn, "gpg.ssh.program 등록이 해제됐습니다. 다른 프로그램이 값을 바꿨습니다.".into(), Some(View::Settings)),
                    RegStatus::NotRegistered(_) => add(Tone::Warn, "git에 등록돼 있지 않아 서명할 때 Signet을 거치지 않습니다.".into(), Some(View::Settings)),
                    _ => {}
                }
            }
        }
        if let Some(st) = &self.status {
            for s in &st.stacks {
                if s.signature.status == SigStatus::Untrusted {
                    // 서명은 유효하지만 이 스택에 허락되지 않은 서명자면 서버가 까닭을 적어 준다 (v0.10).
                    match &s.signature.note {
                        Some(note) => add(Tone::Danger, format!("{}: {note}{}", s.name, s.signature.principal.as_deref().map(|p| format!(" ({p})")).unwrap_or_default()), Some(View::Stacks)),
                        None => add(Tone::Danger, format!("{}: 마지막 커밋이 허용되지 않은 키로 서명됐습니다.", s.name), Some(View::Stacks)),
                    }
                }
                match self.unknown_tip(s) {
                    Some(true) => add(Tone::Danger, format!("{}: 내 키로 서명됐는데 이 PC의 서명 기록에 없습니다.", s.name), Some(View::Stacks)),
                    Some(false) => add(Tone::Warn, format!("{}: 마지막 커밋이 이 PC의 서명 기록에 없습니다.", s.name), Some(View::Stacks)),
                    None => {}
                }
                // 마지막 커밋에 대한 서버의 판정 (v0.4). 사유는 서버가 준 문자열을 그대로 붙인다.
                let why = s.last_deploy.as_ref().and_then(|d| d.reason.clone().or_else(|| d.failed_step.clone())).map(|r| format!(" ({r})")).unwrap_or_default();
                match s.state {
                    StackState::Failed => add(Tone::Danger, format!("{}: 배포에 실패했습니다{why}.", s.name), Some(View::Stacks)),
                    StackState::Rejected => add(Tone::Danger, format!("{}: 배포가 거부됐습니다{why}.", s.name), Some(View::Stacks)),
                    StackState::Skipped => add(Tone::Warn, format!("{}: 배포를 건너뛰었습니다{why}.", s.name), Some(View::Stacks)),
                    StackState::WaitingRepo => add(Tone::Warn, format!("{}: 서버가 저장소를 아직 읽지 못했습니다. 배포 키를 GitHub에 등록하세요.", s.name), Some(View::Stacks)),
                    StackState::WaitingApproval => add(Tone::Warn, format!("{}: 승인 대기", s.name), Some(View::Stacks)),
                    StackState::Paused => add(Tone::Warn, format!("{}: 배포 일시정지", s.name), Some(View::Stacks)),
                    _ => {}
                }
            }
            if let Some(g) = &st.github {
                if matches!(g.token.as_deref(), Some("rejected" | "invalid")) {
                    add(Tone::Danger, "서버의 GitHub 토큰이 거부됩니다 (만료·폐기). 관리 화면에서 토큰을 바꾸세요.".into(), Some(View::Manage));
                }
                if let Some(x) = g.excess.as_ref().filter(|x| !x.is_empty()) {
                    add(Tone::Warn, format!("서버의 GitHub 토큰에 필요 없는 권한이 있습니다 ({}). 읽기 전용 토큰으로 바꾸세요.", x.join(", ")), Some(View::Manage));
                }
            }
            if let Some(c) = &st.containers {
                if !c.unhealthy.is_empty() {
                    add(Tone::Warn, format!("비정상 컨테이너: {}", c.unhealthy.join(", ")), None);
                }
            }
            if let Some(h) = &st.host {
                for d in &h.disk {
                    if let Some(p) = d.used_pct.filter(|p| *p >= 90.0) {
                        add(Tone::Warn, format!("디스크 {} 사용량이 {}%입니다.", d.mount, p.round()), None);
                    }
                }
                if h.ups.as_ref().is_some_and(|u| u.status == signet::api::UpsStatus::OnBattery) {
                    add(Tone::Danger, "정전: 서버가 UPS 배터리로 동작 중입니다.".into(), None);
                }
                if let Some(n) = h.updates.as_ref().and_then(|u| u.security).filter(|n| *n > 0) {
                    add(Tone::Warn, format!("서버에 보안 업데이트가 {n}건 있습니다."), None);
                }
                if h.reboot_required {
                    add(Tone::Neutral, "서버를 재부팅해야 업데이트가 적용됩니다.".into(), None);
                }
                if let Some(t) = h.cert_expires_at.as_deref().and_then(util::parse_utc) {
                    let days = (t - now_unix()) / 86400;
                    if days < 14 {
                        add(Tone::Warn, format!("인증서가 {days}일 뒤 만료됩니다."), None);
                    }
                }
            }
            for (name, b) in &st.backups {
                if b.last_result == signet::api::BackupResult::Stale {
                    add(Tone::Warn, format!("백업 {name}: 26시간 넘게 새 백업이 없습니다."), None);
                }
            }
        }
        let crit = self.unread_critical();
        if crit > 0 {
            add(Tone::Danger, format!("확인하지 않은 긴급 알림이 {crit}건 있습니다."), Some(View::Events));
        }
        v
    }

    // ── 첫 실행 안내 ──

    pub(crate) fn new_onboard(&self, step: ObStep, single: bool) -> Onboard {
        let default_key = paths::ssh_dir().join("git_signing");
        let existing = if !self.settings.key_path.is_empty() {
            self.settings.key_path.clone()
        } else if default_key.exists() {
            default_key.to_string_lossy().to_string()
        } else {
            String::new()
        };
        Onboard {
            step,
            single,
            use_new: existing.is_empty(),
            existing_path: existing,
            new_path: default_key.to_string_lossy().to_string(),
            busy: false,
            error: None,
            need_otp: false,
            phase: EnrollPhase::Idle,
            checked_name: None,
            conflict_name: None,
            replaces: false,
            git_signing: true,
            ask_server: self.settings.server_url.is_empty(),
        }
    }

    fn open_onboard(&mut self, step: ObStep) {
        self.onboard = Some(self.new_onboard(step, true));
        self.enter_step(step);
    }

    /// 단계에 들어갈 때 입력 칸을 채운다.
    fn enter_step(&mut self, step: ObStep) {
        let m = WinKind::Main;
        match step {
            ObStep::Key => {
                self.set_edit(m, EditId::NewPass, "");
                self.set_edit(m, EditId::NewPass2, "");
            }
            ObStep::Enroll => {
                let name = if self.settings.device_name.is_empty() { default_device_name() } else { self.settings.device_name.clone() };
                self.set_edit(m, EditId::Device, &name);
                self.set_edit(m, EditId::Password, "");
                self.set_edit(m, EditId::Otp, "");
                let ask = self.onboard.as_ref().is_some_and(|o| o.ask_server);
                self.focus_edit(m, if ask { EditId::ServerUrl } else { EditId::User });
            }
            ObStep::Git => {}
        }
        self.invalidate(m);
    }

    /// 다음 단계로. 한 단계만 연 경우에는 닫는다.
    fn ob_advance(&mut self) {
        let Some(ob) = &mut self.onboard else { return };
        ob.error = None;
        ob.busy = false;
        if ob.single {
            return self.ob_close();
        }
        let next = match ob.step {
            ObStep::Key => Some(ObStep::Enroll),
            ObStep::Enroll => Some(ObStep::Git),
            ObStep::Git => None,
        };
        match next {
            Some(s) => {
                ob.step = s;
                self.enter_step(s);
            }
            None => self.ob_close(),
        }
    }

    fn ob_close(&mut self) {
        let m = WinKind::Main;
        // 비밀번호·OTP·암호를 입력 칸에 남기지 않는다.
        for id in [EditId::NewPass, EditId::NewPass2, EditId::Password, EditId::Otp] {
            self.set_edit(m, id, "");
        }
        // 입력받은 서버 주소로 등록까지 가지 못했으면 주소를 남기지 않는다. 다음에 다시 묻는다.
        if self.onboard.as_ref().is_some_and(|o| o.ask_server) && !self.net.has_token() {
            self.settings.server_url.clear();
            self.net.set_base("");
        }
        self.onboard = None;
        self.settings.onboarded = true;
        self.settings.save();
        self.net.request_refresh();
        self.invalidate(m);
    }

    fn ob_set_error(&mut self, e: impl Into<String>) {
        if let Some(ob) = &mut self.onboard {
            ob.error = Some(e.into());
            ob.busy = false;
        }
        self.invalidate(WinKind::Main);
    }

    fn adopt_key(&mut self, path: String) {
        match sshkey::key_info(&path) {
            Err(e) => self.ob_set_error(e),
            Ok(info) if !sshkey::accepted_type(&info.key_type) => {
                self.ob_set_error(format!("서버에는 ed25519 키만 등록할 수 있습니다. 이 키는 {}입니다.", info.key_type))
            }
            Ok(_) => {
                let private = sshkey::priv_path(&path);
                if !std::path::Path::new(&private).exists() {
                    return self.ob_set_error("개인 키 파일을 찾지 못했습니다. 공개 키(.pub)와 같은 폴더에 있어야 합니다.");
                }
                if !sshkey::same_key(&private, &self.settings.key_path) {
                    // 키가 바뀌면 보관하던 암호는 쓸 수 없다.
                    self.vault.lock();
                }
                self.settings.key_path = private;
                self.settings.save();
                self.load_key();
                self.update_tray();
                self.ob_advance();
            }
        }
    }

    fn ob_key_next(&mut self) {
        let Some(ob) = &mut self.onboard else { return };
        if ob.busy {
            return;
        }
        ob.error = None;
        if !ob.use_new {
            let path = ob.existing_path.clone();
            if path.is_empty() {
                return self.ob_set_error("키 파일을 고르세요.");
            }
            return self.adopt_key(path);
        }
        let new_path = ob.new_path.clone();
        let p1 = Secret::new(self.edit_text(WinKind::Main, EditId::NewPass));
        let p2 = Secret::new(self.edit_text(WinKind::Main, EditId::NewPass2));
        if p1.is_empty() {
            return self.ob_set_error("키 암호를 입력하세요. 암호 없는 키는 만들 수 없습니다.");
        }
        if p1.expose().chars().count() < 8 {
            return self.ob_set_error("암호는 8자 이상이어야 합니다.");
        }
        if p1.expose() != p2.expose() {
            return self.ob_set_error("암호가 서로 다릅니다.");
        }
        if std::path::Path::new(&new_path).exists() {
            return self.ob_set_error("같은 이름의 키 파일이 이미 있습니다. '기존 키 사용'을 선택하세요.");
        }
        if let Some(ob) = &mut self.onboard {
            ob.busy = true;
        }
        signing::run_keygen(new_path, "git-signing".into(), p1, self.vault.clone());
        self.invalidate(WinKind::Main);
    }

    fn ob_enroll(&mut self) {
        let Some(ob) = &self.onboard else { return };
        if ob.busy {
            return;
        }
        if matches!(ob.phase, EnrollPhase::Done { .. } | EnrollPhase::Pending) {
            return self.ob_advance();
        }
        let need_otp = ob.need_otp;
        let ask_server = ob.ask_server;
        let m = WinKind::Main;
        if ask_server {
            // 계정 정보가 가는 곳이라 https 주소만 받는다.
            let url = self.edit_text(m, EditId::ServerUrl).trim().trim_end_matches('/').to_string();
            if !settings::valid_server_url(&url) {
                return self.ob_set_error("서버 주소는 https:// 로 시작하고 /ops/v1 로 끝나야 합니다.");
            }
            if url != self.settings.server_url {
                self.settings.server_url = url;
                self.net.set_base(&self.settings.server_url);
            }
        }
        let name = self.edit_text(m, EditId::Device).trim().to_string();
        let user = self.edit_text(m, EditId::User).trim().to_string();
        let password = Secret::new(self.edit_text(m, EditId::Password));
        let otp = self.edit_text(m, EditId::Otp).trim().to_string();
        let Some(key) = self.key.clone() else {
            return self.ob_set_error("서명 키를 읽는 중입니다. 잠시 후 다시 시도하세요.");
        };
        if !settings::valid_device_name(&name) {
            return self.ob_set_error("기기 이름은 영문, 숫자, . _ - 만 쓸 수 있습니다 (32자 이내, 첫 글자는 영문이나 숫자).");
        }
        if user.is_empty() || password.is_empty() {
            return self.ob_set_error("아이디와 비밀번호를 입력하세요.");
        }
        if need_otp && otp.is_empty() {
            return self.ob_set_error("OTP 코드를 입력하세요.");
        }
        let Some(ob) = &mut self.onboard else { return };
        // 같은 이름이 쓰인다고 알린 뒤 그 이름 그대로 다시 누르면 덮어쓰기로 정한 것이다.
        if ob.phase == EnrollPhase::ConfirmReplace && ob.conflict_name.as_deref() == Some(name.as_str()) {
            ob.checked_name = Some(name.clone());
        }
        ob.busy = true;
        ob.error = None;
        if ob.checked_name.as_deref() != Some(name.as_str()) {
            // 등록하기 전에 이름이 쓰이는지 먼저 묻는다 (명세 5.1). OTP 는 등록에 써야 하므로 보내지 않는다.
            ob.phase = EnrollPhase::Checking;
            ob.conflict_name = None;
            net::check_name(self.net.clone(), user, password, key.public_line, name);
        } else {
            ob.phase = EnrollPhase::Sending;
            net::enroll(self.net.clone(), user, password, need_otp.then_some(otp), key.public_line, name);
        }
        self.invalidate(m);
    }

    fn on_name_check(&mut self, name: String, result: net::NameCheckResult) {
        let m = WinKind::Main;
        let Some(ob) = self.onboard.as_mut().filter(|o| o.phase == EnrollPhase::Checking) else { return };
        ob.busy = false;
        ob.phase = EnrollPhase::Idle;
        match result {
            net::NameCheckResult::Free | net::NameCheckResult::OldServer => {
                ob.checked_name = Some(name);
                // 입력 칸을 다시 읽어 그대로 등록한다. 그사이 이름을 바꿨으면 다시 묻는다.
                self.ob_enroll();
            }
            net::NameCheckResult::InUse => {
                ob.conflict_name = Some(name);
                ob.phase = EnrollPhase::ConfirmReplace;
            }
            net::NameCheckResult::Rejected(code) => self.ob_set_error(net::enroll_error_text(&code)),
            net::NameCheckResult::Failed(msg) => self.ob_set_error(msg),
        }
        self.invalidate(m);
    }

    /// 같은 이름의 기기가 있을 때 이름을 바꾸게 한다. 등록을 마친 뒤라면 다른 이름으로 다시 등록한다.
    fn ob_rename(&mut self) {
        let m = WinKind::Main;
        let Some(ob) = self.onboard.as_mut().filter(|o| !o.busy) else { return };
        let again = matches!(ob.phase, EnrollPhase::Done { .. } | EnrollPhase::Pending);
        ob.phase = EnrollPhase::Idle;
        ob.error = None;
        ob.checked_name = None;
        ob.conflict_name = None;
        ob.replaces = false;
        if again {
            // 등록할 때 쓴 OTP 코드는 다시 쓸 수 없고, 비밀번호는 이미 지웠다.
            self.set_edit(m, EditId::Password, "");
            self.set_edit(m, EditId::Otp, "");
        }
        self.focus_edit(m, EditId::Device);
        self.invalidate(m);
    }

    fn on_enroll(&mut self, r: EnrollResult) {
        let m = WinKind::Main;
        match r {
            EnrollResult::Accepted { name, replaces } => {
                self.settings.device_name = name;
                self.settings.save();
                self.conn = Conn::Connecting;
                self.declined = false;
                self.set_edit(m, EditId::Password, "");
                self.set_edit(m, EditId::Otp, "");
                if let Some(ob) = &mut self.onboard {
                    ob.phase = EnrollPhase::Waiting;
                    ob.replaces = replaces;
                }
            }
            EnrollResult::OtpRequired => {
                if let Some(ob) = &mut self.onboard {
                    ob.need_otp = true;
                    ob.busy = false;
                    ob.phase = EnrollPhase::Idle;
                    ob.error = None;
                }
                self.focus_edit(m, EditId::Otp);
            }
            EnrollResult::Rejected(code) => {
                if code == "otp_invalid" {
                    self.set_edit(m, EditId::Otp, "");
                }
                if let Some(ob) = &mut self.onboard {
                    ob.phase = EnrollPhase::Idle;
                    // OTP 만 틀렸으면 이름은 다시 묻지 않는다. 그 밖의 거절은 처음부터 다시.
                    if code != "otp_invalid" && code != "otp_locked" {
                        ob.checked_name = None;
                    }
                }
                self.ob_set_error(net::enroll_error_text(&code));
            }
            EnrollResult::Failed(msg) => {
                if let Some(ob) = &mut self.onboard {
                    ob.phase = EnrollPhase::Idle;
                }
                self.ob_set_error(msg);
            }
        }
        self.invalidate(m);
    }

    fn ob_git_register(&mut self) {
        let Some(ob) = &self.onboard else { return };
        let signing_too = ob.git_signing;
        if let Err(e) = self.git_global(true) {
            return self.ob_set_error(e);
        }
        if signing_too {
            if let Err(e) = self.git_apply_signing() {
                return self.ob_set_error(e);
            }
        }
        self.ob_advance();
    }

    // ── 동작 ──

    pub fn toast(&mut self, s: &str) {
        self.toast = Some(s.to_string());
        if let Some(h) = self.hwnd(WinKind::Main) {
            win::start_toast_timer(h);
        }
        self.invalidate(WinKind::Main);
    }

    pub fn clear_toast(&mut self) {
        self.toast = None;
        self.invalidate(WinKind::Main);
    }

    fn navigate(&mut self, v: View) {
        // 관리 화면을 떠나면 관리 세션을 끝낸다 (메모리에만 두고 오래 들고 있지 않는다).
        if self.view == View::Manage && v != View::Manage && self.manage.logged_in() {
            self.manage_logout(None);
        }
        self.view = v;
        self.deploy_log = None;
        self.scroll.clear();
        match v {
            View::Events => self.mark_events_seen(),
            View::Settings => {
                self.refresh_git();
            }
            View::Manage => self.manage_enter(),
            _ => {}
        }
        self.invalidate(WinKind::Main);
    }

    pub fn action(&mut self, k: WinKind, a: Action) {
        let m = WinKind::Main;
        match a {
            Action::Nav(v) => self.navigate(v),
            Action::Manage(a) => self.manage_action(a),
            Action::Select(i) => {
                self.selected.insert(self.view, i);
                self.deploy_log = None;
                self.scroll.remove(&ScrollId::Detail);
            }
            Action::StackAddOpen => self.stack_open(net::StackOp::Add, None),
            Action::StackRemoveOpen(name) => self.stack_open(net::StackOp::Remove, Some(name)),
            Action::StackRedeployOpen(name) => self.stack_open(net::StackOp::Redeploy, Some(name)),
            Action::StackOpOpen(op, name) => self.stack_open(op, Some(name)),
            Action::StackPickTarget(i) => self.stack_pick_target(i),
            Action::StackSubmit => self.stack_submit(),
            Action::StackClose => self.stack_close(),
            Action::StackPickRepo(i) => self.stack_pick_repo(i),
            Action::StackPickBranch(b) => self.stack_pick_branch(b),
            Action::OpenUrl(url) => {
                // 서버가 준 값이다. https 주소일 때만 브라우저로 넘긴다.
                if settings::valid_https_url(&url) {
                    self.deferred.push(Deferred::Open(url));
                } else {
                    self.toast("열 수 없는 주소입니다");
                }
            }
            Action::OpenDeployKeys(repo) => {
                // 서버가 준 값을 주소에 넣는다: 저장소 이름으로 쓸 수 있는 글자인지 먼저 본다.
                if settings::valid_repo(&repo) {
                    self.deferred.push(Deferred::Open(format!("https://github.com/{repo}/settings/keys/new")));
                } else {
                    self.toast("저장소 이름을 읽지 못했습니다");
                }
            }
            Action::WinMinimize | Action::WinMaximize | Action::WinClose => {
                if let Some(h) = self.hwnd(k) {
                    win::window_command(h, &a);
                }
            }
            Action::OpenDeployLog(id) => {
                // 서버가 준 번호를 주소에 넣으므로, 번호에 쓰이는 글자만 받는다.
                let safe = !id.is_empty() && id.len() <= 100 && id.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'));
                if safe {
                    self.deploy_log = Some(DeployLogView { id: id.clone(), state: LogState::Loading });
                    self.scroll.remove(&ScrollId::Detail);
                    net::fetch_deploy(self.net.clone(), id);
                } else {
                    self.toast("이 배포 기록은 열 수 없습니다");
                }
            }
            Action::CloseDeployLog => {
                self.deploy_log = None;
                self.scroll.remove(&ScrollId::Detail);
            }
            Action::CopyDeployLog => {
                let log = match &self.deploy_log {
                    Some(DeployLogView { state: LogState::Loaded(d), .. }) => d.log.clone(),
                    _ => None,
                };
                if let (Some(log), Some(h)) = (log, self.hwnd(k)) {
                    win::copy_to_clipboard(h, &log);
                    self.toast("복사했습니다");
                }
            }
            Action::ToggleLock => {
                if self.unlocked() {
                    self.lock();
                } else if self.settings.key_path.is_empty() {
                    self.toast("먼저 서명 키를 설정하세요");
                } else if self.prompt.is_none() {
                    self.open_prompt(None, None);
                }
            }
            Action::Refresh => {
                self.net.request_refresh();
                self.refresh_git();
                self.toast("새로 고침 중");
            }
            Action::Copy(s) => {
                if let Some(h) = self.hwnd(k) {
                    win::copy_to_clipboard(h, &s);
                }
                self.toast("복사했습니다");
            }
            Action::OpenDataDir => self.deferred.push(Deferred::Open(paths::data_dir().to_string_lossy().to_string())),
            Action::AutoLock(min) => {
                self.settings.auto_lock_minutes = min;
                self.settings.save();
            }
            Action::ToggleSessionLock => {
                self.settings.lock_on_session_lock = !self.settings.lock_on_session_lock;
                self.settings.save();
            }
            Action::ToggleSleepLock => {
                self.settings.lock_on_sleep = !self.settings.lock_on_sleep;
                self.settings.save();
            }
            Action::ToggleNotifyInfo => {
                self.settings.notify_info = !self.settings.notify_info;
                self.settings.save();
            }
            Action::ToggleAutostart => {
                win::autostart_set(!self.autostart);
                self.autostart = win::autostart_get();
            }
            Action::Theme(mode) => {
                self.settings.theme = mode;
                self.settings.save();
                self.set_theme(win::theme_for(mode));
            }
            Action::SidebarDrag => {}
            Action::ToggleCloseToTray => {
                self.settings.close_to_tray = !self.settings.close_to_tray;
                self.settings.save();
            }
            Action::InstallDep(dep) => self.install_dep(dep),
            Action::DepsRecheck => {
                self.refresh_git();
                self.toast("다시 확인하는 중");
            }
            Action::GitGlobal(on) => {
                if let Err(e) = self.git_global(on) {
                    self.toast(&e);
                }
            }
            Action::GitApplySigning => match self.git_apply_signing() {
                Ok(()) => self.toast("git 서명 설정을 적용했습니다"),
                Err(e) => self.toast(&e),
            },
            Action::GitDisableSigning => match self.git_disable_signing() {
                Ok(()) => self.toast("커밋·태그 자동 서명을 껐습니다"),
                Err(e) => self.toast(&e),
            },
            Action::GitRemoveSigning => match self.git_remove_signing() {
                Ok(()) => self.toast("git 서명 설정을 지웠습니다"),
                Err(e) => self.toast(&e),
            },
            Action::Reenroll => {
                if self.key.is_none() {
                    self.toast("먼저 서명 키를 설정하세요");
                } else {
                    self.open_onboard(ObStep::Enroll);
                }
            }
            Action::ChangeKey => self.open_onboard(ObStep::Key),
            Action::ObUseExisting | Action::ObUseNew => {
                if let Some(ob) = &mut self.onboard {
                    ob.use_new = a == Action::ObUseNew;
                    ob.error = None;
                }
                if a == Action::ObUseNew {
                    self.focus_edit(m, EditId::NewPass);
                }
            }
            Action::ObBrowseKey => self.deferred.push(Deferred::PickKey),
            Action::ObKeyNext => self.ob_key_next(),
            Action::ObEnroll => self.ob_enroll(),
            Action::ObRename => self.ob_rename(),
            Action::ObSkip => {
                if self.onboard.as_ref().is_some_and(|o| !o.busy || o.phase == EnrollPhase::Waiting) {
                    self.ob_advance();
                }
            }
            Action::ObClose => {
                if self.onboard.as_ref().is_some_and(|o| o.single && !o.busy) {
                    self.ob_close();
                }
            }
            Action::ObGitSigning => {
                if let Some(ob) = &mut self.onboard {
                    ob.git_signing = !ob.git_signing;
                }
            }
            Action::ObGitRegister => self.ob_git_register(),
            Action::PromptSubmit => self.prompt_submit(),
            Action::PromptCancel => self.prompt_cancel(),
            Action::AlertOpen => {
                let nav = self.alerts.last().and_then(|a| a.nav).unwrap_or(View::Events);
                self.dismiss_alerts();
                if self.onboard.is_none() {
                    if nav == View::Manage {
                        self.manage.tab = crate::manage::Tab::Signers;
                    }
                    self.navigate(nav);
                }
                self.show_main();
            }
            Action::AlertDismiss => self.dismiss_alerts(),
        }
        self.invalidate(k);
        self.invalidate(m);
    }

    fn dismiss_alerts(&mut self) {
        self.alerts.clear();
        if let Some(h) = self.hwnd(WinKind::Alert) {
            win::hide(h);
        }
        self.update_tray();
    }

    /// Enter·Esc·Tab. 처리했으면 `true`.
    pub fn key(&mut self, k: WinKind, vk: u16, shift: bool) -> bool {
        const VK_TAB: u16 = 0x09;
        const VK_RETURN: u16 = 0x0D;
        const VK_ESCAPE: u16 = 0x1B;
        match (k, vk) {
            (_, VK_TAB) => {
                if let Some(w) = self.wins[k as usize].as_ref() {
                    w.focus_next(shift);
                }
                true
            }
            (WinKind::Prompt, VK_RETURN) => {
                self.action(k, Action::PromptSubmit);
                true
            }
            (WinKind::Prompt, VK_ESCAPE) => {
                self.action(k, Action::PromptCancel);
                true
            }
            (WinKind::Alert, VK_ESCAPE) => {
                self.action(k, Action::AlertDismiss);
                true
            }
            (WinKind::Main, VK_RETURN) if self.stack_dlg.is_some() => {
                self.action(k, Action::StackSubmit);
                true
            }
            (WinKind::Main, VK_ESCAPE) if self.stack_dlg.is_some() => {
                self.action(k, Action::StackClose);
                true
            }
            (WinKind::Main, VK_RETURN) if self.onboard.is_none() && self.view == View::Manage => {
                // 입력 칸에서 Enter: 그 칸이 속한 일을 보낸다.
                let focused = self.wins[k as usize].as_ref().and_then(|w| w.focused_edit());
                let a = crate::manage::enter_action(&self.manage, focused);
                if let Some(a) = a {
                    self.action(k, Action::Manage(a));
                }
                true
            }
            (WinKind::Main, VK_RETURN) => {
                let a = match self.onboard.as_ref().map(|o| o.step) {
                    Some(ObStep::Key) => Some(Action::ObKeyNext),
                    Some(ObStep::Enroll) => Some(Action::ObEnroll),
                    Some(ObStep::Git) => Some(Action::ObGitRegister),
                    None => None,
                };
                if let Some(a) = a {
                    self.action(k, a);
                }
                a_is_some(&self.onboard, self.view)
            }
            (WinKind::Main, VK_ESCAPE) => {
                if self.onboard.as_ref().is_some_and(|o| o.single) {
                    self.action(k, Action::ObClose);
                    true
                } else {
                    false
                }
            }
            _ => false,
        }
    }

    /// 창의 닫기 단추.
    pub fn close_requested(&mut self, k: WinKind) {
        match k {
            WinKind::Main => {
                // 서명이 진행 중이거나 암호·확인 창이 떠 있으면 끝내지 않는다: git 이 답을 기다리고 있다.
                let busy = self.signing || self.prompt.is_some();
                if self.settings.close_to_tray || busy {
                    if let Some(h) = self.hwnd(k) {
                        win::hide(h);
                    }
                } else {
                    self.tray.remove();
                    win::quit();
                }
            }
            WinKind::Prompt => self.action(k, Action::PromptCancel),
            WinKind::Alert => self.action(k, Action::AlertDismiss),
        }
    }

    /// 주기적으로 불린다: 자동 잠금, 지난 시간 표시 갱신.
    pub fn tick(&mut self) {
        let m = self.settings.auto_lock_minutes as i64;
        if m > 0 && self.unlocked() && !self.signing && now_unix() - self.last_use >= m * 60 {
            self.lock();
        }
        self.manage_tick();
        // 빠진 프로그램이 있으면 창이 보이는 동안 가끔 다시 확인한다 (설치를 마치면 알아서 풀린다).
        if self.main_visible() && self.deps.as_ref().is_some_and(|d| !d.ok()) && now_unix() - self.deps_checked_at >= 10 {
            self.refresh_git();
        }
        if let Some(d) = &mut self.stack_dlg {
            let wait = if d.op == net::StackOp::Rollback { ROLLBACK_RESULT_WAIT_SECS } else { STACK_RESULT_WAIT_SECS };
            if d.phase == StackPhase::Waiting && now_unix() - d.sent_at >= wait {
                d.phase = StackPhase::NoResult;
            }
        }
        if self.main_visible() {
            self.invalidate(WinKind::Main);
        }
    }

    pub fn session_locked(&mut self) {
        if self.settings.lock_on_session_lock && self.unlocked() {
            self.lock();
        }
    }

    pub fn suspending(&mut self) {
        if self.settings.lock_on_sleep && self.unlocked() {
            self.lock();
        }
    }

    pub fn picked_key(&mut self, path: Option<String>) {
        if let (Some(p), Some(ob)) = (path, &mut self.onboard) {
            ob.existing_path = sshkey::priv_path(&p);
            ob.use_new = false;
            ob.error = None;
        }
        self.invalidate(WinKind::Main);
    }

    pub fn handle(&mut self, msg: Msg) {
        let m = WinKind::Main;
        match msg {
            Msg::Sign(job) => {
                self.jobs.push_back(job);
                self.pump_jobs();
            }
            Msg::SignDone(r) => self.on_sign_done(*r),
            Msg::UnlockChecked { result, secret } => {
                let Some(p) = &mut self.prompt else { return };
                p.busy = false;
                match result {
                    Ok(true) => {
                        self.vault.unlock(secret);
                        self.last_use = now_unix();
                        self.close_prompt();
                        self.update_tray();
                        self.pump_jobs();
                    }
                    Ok(false) => {
                        p.error = Some("암호가 맞지 않습니다.".into());
                        self.focus_edit(WinKind::Prompt, EditId::PromptPass);
                    }
                    Err(e) => p.error = Some(e),
                }
                self.invalidate(WinKind::Prompt);
            }
            Msg::KeyGenerated(r) => match r {
                Ok(path) => {
                    self.set_edit(m, EditId::NewPass, "");
                    self.set_edit(m, EditId::NewPass2, "");
                    self.adopt_key(path);
                }
                Err(e) => self.ob_set_error(format!("키를 만들지 못했습니다: {e}")),
            },
            Msg::KeyLoaded { path, info, no_passphrase } => {
                if path != self.settings.key_path {
                    return;
                }
                match info {
                    Ok(i) => {
                        self.key = Some(i);
                        self.key_error = None;
                    }
                    Err(e) => {
                        self.key = None;
                        self.key_error = Some(e);
                    }
                }
                self.key_no_passphrase = no_passphrase;
                self.check_unknown_commits();
            }
            Msg::Status(Ok(s)) => {
                self.status = Some(*s);
                self.conn = Conn::Online;
                self.check_unknown_commits();
            }
            Msg::Status(Err(e)) | Msg::EventsFailed(e) => {
                if matches!(e, ApiError::SignerDeclined) && !self.declined {
                    // 기다리던 이 PC 의 키가 거부됐다 (앱이 꺼져 있던 동안이어도 조회의 401 이 알려 준다).
                    self.declined = true;
                    if let Some(ob) = self.onboard.as_mut().filter(|o| o.phase == EnrollPhase::Pending) {
                        ob.error = Some("요청이 거부되었습니다. 필요하면 다시 등록하세요.".into());
                    }
                    self.tray.notify("요청이 거부되었습니다", "이 PC의 서명 키 등록 요청을 관리자가 거부했습니다.", Level::Warning);
                }
                self.conn = match e {
                    ApiError::Unauthorized | ApiError::SignerPending | ApiError::SignerDeclined => Conn::Unauthorized,
                    // 다음 조회가 성공하면 다시 "연결됨"으로 돌아온다.
                    other => Conn::Offline(other.message()),
                };
            }
            Msg::Signers(s) => self.signers = Some(s),
            Msg::PendingSigners(p) => self.pending_signers = p,
            Msg::ManageSession(r) => self.on_manage_session(r),
            Msg::ManageData { what, result } => self.on_manage_data(what, result),
            Msg::ManagePosted { op, result } => self.on_manage_posted(op, result),
            Msg::ManageRepos(r) => self.on_manage_repos(r),
            Msg::ApproveSigned { result, wrong_pass, secret } => self.on_approve_signed(result, wrong_pass, secret),
            Msg::Deploys(d) => self.deploys = d,
            Msg::DeployLog { id, result } => {
                // 그사이 닫았거나 다른 기록을 열었으면 버린다.
                if let Some(v) = self.deploy_log.as_mut().filter(|v| v.id == id) {
                    v.state = match result {
                        Ok(d) => LogState::Loaded(d),
                        Err(e) => LogState::Failed(e),
                    };
                }
            }
            Msg::Events { events, cursor, backlog } => self.on_events(events, cursor, backlog),
            Msg::NameCheck { name, result } => self.on_name_check(name, result),
            Msg::Enroll(r) => self.on_enroll(r),
            Msg::EnrollVisible(visible) => {
                if let Some(ob) = &mut self.onboard {
                    ob.phase = EnrollPhase::Done { visible };
                    ob.busy = false;
                }
                self.net.request_refresh();
            }
            Msg::EnrollPending => {
                if let Some(ob) = &mut self.onboard {
                    ob.phase = EnrollPhase::Pending;
                    ob.busy = false;
                }
            }
            Msg::Session(r) => self.on_session(r),
            Msg::Repos(r) => self.on_repos(r),
            Msg::StackRequest(r) => self.on_stack_request(r),
            Msg::Git(g) => self.git = g,
            Msg::Deps(r) => {
                let fixed = self.deps.as_ref().is_some_and(|d| !d.ok()) && r.ok();
                self.deps = Some(r);
                if fixed {
                    self.toast("필요한 프로그램이 모두 준비됐습니다");
                }
                self.update_tray();
            }
            Msg::ShowMain => self.show_main(),
        }
        self.update_tray();
        self.invalidate(m);
    }
}

fn a_is_some(onboard: &Option<Onboard>, view: View) -> bool {
    onboard.is_some() || view == View::Settings
}

/// 컴퓨터 이름에서 기기 이름 규칙에 맞는 기본값을 만든다.
fn default_device_name() -> String {
    let raw = std::env::var("COMPUTERNAME").unwrap_or_default().to_lowercase();
    let mut s: String = raw.chars().filter(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-')).take(32).collect();
    while s.starts_with(|c: char| !c.is_ascii_alphanumeric()) {
        s.remove(0);
    }
    if s.is_empty() {
        "dev-pc".into()
    } else {
        s
    }
}
