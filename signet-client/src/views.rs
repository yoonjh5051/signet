//! 주 창의 화면: 왼쪽 메뉴 · 가운데 목록 · 오른쪽 상세.

use signet::api::{event_after, CiState, Deploy, DeployResult, Event, Mode, Severity, SigKind, SigStatus, Stack, StackState, UpsStatus};
use signet::signlog::{Outcome, SignRecord};
use signet::util::{fmt_local_str, fmt_relative_str, now_unix, parse_utc, short_hash};
use signet::settings::ThemeMode;
use signet::{deps, paths, settings};

use crate::app::{Action, App, Conn, DeployLogView, LogState, RegStatus, ScrollId, SigningState, View};
use crate::net::StackOp;
use crate::gfx::{font, glyph, Align, Btn, Color, Rect, Tone, Ui};

const LIST_W: f32 = 322.0;
const LIST_W_MAX: f32 = 420.0;
/// 왼쪽 메뉴 맨 위의 잠금 카드 높이.
const LOCK_CARD_H: f32 = 44.0;
/// 왼쪽 메뉴를 넓혀도 오른쪽 내용에 남겨 둘 최소 너비.
const CONTENT_MIN: f32 = 520.0;
const ROW_H: f32 = 62.0;
/// 창 위쪽의 띠. Windows 의 제목 표시줄 대신 앱이 그린다: 잡고 끌면 창이 움직이고, 오른쪽 끝에 창 단추가 있다.
pub const CAPTION_H: f32 = 32.0;
const CAPTION_BTN_W: f32 = 46.0;
/// 왼쪽 메뉴에서는 로고가 있는 머리 부분까지 잡고 끌 수 있다.
pub const SIDEBAR_HEAD_H: f32 = 58.0;

/// 창 단추 (최소화·최대화·닫기). 다른 것을 다 그린 뒤에 불러서 맨 위에 오게 한다.
pub fn caption_buttons(ui: &mut Ui, zoomed: bool) {
    let x = ui.w - CAPTION_BTN_W * 3.0;
    ui.caption_button(Rect::new(x, 0.0, CAPTION_BTN_W, CAPTION_H), glyph::WIN_MIN, Action::WinMinimize, false);
    ui.caption_button(Rect::new(x + CAPTION_BTN_W, 0.0, CAPTION_BTN_W, CAPTION_H), if zoomed { glyph::WIN_RESTORE } else { glyph::WIN_MAX }, Action::WinMaximize, false);
    ui.caption_button(Rect::new(x + CAPTION_BTN_W * 2.0, 0.0, CAPTION_BTN_W, CAPTION_H), glyph::WIN_CLOSE, Action::WinClose, true);
}
/// 개요를 두 단으로 나누기 시작하는 내용 너비와, 두 단 사이의 간격.
const TWO_COL_MIN: f32 = 1100.0;
const COL_GAP: f32 = 28.0;

/// 내용이 들어갈 기둥. 영역이 `max` 보다 넓으면 남는 자리를 양쪽에 똑같이 나눈다.
/// 창을 키웠을 때 내용이 왼쪽에 몰리고 오른쪽이 비지 않게 한다.
pub(crate) fn column(r: Rect, pad: f32, max: f32) -> (f32, f32) {
    let w = (r.w - pad * 2.0).min(max);
    (r.x + ((r.w - w) / 2.0).max(pad), w)
}

pub fn main(ui: &mut Ui, app: &App) {
    let (w, h) = (ui.w, ui.h);
    // 왼쪽 메뉴의 너비는 설정에서 온다 (경계를 끌어서 바꾼다). 창이 좁으면 내용 자리를 먼저 지킨다.
    let sw = settings::clamp_sidebar(app.settings.sidebar_width).min((w - CONTENT_MIN).max(settings::SIDEBAR_MIN));
    sidebar(ui, app, Rect::new(0.0, 0.0, sw, h));
    // 내용은 창 위쪽의 띠 아래에서 시작한다. 왼쪽 메뉴는 창 맨 위까지 올라간다.
    let content = Rect::new(sw, CAPTION_H, w - sw, h - CAPTION_H);
    match app.view {
        View::Overview => overview(ui, app, content),
        View::Settings => settings_page(ui, app, content),
        View::Manage => crate::manage_view::page(ui, app, content),
        _ => {
            let lw = (content.w * 0.27).clamp(LIST_W, LIST_W_MAX).min(content.w * 0.46);
            let list = Rect::new(content.x, content.y, lw, content.h);
            let detail = Rect::new(content.x + lw, content.y, content.w - lw, content.h);
            let rows = rows_for(app);
            let sel = app.selected.get(&app.view).copied().unwrap_or(0).min(rows.len().saturating_sub(1));
            list_column(ui, app, list, &rows, sel);
            ui.vline(list.right() - 1.0, 0.0, h, ui.t.border);
            if !rows.is_empty() {
                detail_pane(ui, app, detail, sel);
            }
        }
    }
    // 경계: 잡고 끌면 너비가 바뀐다. 다른 것보다 나중에 등록해서 이 자리가 먼저 잡히게 한다.
    let grip = Rect::new(sw - 4.0, 0.0, 8.0, h);
    if ui.hover(grip) || app.sidebar_dragging() {
        ui.fill(Rect::new(sw - 2.0, 0.0, 3.0, h), ui.t.accent);
    } else {
        ui.vline(sw - 1.0, 0.0, h, ui.t.border);
    }
    ui.hit(grip, Action::SidebarDrag);
    if let Some(msg) = &app.toast {
        let tw = ui.measure(msg, font(13.0).semibold()) + 36.0;
        let r = Rect::new(content.x + (content.w - tw) / 2.0, h - 58.0, tw, 36.0);
        let bg = if ui.t.dark { Color(0.93, 0.94, 0.95, 1.0) } else { Color(0.11, 0.12, 0.14, 0.94) };
        let fg = if ui.t.dark { Color(0.1, 0.11, 0.13, 1.0) } else { Color::WHITE };
        ui.fill_round(r, 18.0, bg);
        ui.text_aligned(r, msg, font(13.0).semibold(), fg, Align::Center);
    }
}

// ───────────────────────── 왼쪽 메뉴 ─────────────────────────

fn sidebar(ui: &mut Ui, app: &App, r: Rect) {
    let t = ui.t;
    ui.fill(r, t.sidebar);
    ui.mark(Rect::new(18.0, 18.0, 30.0, 30.0), t.brand);
    ui.text(Rect::new(58.0, 15.0, r.w - 70.0, 20.0), "Signet", font(15.5).bold(), t.text);
    let sub = if app.settings.device_name.is_empty() { "git 서명 키 관리".to_string() } else { app.settings.device_name.clone() };
    ui.text(Rect::new(58.0, 34.0, r.w - 70.0, 16.0), &sub, font(11.5), t.text3);

    // 잠금 상태
    let unlocked = app.unlocked();
    // 상태만 한 단어로 적는다 (키 이름은 서명 키 화면에 있다). 카드를 누르면 잠그거나 푼다.
    let card = Rect::new(12.0, 66.0, r.w - 24.0, LOCK_CARD_H);
    ui.fill_round(card, 10.0, t.card);
    ui.stroke_round(card, 10.0, t.border, 1.0);
    if ui.hover(card) {
        ui.fill_round(card, 10.0, t.text.alpha(0.03));
    }
    ui.icon_tile(Rect::new(card.x + 8.0, card.y + 7.0, 30.0, 30.0), if unlocked { glyph::UNLOCK } else { glyph::LOCK }, if unlocked { Tone::Ok } else { Tone::Neutral });
    ui.text(Rect::new(card.x + 48.0, card.y, card.w - 60.0, card.h), if unlocked { "잠금 해제됨" } else { "잠김" }, font(13.0).bold(), t.text);
    ui.hit(card, Action::ToggleLock);

    // 메뉴
    let issues = app.issues().len();
    let unread = app.unread();
    let manage_badge = app.pending_signers.iter().filter(|p| app.key.as_ref().map(|k| k.fingerprint.as_str()) != Some(p.fingerprint.as_str())).count();
    let items: [(View, char, &str, usize, Tone); 7] = [
        (View::Overview, glyph::HOME, "개요", issues, Tone::Warn),
        (View::Stacks, glyph::PACKAGE, "배포", 0, Tone::Neutral),
        (View::Events, glyph::BELL, "알림", unread, if app.unread_critical() > 0 { Tone::Danger } else { Tone::Accent }),
        (View::SignLog, glyph::HISTORY, "기록", 0, Tone::Neutral),
        (View::Keys, glyph::KEY, "서명 키", 0, Tone::Neutral),
        (View::Manage, glyph::ADMIN, "관리", manage_badge, Tone::Warn),
        (View::Settings, glyph::SETTINGS, "설정", 0, Tone::Neutral),
    ];
    let mut y = card.bottom() + 18.0;
    for (view, g, label, count, tone) in items {
        let ir = Rect::new(8.0, y, r.w - 16.0, 34.0);
        let selected = app.view == view;
        if selected {
            ui.fill_round(ir, 7.0, t.text.alpha(if t.dark { 0.11 } else { 0.075 }));
        } else if ui.hover(ir) {
            ui.fill_round(ir, 7.0, t.text.alpha(0.04));
        }
        ui.icon(Rect::new(ir.x + 10.0, ir.y, 24.0, ir.h), g, 15.0, if selected { t.accent } else { t.text2 });
        let f = if selected { font(13.5).semibold() } else { font(13.5) };
        ui.text(Rect::new(ir.x + 42.0, ir.y, ir.w - 90.0, ir.h), label, f, t.text);
        if count > 0 {
            let s = if count > 99 { "99+".to_string() } else { count.to_string() };
            let pw = ui.measure(&s, font(11.5).semibold()) + 16.0;
            ui.pill(ir.right() - pw - 8.0, ir.y + 7.0, &s, tone);
        }
        ui.hit(ir, Action::Nav(view));
        y += 36.0;
    }

    // 서버 연결: 온라인·오프라인 두 가지로만 적는다. 연결되지 않는 까닭과 오래된 정보는 개요의 경고에 나온다.
    let by = r.h - 42.0;
    ui.hline(12.0, by, r.w - 24.0, t.border);
    let online = app.conn == Conn::Online;
    let (fg, _) = ui.tone(if online { Tone::Ok } else { Tone::Neutral });
    ui.circle(24.0, by + 21.0, 4.5, fg);
    ui.text(Rect::new(38.0, by + 11.0, r.w - 50.0, 20.0), if online { "온라인" } else { "오프라인" }, font(12.5).semibold(), t.text);
}

// ───────────────────────── 말로 바꾸기 ─────────────────────────

/// 강제 모드가 기본이라 따로 적지 않는다. 서명 없이도 배포되는 관찰 모드와 모르는 값만 알린다.
fn mode_label(m: Mode) -> Option<&'static str> {
    match m {
        Mode::Enforce => None,
        Mode::Observe => Some("관찰 모드"),
        Mode::Unknown => Some("모드 알 수 없음"),
    }
}

fn sig_label(s: SigStatus) -> (&'static str, Tone) {
    match s {
        SigStatus::Valid => ("서명 유효", Tone::Ok),
        SigStatus::Untrusted => ("허용되지 않은 키", Tone::Danger),
        SigStatus::None => ("서명 없음", Tone::Warn),
        SigStatus::Unknown => ("알 수 없음", Tone::Neutral),
    }
}

fn state_label(s: StackState) -> (&'static str, Tone) {
    match s {
        StackState::Idle => ("대기", Tone::Neutral),
        StackState::Pending => ("배포 대기", Tone::Accent),
        StackState::Deploying => ("배포 중", Tone::Accent),
        StackState::Failed => ("배포 실패", Tone::Danger),
        StackState::Rejected => ("배포 거부됨", Tone::Danger),
        StackState::Skipped => ("배포 건너뜀", Tone::Warn),
        StackState::WaitingRepo => ("저장소 대기", Tone::Warn),
        StackState::Paused => ("일시정지", Tone::Warn),
        StackState::WaitingApproval => ("승인 대기", Tone::Warn),
        StackState::Unknown => ("알 수 없음", Tone::Neutral),
    }
}

/// 스택의 지금 상태를 한 단어로. 진행 중인 일이 먼저, 그다음이 마지막 커밋에 대한 판정이다.
fn stack_state(s: &Stack) -> (&'static str, Tone) {
    if s.deploying {
        return ("배포 중", Tone::Accent);
    }
    match s.state {
        StackState::Deploying | StackState::Failed | StackState::Rejected | StackState::Skipped | StackState::WaitingRepo | StackState::Paused | StackState::WaitingApproval => state_label(s.state),
        _ if s.waiting_ci.is_some() => ("CI 대기", Tone::Accent),
        _ if s.in_sync => ("최신", Tone::Neutral),
        other => state_label(other),
    }
}

fn deploy_result_label(r: DeployResult) -> (&'static str, Tone) {
    match r {
        DeployResult::Observed => ("관찰됨", Tone::Neutral),
        DeployResult::Succeeded => ("성공", Tone::Ok),
        DeployResult::Failed => ("실패", Tone::Danger),
        DeployResult::Rejected => ("거부됨", Tone::Danger),
        DeployResult::Skipped => ("건너뜀", Tone::Warn),
        DeployResult::Unknown => ("알 수 없음", Tone::Neutral),
    }
}

/// 용량. 1000GB 부터는 TB 로 적는다.
fn fmt_gb(gb: f64) -> String {
    if gb >= 1000.0 {
        format!("{:.1}TB", gb / 1000.0)
    } else {
        format!("{}GB", gb.round())
    }
}

/// 초를 사람이 읽는 길이로.
fn fmt_secs(s: f64) -> String {
    let s = s.round() as i64;
    if s >= 60 {
        format!("{}분 {}초", s / 60, s % 60)
    } else {
        format!("{s}초")
    }
}

fn ci_label(s: CiState) -> &'static str {
    match s {
        CiState::Passed => "통과",
        CiState::Failed => "실패",
        CiState::Pending => "진행 중",
        CiState::None => "검사 없음",
        CiState::Unknown => "알 수 없음",
    }
}

fn severity_look(s: Severity) -> (char, Tone, &'static str) {
    match s {
        Severity::Critical => (glyph::ERROR, Tone::Danger, "긴급"),
        Severity::Warning => (glyph::WARNING, Tone::Warn, "주의"),
        Severity::Info => (glyph::INFO, Tone::Accent, "정보"),
        Severity::Unknown => (glyph::INFO, Tone::Neutral, "알 수 없음"),
    }
}

fn outcome_tone(o: Outcome) -> Tone {
    match o {
        Outcome::Signed => Tone::Ok,
        Outcome::Denied => Tone::Neutral,
        Outcome::Failed => Tone::Danger,
    }
}

fn folder_name(path: &str) -> String {
    std::path::Path::new(path).file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_else(|| path.to_string())
}

pub(crate) fn when(s: &Option<String>) -> String {
    match s {
        Some(v) => format!("{} · {}", fmt_local_str(v), fmt_relative_str(v)),
        None => "알 수 없음".into(),
    }
}

// ───────────────────────── 가운데 목록 ─────────────────────────

struct Row {
    glyph: char,
    tone: Tone,
    title: String,
    sub: String,
    right: String,
    dot: bool,
}

fn rows_for(app: &App) -> Vec<Row> {
    match app.view {
        View::Stacks => app
            .status
            .iter()
            .flat_map(|s| s.stacks.iter())
            .map(|s| {
                let (label, tone) = sig_label(s.signature.status);
                Row {
                    glyph: glyph::PACKAGE,
                    tone,
                    title: s.name.clone(),
                    sub: format!("{} · {}", s.repo.as_deref().unwrap_or("?"), s.branch.as_deref().unwrap_or("?")),
                    right: label.to_string(),
                    dot: app.unknown_tip(s) == Some(true),
                }
            })
            .collect(),
        View::Events => {
            let seen = app.state.seen_event.as_deref().unwrap_or("");
            app.state
                .events
                .iter()
                .rev()
                .map(|e| {
                    let (g, tone, _) = severity_look(e.severity);
                    Row { glyph: g, tone, title: e.title.clone(), sub: e.detail.clone(), right: fmt_relative_str(&e.at), dot: event_after(&e.id, seen) }
                })
                .collect()
        }
        View::SignLog => app
            .sign_log
            .iter()
            .rev()
            .map(|r| Row {
                glyph: if r.kind == signet::signlog::Kind::Tag { glyph::TAG } else { glyph::SIGN },
                tone: outcome_tone(r.outcome),
                title: if r.subject.is_empty() { "(제목 없음)".into() } else { r.subject.clone() },
                sub: format!("{} · {}", folder_name(&r.repo), r.branch.as_deref().unwrap_or("분리된 HEAD")),
                right: fmt_relative_str(&r.at),
                dot: false,
            })
            .collect(),
        View::Keys => {
            let mine = app.key.as_ref().map(|k| k.fingerprint.as_str());
            let tone = match app.key_registered() {
                Some(true) => Tone::Ok,
                Some(false) => Tone::Warn,
                None => Tone::Neutral,
            };
            let name = app.key_name();
            let mut v = vec![Row {
                glyph: glyph::KEY,
                tone,
                title: "이 PC의 키".into(),
                sub: if name.is_empty() { "없음".into() } else { name },
                right: if app.unlocked() { "풀림".into() } else { "잠김".into() },
                dot: false,
            }];
            for s in app.signers.iter().flatten() {
                let is_mine = mine == Some(s.fingerprint.as_str());
                v.push(Row {
                    glyph: glyph::FINGERPRINT,
                    tone: if is_mine { Tone::Accent } else { Tone::Neutral },
                    title: s.principal.clone(),
                    sub: short_fp(&s.fingerprint),
                    right: if is_mine { "이 PC".into() } else { String::new() },
                    dot: false,
                });
            }
            v
        }
        _ => Vec::new(),
    }
}

fn short_fp(fp: &str) -> String {
    let body = fp.strip_prefix("SHA256:").unwrap_or(fp);
    if body.len() > 16 {
        format!("SHA256:{}…{}", &body[..8], &body[body.len() - 6..])
    } else {
        fp.to_string()
    }
}

fn list_column(ui: &mut Ui, app: &App, r: Rect, rows: &[Row], sel: usize) {
    let t = ui.t;
    let (title, empty) = match app.view {
        View::Stacks => (
            "배포",
            match &app.conn {
                Conn::NoToken => "서버에 등록하면 배포 상태가 표시됩니다.",
                Conn::Unauthorized => "토큰 확인 필요. 서명 키 화면에서 다시 등록하세요.",
                Conn::Offline(_) => "서버에 연결하지 못했습니다.",
                _ => "불러오는 중…",
            },
        ),
        View::Events => ("알림", "받은 알림이 없습니다."),
        View::SignLog => ("기록", "서명 기록이 없습니다.\n커밋에 서명하면 여기에 남습니다."),
        _ => ("서명 키", ""),
    };
    ui.text(Rect::new(r.x + 20.0, r.y + 4.0, r.w - 90.0, 26.0), title, font(18.0).bold(), t.text);
    let tw = ui.measure(title, font(18.0).bold());
    if !rows.is_empty() {
        ui.text(Rect::new(r.x + 28.0 + tw, r.y + 7.0, 60.0, 22.0), &rows.len().to_string(), font(13.0), t.text3);
    }
    ui.icon_button(Rect::new(r.right() - 44.0, r.y + 2.0, 30.0, 30.0), glyph::REFRESH, Action::Refresh);
    // 스택 추가: 서버가 켜 둔 경우에만 보인다.
    if app.view == View::Stacks && app.remote_stacks().is_some() {
        ui.icon_button(Rect::new(r.right() - 78.0, r.y + 2.0, 30.0, 30.0), glyph::ADD, Action::StackAddOpen);
    }
    ui.hline(r.x, r.y + 42.0, r.w - 1.0, t.border);

    let body = Rect::new(r.x, r.y + 43.0, r.w - 1.0, r.h - 43.0);
    if rows.is_empty() {
        ui.text_wrap_aligned(r.x + 28.0, body.y + 60.0, r.w - 56.0, empty, font(13.0), t.text3, Align::Center);
        return;
    }
    let off = ui.scroll_begin(ScrollId::List, body);
    let mut y = body.y + 6.0 - off;
    for (i, row) in rows.iter().enumerate() {
        let rr = Rect::new(r.x + 8.0, y, r.w - 17.0, ROW_H - 2.0);
        y += ROW_H;
        if rr.bottom() < body.y || rr.y > body.bottom() {
            continue;
        }
        let selected = i == sel;
        if selected {
            ui.fill_round(rr, 9.0, t.select);
        } else if ui.hover(rr) {
            ui.fill_round(rr, 9.0, t.hover);
        }
        let tile = Rect::new(rr.x + 11.0, rr.y + 12.0, 36.0, 36.0);
        if selected {
            ui.fill_round(tile, 9.5, Color::WHITE.alpha(0.2));
            ui.icon(tile, row.glyph, 17.0, Color::WHITE);
        } else {
            ui.icon_tile(tile, row.glyph, row.tone);
        }
        let (c1, c2, c3) = if selected { (Color::WHITE, Color::WHITE.alpha(0.86), Color::WHITE.alpha(0.8)) } else { (t.text, t.text2, t.text3) };
        let right_w = if row.right.is_empty() { 0.0 } else { ui.measure(&row.right, font(11.5)) + 10.0 };
        ui.text(Rect::new(rr.x + 58.0, rr.y + 10.0, rr.w - 70.0 - right_w, 20.0), &row.title, font(13.5).semibold(), c1);
        ui.text_aligned(Rect::new(rr.right() - right_w - 12.0, rr.y + 11.0, right_w, 18.0), &row.right, font(11.5), c3, Align::Right);
        let dot_w = if row.dot { 16.0 } else { 0.0 };
        ui.text(Rect::new(rr.x + 58.0, rr.y + 31.0, rr.w - 70.0 - dot_w, 17.0), &row.sub, font(12.0), c2);
        if row.dot {
            ui.circle(rr.right() - 17.0, rr.y + 40.0, 4.0, if selected { Color::WHITE } else { t.accent });
        }
        ui.hit(rr, Action::Select(i));
    }
    ui.scroll_end(ScrollId::List, body, rows.len() as f32 * ROW_H + 12.0);
}

// ───────────────────────── 오른쪽 상세 ─────────────────────────

/// 상세 화면의 항목 하나: 작은 이름표와 값.
struct F {
    label: String,
    value: String,
    mono: bool,
    copy: bool,
    wrap: bool,
    pill: Option<Tone>,
    /// 누르면 이 번호의 배포 로그를 연다.
    log: Option<String>,
    /// 누르면 이 주소를 브라우저로 연다.
    link: Option<String>,
}

fn f(label: &str, value: impl Into<String>) -> F {
    F { label: label.to_string(), value: value.into(), mono: false, copy: false, wrap: false, pill: None, log: None, link: None }
}

impl F {
    fn mono(mut self) -> F {
        self.mono = true;
        self
    }
    fn copy(mut self) -> F {
        self.copy = true;
        self
    }
    fn wrap(mut self) -> F {
        self.wrap = true;
        self
    }
    fn pill(mut self, tone: Tone) -> F {
        self.pill = Some(tone);
        self
    }
    fn log(mut self, id: &str) -> F {
        self.log = Some(id.to_string());
        self
    }
    fn link(mut self, url: &str) -> F {
        self.link = Some(url.to_string());
        self
    }
}

/// 항목 묶음을 테두리 있는 카드로 그린다. 다음에 그릴 y 를 돌려준다.
fn group(ui: &mut Ui, x: f32, mut y: f32, w: f32, title: Option<&str>, fields: &[F]) -> f32 {
    let t = ui.t;
    if fields.is_empty() {
        return y;
    }
    if let Some(title) = title {
        ui.text(Rect::new(x + 2.0, y, w, 18.0), title, font(12.0).semibold(), t.text3);
        y += 26.0;
    }
    let vfont = |fl: &F| if fl.mono { font(13.0).mono() } else { font(14.0) };
    let heights: Vec<f32> = fields
        .iter()
        .map(|fl| {
            let vh = if fl.wrap { ui.wrap_height(&fl.value, vfont(fl), w - 32.0).max(20.0) } else { 20.0 };
            11.0 + 16.0 + 3.0 + vh + 11.0
        })
        .collect();
    let total: f32 = heights.iter().sum();
    let card = Rect::new(x, y, w, total);
    ui.fill_round(card, 10.0, t.card);
    ui.stroke_round(card, 10.0, t.border, 1.0);
    let mut fy = y;
    for (i, fl) in fields.iter().enumerate() {
        let fr = Rect::new(x, fy, w, heights[i]);
        let hover = (fl.copy || fl.log.is_some() || fl.link.is_some()) && ui.hover(fr);
        if hover {
            ui.fill_round(fr.inset(3.0), 7.0, t.hover);
        }
        ui.text(Rect::new(x + 16.0, fy + 11.0, w - 90.0, 16.0), &fl.label, font(11.5).semibold(), t.accent);
        let vy = fy + 30.0;
        if let Some(tone) = fl.pill {
            ui.pill(x + 16.0, vy, &fl.value, tone);
        } else if fl.wrap {
            ui.text_wrap(x + 16.0, vy, w - 32.0, &fl.value, vfont(fl), t.text);
        } else {
            ui.text(Rect::new(x + 16.0, vy, w - 32.0, 20.0), &fl.value, vfont(fl), t.text);
        }
        if fl.copy {
            if hover {
                ui.text_aligned(Rect::new(fr.right() - 70.0, fy + 10.0, 56.0, 18.0), "복사", font(11.5).semibold(), t.text2, Align::Right);
            }
            ui.hit(fr, Action::Copy(fl.value.clone()));
        } else if let Some(id) = &fl.log {
            if hover {
                ui.text_aligned(Rect::new(fr.right() - 90.0, fy + 10.0, 76.0, 18.0), "로그 보기", font(11.5).semibold(), t.text2, Align::Right);
            }
            ui.hit(fr, Action::OpenDeployLog(id.clone()));
        } else if let Some(url) = &fl.link {
            if hover {
                ui.text_aligned(Rect::new(fr.right() - 70.0, fy + 10.0, 56.0, 18.0), "열기", font(11.5).semibold(), t.text2, Align::Right);
            }
            ui.hit(fr, Action::OpenUrl(url.clone()));
        }
        fy += heights[i];
        if i + 1 < fields.len() {
            ui.hline(x + 16.0, fy, w - 32.0, t.border);
        }
    }
    y + total + 20.0
}

/// 막대 그래프 한 줄에 들어갈 것.
struct Meter {
    label: String,
    value: String,
    /// 0~1
    frac: f32,
    tone: Tone,
    mono: bool,
}

/// 이름 · 막대 · 값이 한 줄씩 놓이는 카드 (가로 막대 그래프). 다음에 그릴 y 를 돌려준다.
fn meters(ui: &mut Ui, x: f32, mut y: f32, w: f32, title: Option<&str>, rows: &[Meter]) -> f32 {
    const ROW: f32 = 30.0;
    let t = ui.t;
    if rows.is_empty() {
        return y;
    }
    if let Some(title) = title {
        ui.text(Rect::new(x + 2.0, y, w, 18.0), title, font(12.0).semibold(), t.text3);
        y += 26.0;
    }
    let lfont = |m: &Meter| if m.mono { font(12.5).mono() } else { font(13.0) };
    let vfont = font(12.5);
    let inner = w - 32.0;
    let mut lw: f32 = 0.0;
    let mut vw: f32 = 0.0;
    for m in rows {
        lw = lw.max(ui.measure(&m.label, lfont(m)) + 2.0);
        vw = vw.max(ui.measure(&m.value, vfont) + 2.0);
    }
    let lw = lw.min(inner * 0.44);
    let vw = vw.min(inner * 0.40);
    let bw = (inner - lw - vw - 28.0).max(20.0);
    let total = rows.len() as f32 * ROW + 16.0;
    let card = Rect::new(x, y, w, total);
    ui.fill_round(card, 10.0, t.card);
    ui.stroke_round(card, 10.0, t.border, 1.0);
    for (i, m) in rows.iter().enumerate() {
        let ry = y + 8.0 + i as f32 * ROW;
        let (fg, _) = ui.tone(m.tone);
        ui.text(Rect::new(x + 16.0, ry, lw, ROW), &m.label, lfont(m), t.text);
        ui.bar(Rect::new(x + 16.0 + lw + 14.0, ry + ROW / 2.0 - 3.0, bw, 6.0), m.frac, fg);
        ui.text_aligned(Rect::new(card.right() - 16.0 - vw, ry, vw, ROW), &m.value, vfont, t.text2, Align::Right);
    }
    y + total + 20.0
}

fn header(ui: &mut Ui, x: f32, y: f32, w: f32, g: char, tone: Tone, title: &str, sub: &str) -> f32 {
    ui.icon_tile(Rect::new(x, y, 52.0, 52.0), g, tone);
    ui.text(Rect::new(x + 68.0, y + 3.0, w - 68.0, 28.0), title, font(20.0).bold(), ui.t.text);
    ui.text(Rect::new(x + 68.0, y + 31.0, w - 68.0, 18.0), sub, font(13.0), ui.t.text2);
    y + 52.0 + 18.0
}

fn pills(ui: &mut Ui, x: f32, y: f32, items: &[(&str, Tone)]) -> f32 {
    let mut px = x;
    for (label, tone) in items {
        px += ui.pill(px, y, label, *tone) + 6.0;
    }
    y + 20.0 + 18.0
}

pub(crate) fn banner(ui: &mut Ui, x: f32, y: f32, w: f32, tone: Tone, g: char, text: &str) -> f32 {
    let (fg, bg) = ui.tone(tone);
    let th = ui.wrap_height(text, font(13.0), w - 56.0);
    let h = th + 24.0;
    ui.fill_round(Rect::new(x, y, w, h), 9.0, bg);
    ui.icon(Rect::new(x + 12.0, y + 9.0, 24.0, 24.0), g, 15.0, fg);
    ui.text_wrap(x + 44.0, y + 12.0, w - 56.0, text, font(13.0), ui.t.text);
    y + h + 16.0
}

fn detail_pane(ui: &mut Ui, app: &App, r: Rect, sel: usize) {
    if let (View::Stacks, Some(lv)) = (app.view, &app.deploy_log) {
        return deploy_log_pane(ui, app, lv, r);
    }
    let off = ui.scroll_begin(ScrollId::Detail, r);
    let (x, w) = column(r, 32.0, 760.0);
    let y0 = r.y + 12.0 - off;
    let y = match app.view {
        View::Stacks => app.status.as_ref().and_then(|s| s.stacks.get(sel)).map(|s| stack_detail(ui, app, s, x, y0, w)),
        View::Events => app.state.events.iter().rev().nth(sel).map(|e| event_detail(ui, e, x, y0, w)),
        View::SignLog => app.sign_log.iter().rev().nth(sel).map(|rec| sign_detail(ui, app, rec, x, y0, w)),
        View::Keys => Some(if sel == 0 { local_key_detail(ui, app, x, y0, w) } else { signer_detail(ui, app, sel - 1, x, y0, w) }),
        _ => None,
    }
    .unwrap_or(y0);
    ui.scroll_end(ScrollId::Detail, r, y + off - r.y + 16.0);
}

/// 로그 한 줄을 화면 너비에 맞게 자른다. `cols` 는 영문 글자 기준 칸 수이고, 한글 같은 넓은 글자는 두 칸으로 센다.
fn wrap_cols(line: &str, cols: f32) -> Vec<&str> {
    let mut out = Vec::new();
    let (mut start, mut used) = (0, 0.0f32);
    for (i, ch) in line.char_indices() {
        let cw = if ch.is_ascii() { 1.0 } else { 2.0 };
        if used + cw > cols && i > start {
            out.push(&line[start..i]);
            start = i;
            used = 0.0;
        }
        used += cw;
    }
    out.push(&line[start..]);
    out
}

/// 배포 기록 하나의 로그. 서버가 준 글을 그대로 보여 주고, 단계가 바뀌는 줄(`── 이름`)만 눈에 띄게 한다.
fn deploy_log_pane(ui: &mut Ui, app: &App, lv: &DeployLogView, r: Rect) {
    const LINE: f32 = 18.0;
    let t = ui.t;
    let off = ui.scroll_begin(ScrollId::Detail, r);
    let (x, w) = column(r, 32.0, 1100.0);
    let mut y = r.y + 10.0 - off;

    ui.icon_button(Rect::new(x - 6.0, y, 32.0, 32.0), glyph::BACK, Action::CloseDeployLog);
    ui.text(Rect::new(x + 34.0, y, w - 160.0, 32.0), "배포 로그", font(20.0).bold(), t.text);
    // 목록에서 이미 받은 기록이 있으면 불러오는 동안에도 무엇의 로그인지 적는다.
    let known = match &lv.state {
        LogState::Loaded(d) => Some(&**d),
        _ => app.deploys.iter().find(|d| d.id == lv.id),
    };
    y += 38.0;
    let sub = match known {
        Some(d) => {
            let (result, _) = deploy_result_label(d.result);
            let at = d.finished_at.as_deref().map(fmt_local_str).unwrap_or_default();
            format!("{} · {} · {result} · {at}", d.stack.as_deref().unwrap_or("?"), short_hash(d.commit.as_deref().unwrap_or("")))
        }
        None => lv.id.clone(),
    };
    ui.text(Rect::new(x + 2.0, y, w, 18.0), &sub, font(13.0), t.text2);
    y += 32.0;

    match &lv.state {
        LogState::Loading => {
            ui.text(Rect::new(x + 2.0, y, w, 20.0), "불러오는 중…", font(13.5), t.text2);
            y += 30.0;
        }
        LogState::Failed(e) => {
            y = banner(ui, x, y, w, Tone::Danger, glyph::ERROR, &format!("로그를 불러오지 못했습니다. {e}"));
        }
        LogState::Loaded(d) => match d.log.as_deref().filter(|l| !l.trim().is_empty()) {
            None => {
                y = banner(ui, x, y, w, Tone::Neutral, glyph::INFO, "이 배포에는 로그가 없습니다.");
            }
            Some(log) => {
                let bw = ui.measure("전체 복사", font(13.0).semibold()) + 28.0;
                ui.button(Rect::new(x + w - bw, r.y + 10.0 - off, bw, 32.0), "전체 복사", Btn::Secondary, Action::CopyDeployLog, true);
                let mono = font(12.0).mono();
                let cols = ((w - 28.0) / ui.measure("0", mono).max(1.0)).floor().max(20.0);
                // 단계가 바뀌는 줄은 `── 이름` 이고, 앞에 시각이 붙어 있을 수 있다.
                let is_step = |l: &str| l.starts_with("──") || l.split_once(' ').is_some_and(|(_, rest)| rest.starts_with("──"));
                let rows: Vec<(&str, bool)> = log.lines().flat_map(|l| wrap_cols(l, cols).into_iter().map(move |part| (part, is_step(l)))).collect();
                let card = Rect::new(x, y, w, rows.len() as f32 * LINE + 24.0);
                ui.fill_round(card, 10.0, t.field);
                ui.stroke_round(card, 10.0, t.border, 1.0);
                for (i, (text, step)) in rows.iter().enumerate() {
                    let ly = y + 12.0 + i as f32 * LINE;
                    // 보이는 줄만 그린다.
                    if ly + LINE < r.y || ly > r.bottom() {
                        continue;
                    }
                    let (fnt, color) = if *step { (mono.semibold(), t.accent) } else { (mono, t.text) };
                    ui.text(Rect::new(x + 14.0, ly, w - 28.0, LINE), text, fnt, color);
                }
                y = card.bottom() + 20.0;
            }
        },
    }
    ui.scroll_end(ScrollId::Detail, r, y + off - r.y + 16.0);
}

fn stack_detail(ui: &mut Ui, app: &App, s: &Stack, x: f32, mut y: f32, w: f32) -> f32 {
    let (mut sig_text, sig_tone) = sig_label(s.signature.status);
    // 키는 등록돼 있지만 이 스택에 허락되지 않은 서명자다 (v0.10). "허용되지 않은 키"와는 다른 일이다.
    if s.signature.status == SigStatus::Untrusted && s.signature.note.is_some() {
        sig_text = "허락되지 않은 서명자";
    }
    y = header(ui, x, y, w, glyph::PACKAGE, sig_tone, &s.name, &format!("{} · {}", s.repo.as_deref().unwrap_or("?"), s.branch.as_deref().unwrap_or("?")));
    let (st_text, st_tone) = if s.deploying {
        ("배포 중", Tone::Accent)
    } else if matches!(s.state, StackState::Paused | StackState::WaitingApproval) {
        state_label(s.state)
    } else if s.waiting_ci.is_some() {
        ("CI 대기", Tone::Accent)
    } else {
        state_label(s.state)
    };
    let sync = if s.in_sync { ("마지막 커밋과 같음", Tone::Ok) } else { ("마지막 커밋과 다름", Tone::Warn) };
    // 서버가 저장소를 아직 읽지 못했으면 비교할 커밋이 없다.
    let waiting_repo = s.state == StackState::WaitingRepo && !s.deploying;
    let mut tags: Vec<(&str, Tone)> = Vec::new();
    if let Some(mode) = mode_label(s.mode) {
        tags.push((mode, Tone::Neutral));
    }
    tags.push((st_text, st_tone));
    if !waiting_repo {
        tags.push(sync);
    }
    y = pills(ui, x, y, &tags);
    // 서버가 저장소를 읽으려면 사용자가 배포 키를 GitHub 에 등록해야 한다 (v0.5).
    if let Some(key) = s.deploy_key.as_deref().filter(|k| !k.trim().is_empty()) {
        y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, "서버가 아직 이 저장소를 읽지 못했습니다. 아래 배포 키를 GitHub에 등록하세요. 'Allow write access'는 체크하지 않습니다.");
        y = group(ui, x, y, w, Some("배포 키 (읽기 전용)"), &[f("공개 키", key.to_string()).mono().copy()]);
        if let Some(repo) = &s.repo {
            ui.button_auto(x, y - 6.0, "GitHub에 배포 키 등록", Btn::Primary, Action::OpenDeployKeys(repo.clone()), true);
            y += 26.0 + 24.0;
        }
    }
    let controls = app.has_controls();
    let open = |op: StackOp| Action::StackOpOpen(op, s.name.clone());
    // 관리자의 승인을 기다리는 배포 (v0.10). 승인은 서버가 기다리는 그 커밋 하나에 대한 것이다.
    if let Some(ap) = s.approval.as_ref().filter(|a| a.pending_commit().is_some()) {
        let who = match ap.approvers.as_deref().filter(|a| !a.is_empty()) {
            Some(list) => list.join(", "),
            None => "admin 계정".to_string(),
        };
        let since = ap.since.as_deref().map(|t| format!(" · {}", fmt_relative_str(t))).unwrap_or_default();
        y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, &format!("승인 대기 · {}{since} · 승인자 {who}", short_hash(ap.commit.as_deref().unwrap_or(""))));
        if controls {
            let bw = ui.button_auto(x, y - 6.0, "승인…", Btn::Primary, open(StackOp::Approve), true);
            ui.button_auto(x + bw + 8.0, y - 6.0, "거부…", Btn::Secondary, open(StackOp::Reject), true);
            y += 26.0 + 24.0;
        }
    }
    if let Some(p) = &s.paused {
        let mut text = "배포 일시정지".to_string();
        for part in [p.reason.as_deref(), p.by.as_deref()].into_iter().flatten().filter(|v| !v.trim().is_empty()) {
            text.push_str(&format!(" · {part}"));
        }
        if let Some(at) = &p.at {
            text.push_str(&format!(" · {}", fmt_relative_str(at)));
        }
        y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, &text);
    }
    // 스택에 보내는 요청. 실패했거나 건너뛴 마지막 커밋은 한 번 더 시도하게 할 수 있다(서명 때문에 거부된 것은 아니다).
    // 일시정지·재개·되돌리기는 0.10 서버부터 받는다. 배포하는 스택(enforce)에만 뜻이 있다.
    let mut bx = x;
    if app.remote_stacks().is_some() && !s.deploying && s.last_deploy.as_ref().is_some_and(|d| matches!(d.result, DeployResult::Failed | DeployResult::Skipped)) {
        bx += ui.button_auto(bx, y - 6.0, "재배포…", Btn::Secondary, Action::StackRedeployOpen(s.name.clone()), true) + 8.0;
    }
    if controls && s.mode == Mode::Enforce {
        if s.paused.is_some() {
            bx += ui.button_auto(bx, y - 6.0, "재개…", Btn::Secondary, open(StackOp::Resume), true) + 8.0;
        } else {
            bx += ui.button_auto(bx, y - 6.0, "일시정지…", Btn::Secondary, open(StackOp::Pause), true) + 8.0;
        }
        if app.status.as_ref().is_some_and(|st| st.remote_rollback) && !s.rollback_to.is_empty() && !s.deploying {
            bx += ui.button_auto(bx, y - 6.0, "되돌리기…", Btn::Secondary, open(StackOp::Rollback), true) + 8.0;
        }
    }
    if bx > x {
        y += 26.0 + 24.0;
    }
    // 저장소의 signet.config.toml 로 연 주소. 서버가 준 값이라 https 주소로 쓸 수 있는 것만 링크로 보여 준다.
    let mut urls: Vec<String> = Vec::new();
    for u in s.url.iter().cloned().chain(s.hosts.iter().filter(|h| settings::valid_host(h)).map(|h| format!("https://{h}"))) {
        if settings::valid_https_url(&u) && !urls.iter().any(|v| v.trim_end_matches('/') == u.trim_end_matches('/')) {
            urls.push(u);
        }
    }
    if !urls.is_empty() {
        let links: Vec<F> = urls.iter().enumerate().map(|(i, u)| f(if i == 0 { "주소" } else { "다른 주소" }, u.trim_start_matches("https://")).link(u)).collect();
        y = group(ui, x, y, w, None, &links);
    }
    match app.unknown_tip(s) {
        Some(true) => {
            y = banner(ui, x, y, w, Tone::Danger, glyph::ERROR, "낯선 커밋입니다. 내 키로 서명됐는데 이 PC의 서명 기록에 없습니다. 키가 다른 곳에서 쓰였을 수 있습니다.");
        }
        Some(false) => {
            y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, "마지막 커밋은 이 PC에서 서명한 커밋이 아닙니다.");
        }
        None => {
            if s.github_tip.is_some() {
                y = banner(ui, x, y, w, Tone::Ok, glyph::COMPLETED, "마지막 커밋은 이 PC에서 서명했습니다.");
            }
        }
    }
    let mut tip = vec![f("제목", s.github_tip_subject.clone().unwrap_or_else(|| "알 수 없음".into())).wrap()];
    if let Some(c) = &s.github_tip {
        tip.push(f("커밋", c.clone()).mono().copy());
    }
    tip.push(f("서버 확인 시각", when(&s.github_tip_seen_at)));
    y = group(ui, x, y, w, Some("GitHub 마지막 커밋"), &tip);

    let mut sig = vec![f("상태", sig_text).pill(sig_tone)];
    if let Some(p) = &s.signature.principal {
        sig.push(f("등록 이름", p.clone()));
    }
    if let Some(fp) = &s.signature.fingerprint {
        let mine = app.key.as_ref().is_some_and(|k| &k.fingerprint == fp);
        sig.push(f(if mine { "지문 (이 PC의 키)" } else { "지문" }, fp.clone()).mono().copy());
    }
    if let Some(k) = s.signature.kind {
        sig.push(f("종류", match k {
            SigKind::Ssh => "SSH",
            SigKind::Pgp => "PGP (GitHub 웹에서 만든 커밋 등)",
            SigKind::Unknown => "알 수 없음",
        }));
    }
    // 서명은 유효하지만 이 스택에 허락되지 않은 서명자일 때 서버가 적어 주는 까닭 (v0.10).
    if let Some(note) = &s.signature.note {
        sig.push(f("판정", note.clone()).wrap());
    }
    if let Some(list) = s.signers.as_deref().filter(|l| !l.is_empty()) {
        sig.push(f("허락된 서명자", list.join(", ")).wrap());
    }
    y = group(ui, x, y, w, Some("서명"), &sig);

    let mut dep = vec![match &s.deployed_commit {
        Some(c) => f("배포된 커밋", c.clone()).mono().copy(),
        None => f("배포된 커밋", "알 수 없음"),
    }];
    dep.push(f("배포 시각", match &s.deployed_at {
        Some(_) => when(&s.deployed_at),
        None if s.deployed_commit.is_none() => "배포한 적 없음".into(),
        None => "기록 없음 (Signet 설치 전 배포)".into(),
    }));
    let ci = match s.ci.total {
        Some(n) => format!("{} · 검사 {n}개", ci_label(s.ci.state)),
        None => ci_label(s.ci.state).to_string(),
    };
    dep.push(f("CI (참고용)", ci));
    if let Some(wait) = &s.waiting_ci {
        dep.push(f("CI 대기", match wait.as_str() {
            "pending" => "검사가 끝나기를 기다리는 중".to_string(),
            "none" => "검사가 아직 시작되지 않음".to_string(),
            "unknown" => "검사 상태를 알 수 없음".to_string(),
            other => other.to_string(),
        }));
    }
    if s.managed {
        dep.push(f("등록", "앱에서 추가한 스택"));
    }
    if let Some(g) = &s.group {
        dep.push(f("묶음", g.clone()));
    }
    if let Some(ap) = &s.approval {
        dep.push(f("승인", match ap.approvers.as_deref().filter(|a| !a.is_empty()) {
            Some(list) => format!("받음 · 승인자 {}", list.join(", ")),
            None => "받음 · 승인자 admin 계정".to_string(),
        }));
    }
    y = group(ui, x, y, w, Some("배포"), &dep);

    let mine: Vec<&Deploy> = app.deploys.iter().filter(|d| d.stack.as_deref() == Some(s.name.as_str())).collect();

    // signet 이 내린 마지막 판정 (v0.4). 기록 목록에 같은 번호가 있으면 거기서 더 가져온다.
    if let Some(ld) = &s.last_deploy {
        let (label, tone) = deploy_result_label(ld.result);
        let rec = mine.iter().find(|d| d.id == ld.id);
        let mut last = vec![f("결과", label).pill(tone)];
        if let Some(r) = &ld.reason {
            last.push(f("사유", r.clone()).wrap());
        }
        if let Some(step) = &ld.failed_step {
            last.push(f("멈춘 단계", step.clone()));
        }
        if let Some(c) = &ld.commit {
            last.push(f("커밋", c.clone()).mono().copy());
        }
        last.push(f("끝난 시각", when(&ld.finished_at)));
        if let Some(d) = rec {
            let took = match (d.started_at.as_deref().and_then(parse_utc), d.finished_at.as_deref().and_then(parse_utc)) {
                (Some(a), Some(b)) if b >= a => Some(fmt_secs((b - a) as f64)),
                _ => None,
            };
            if let Some(took) = took {
                last.push(f("걸린 시간", took));
            }
            if let Some(who) = &d.signer {
                last.push(f("서명한 키", who.clone()));
            }
            if d.manual {
                last.push(f("실행", "서버에서 직접 실행한 배포"));
            }
            if let Some(by) = &d.approved_by {
                let via = match d.approved_via.as_deref() {
                    Some("session") => " · 앱",
                    Some("web") => " · 웹",
                    Some("server") => " · 서버 명령",
                    _ => "",
                };
                last.push(f("승인", format!("{by}{via}")));
            }
            if d.rollback {
                last.push(f("되돌리기", d.rollback_by.clone().unwrap_or_else(|| "이전 배포본으로 되돌림".into())).wrap());
            }
        }
        y = group(ui, x, y, w, Some("마지막 배포"), &last);
        if let Some(d) = rec.filter(|d| !d.steps.is_empty()) {
            let longest = d.steps.iter().filter_map(|st| st.seconds).fold(0.0, f64::max);
            let rows: Vec<Meter> = d
                .steps
                .iter()
                .map(|st| Meter {
                    label: st.name.clone(),
                    value: st.seconds.map(fmt_secs).unwrap_or_default(),
                    frac: if longest > 0.0 { (st.seconds.unwrap_or(0.0) / longest) as f32 } else { 0.0 },
                    tone: match st.ok {
                        Some(true) => Tone::Ok,
                        Some(false) => Tone::Danger,
                        None => Tone::Neutral,
                    },
                    mono: false,
                })
                .collect();
            y = meters(ui, x, y, w, Some("배포 단계"), &rows);
        }
        ui.button_auto(x, y - 6.0, "배포 로그 보기", Btn::Secondary, Action::OpenDeployLog(ld.id.clone()), true);
        y += 26.0 + 24.0;
    }

    let recent: Vec<F> = mine
        .iter()
        .take(5)
        .map(|d| {
            let (result, _) = deploy_result_label(d.result);
            let label = d.finished_at.as_deref().map(fmt_local_str).unwrap_or_else(|| "시각 없음".into());
            let why = d.reason.as_deref().map(|r| format!(" ({r})")).unwrap_or_default();
            f(&label, format!("{}  {} · {result}{why}", short_hash(d.commit.as_deref().unwrap_or("")), d.subject.as_deref().unwrap_or(""))).log(&d.id)
        })
        .collect();
    y = group(ui, x, y, w, Some("최근 배포 기록"), &recent);
    if app.remote_stacks().is_some() {
        ui.button_auto(x, y - 6.0, "스택 제외…", Btn::Secondary, Action::StackRemoveOpen(s.name.clone()), true);
        y += 26.0 + 24.0;
    }
    y
}

fn event_detail(ui: &mut Ui, e: &Event, x: f32, mut y: f32, w: f32) -> f32 {
    let (g, tone, sev) = severity_look(e.severity);
    y = header(ui, x, y, w, g, tone, &e.title, &format!("{} · {}", fmt_local_str(&e.at), fmt_relative_str(&e.at)));
    y = pills(ui, x, y, &[(sev, tone), (&e.kind, Tone::Neutral)]);
    let dns = e.kind == "dns_missing";
    if dns {
        y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, "이 이름의 DNS 레코드가 없습니다. DNS에 레코드를 추가한 뒤 배포 화면에서 재배포하세요.");
    }
    let mut fields = Vec::new();
    if !e.detail.is_empty() {
        fields.push(f(if dns { "호스트 이름" } else { "내용" }, e.detail.clone()).wrap());
    }
    for (k, v) in &e.extra {
        let value = match v {
            serde_json::Value::String(s) => s.clone(),
            serde_json::Value::Null => continue,
            other => other.to_string(),
        };
        let fl = match k.as_str() {
            "stack" => f("스택", value),
            "repo" => f("저장소", value),
            "deploy_key" => f("배포 키", value).mono().copy(),
            "commit" => f("커밋", value).mono().copy(),
            "signature" => f("서명", match value.as_str() {
                "valid" => "유효".to_string(),
                "none" => "없음".to_string(),
                "untrusted" => "허용되지 않은 키".to_string(),
                _ => value,
            }),
            "container" => f("컨테이너", value),
            "deploy_id" => f("배포 번호", value).mono().copy(),
            "ip" => f("IP", value).mono().copy(),
            "backup" => f("백업", value),
            "principal" => f("등록 이름", value),
            "fingerprint" => f("지문", value).mono().copy(),
            other => f(other, value).wrap(),
        };
        fields.push(fl);
    }
    y = group(ui, x, y, w, None, &fields);
    group(ui, x, y, w, None, &[f("알림 번호", e.id.clone()).mono(), f("시각 (UTC)", e.at.clone()).mono()])
}

fn sign_detail(ui: &mut Ui, app: &App, r: &SignRecord, x: f32, mut y: f32, w: f32) -> f32 {
    let tone = outcome_tone(r.outcome);
    let title = if r.subject.is_empty() { "(제목 없음)" } else { &r.subject };
    y = header(ui, x, y, w, if r.kind == signet::signlog::Kind::Tag { glyph::TAG } else { glyph::SIGN }, tone, title, &format!("{} · {}", r.kind.label(), folder_name(&r.repo)));
    let mut ps = vec![(r.outcome.label(), tone)];
    let seen = r.object.as_ref().and_then(|o| app.status.as_ref()?.stacks.iter().find(|s| s.github_tip.as_ref() == Some(o)));
    if seen.is_some() {
        ps.push(("서버에서 확인됨", Tone::Accent));
    }
    y = pills(ui, x, y, &ps);
    y = group(
        ui,
        x,
        y,
        w,
        None,
        &[
            f("저장소", r.repo.clone()).copy(),
            f("브랜치", r.branch.clone().unwrap_or_else(|| "분리된 HEAD".into())),
            f("제목", title).wrap(),
        ],
    );
    let mut g2 = vec![match &r.object {
        Some(o) => f("서명된 해시", o.clone()).mono().copy(),
        None => f("서명된 해시", if r.outcome == Outcome::Signed { "알 수 없음" } else { "없음" }),
    }];
    if let Some(fp) = &r.fingerprint {
        g2.push(f("서명한 키", fp.clone()).mono().copy());
    }
    g2.push(f("시각", format!("{} · {}", fmt_local_str(&r.at), fmt_relative_str(&r.at))));
    if let Some(s) = seen {
        g2.push(f("서버", format!("{} 스택의 마지막 커밋", s.name)));
    }
    group(ui, x, y, w, None, &g2)
}

fn local_key_detail(ui: &mut Ui, app: &App, x: f32, mut y: f32, w: f32) -> f32 {
    let registered = app.key_registered();
    let tone = match registered {
        Some(true) => Tone::Ok,
        Some(false) => Tone::Warn,
        None => Tone::Neutral,
    };
    let name = app.key_name();
    y = header(ui, x, y, w, glyph::KEY, tone, "이 PC의 키", if name.is_empty() { "없음" } else { &name });
    let lock = if app.unlocked() { ("잠금 해제됨", Tone::Ok) } else { ("잠김", Tone::Neutral) };
    let reg = match (registered, &app.conn) {
        (Some(true), _) => ("서버에 등록됨", Tone::Ok),
        (Some(false), _) => ("서버 미등록", Tone::Warn),
        (None, Conn::NoToken) => ("서버 미등록", Tone::Neutral),
        (None, _) => ("등록 여부 확인 중", Tone::Neutral),
    };
    y = pills(ui, x, y, &[lock, reg]);
    if let Some(e) = &app.key_error {
        y = banner(ui, x, y, w, Tone::Danger, glyph::ERROR, &format!("키를 읽지 못했습니다: {e}"));
    }
    if app.key_no_passphrase {
        y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, "이 키에는 암호가 없습니다. 키 파일만 있으면 누구나 서명할 수 있으니 암호가 있는 키로 바꾸세요.");
    }
    if app.conn == Conn::Unauthorized {
        y = banner(ui, x, y, w, Tone::Danger, glyph::ERROR, "토큰 확인 필요. 토큰이 폐기됐거나 맞지 않습니다. 같은 키로 다시 등록하면 새 토큰을 받습니다.");
    }
    let mut fields = Vec::new();
    if !app.settings.key_path.is_empty() {
        fields.push(f("개인 키 파일", app.settings.key_path.clone()).copy());
    }
    if let Some(k) = &app.key {
        fields.push(f("지문", k.fingerprint.clone()).mono().copy());
        fields.push(f("종류", k.key_type.clone()));
        if !k.comment.is_empty() {
            fields.push(f("설명", k.comment.clone()));
        }
        fields.push(f("공개 키", k.public_line.clone()).mono().copy());
    }
    if !app.settings.device_name.is_empty() {
        fields.push(f("기기 이름", app.settings.device_name.clone()));
    }
    y = group(ui, x, y, w, None, &fields);

    let mut bx = x;
    if app.key.is_some() {
        let label = if app.conn == Conn::NoToken { "서버에 등록" } else { "토큰 다시 받기" };
        bx += ui.button_auto(bx, y, label, Btn::Primary, Action::Reenroll, true) + 10.0;
    }
    ui.button_auto(bx, y, if app.settings.key_path.is_empty() { "키 설정" } else { "키 바꾸기" }, Btn::Secondary, Action::ChangeKey, true);
    y += 48.0;
    y + ui.text_wrap(x + 2.0, y, w - 4.0, "등록한 키는 서버에서만 지울 수 있습니다.", font(12.0), ui.t.text3) + 8.0
}

fn signer_detail(ui: &mut Ui, app: &App, i: usize, x: f32, mut y: f32, w: f32) -> f32 {
    let Some(s) = app.signers.as_ref().and_then(|v| v.get(i)) else { return y };
    let mine = app.key.as_ref().is_some_and(|k| k.fingerprint == s.fingerprint);
    y = header(ui, x, y, w, glyph::FINGERPRINT, if mine { Tone::Accent } else { Tone::Neutral }, &s.principal, "배포가 허용된 키");
    y = pills(ui, x, y, &[if mine { ("이 PC의 키", Tone::Accent) } else { ("다른 기기의 키", Tone::Neutral) }]);
    let mut fields = vec![f("등록 이름", s.principal.clone()), f("지문", s.fingerprint.clone()).mono().copy()];
    if let Some(k) = &s.key_type {
        fields.push(f("종류", k.clone()));
    }
    if let Some(c) = s.comment.as_ref().filter(|c| !c.is_empty()) {
        fields.push(f("설명", c.clone()));
    }
    group(ui, x, y, w, None, &fields)
}

// ───────────────────────── 개요 ─────────────────────────

pub(crate) fn section_title(ui: &mut Ui, x: f32, y: f32, w: f32, s: &str) -> f32 {
    ui.text(Rect::new(x + 2.0, y, w, 18.0), s, font(12.0).semibold(), ui.t.text3);
    y + 26.0
}

fn overview(ui: &mut Ui, app: &App, r: Rect) {
    let t = ui.t;
    let off = ui.scroll_begin(ScrollId::Page, r);
    // 넓은 창에서는 두 단으로 나눈다: 왼쪽에 잠금·경고·배포, 오른쪽에 서버. 서버 정보가 없으면 나눌 것이 없다.
    let two = app.status.is_some() && r.w - 72.0 >= TWO_COL_MIN;
    let (x, full) = column(r, 36.0, if two { 1360.0 } else { 820.0 });
    let w = if two { ((full - COL_GAP) * 0.58).round() } else { full };
    let (side_x, side_w) = (x + w + COL_GAP, full - w - COL_GAP);
    let mut y = r.y + 10.0 - off;

    ui.text(Rect::new(x, y, 300.0, 30.0), "개요", font(22.0).bold(), t.text);
    ui.icon_button(Rect::new(x + full - 30.0, y, 30.0, 30.0), glyph::REFRESH, Action::Refresh);
    y += 48.0;
    let top = y;

    // 잠금 상태
    let unlocked = app.unlocked();
    let hero = Rect::new(x, y, w, 66.0);
    ui.fill_round(hero, 12.0, t.card);
    ui.stroke_round(hero, 12.0, t.border, 1.0);
    ui.icon_tile(Rect::new(x + 14.0, y + 12.0, 42.0, 42.0), if unlocked { glyph::UNLOCK } else { glyph::LOCK }, if unlocked { Tone::Ok } else { Tone::Neutral });
    let title = if app.settings.key_path.is_empty() {
        "서명 키가 없습니다"
    } else if unlocked {
        "키가 풀려 있습니다"
    } else {
        "키가 잠겨 있습니다"
    };
    ui.text(Rect::new(x + 72.0, y, w - 246.0, 66.0), title, font(16.0).bold(), t.text);
    if !app.settings.key_path.is_empty() {
        let label = if unlocked { "지금 잠그기" } else { "잠금 해제" };
        let bw = ui.measure(label, font(13.0).semibold()) + 32.0;
        ui.button(Rect::new(hero.right() - bw - 16.0, y + 16.0, bw, 34.0), label, if unlocked { Btn::Secondary } else { Btn::Primary }, Action::ToggleLock, true);
    }
    y += 66.0 + 26.0;

    // 경고
    y = section_title(ui, x, y, w, "경고");
    let issues = app.issues();
    if issues.is_empty() {
        let card = Rect::new(x, y, w, 54.0);
        ui.fill_round(card, 10.0, t.card);
        ui.stroke_round(card, 10.0, t.border, 1.0);
        ui.icon(Rect::new(x + 14.0, y + 15.0, 24.0, 24.0), glyph::COMPLETED, 16.0, t.ok);
        ui.text(Rect::new(x + 48.0, y, w - 60.0, 54.0), "경고가 없습니다.", font(13.5), t.text);
        y += 54.0;
    } else {
        let heights: Vec<f32> = issues.iter().map(|i| ui.wrap_height(&i.text, font(13.5), w - 96.0).max(20.0) + 26.0).collect();
        let total: f32 = heights.iter().sum();
        let card = Rect::new(x, y, w, total);
        ui.fill_round(card, 10.0, t.card);
        ui.stroke_round(card, 10.0, t.border, 1.0);
        for (i, issue) in issues.iter().enumerate() {
            let ir = Rect::new(x, y, w, heights[i]);
            if issue.nav.is_some() && ui.hover(ir) {
                ui.fill_round(ir.inset(3.0), 7.0, t.hover);
            }
            let (fg, _) = ui.tone(issue.tone);
            let g = match issue.tone {
                Tone::Danger => glyph::ERROR,
                Tone::Warn => glyph::WARNING,
                _ => glyph::INFO,
            };
            ui.icon(Rect::new(x + 14.0, y + 12.0, 24.0, 24.0), g, 15.0, fg);
            ui.text_wrap(x + 48.0, y + 13.0, w - 96.0, &issue.text, font(13.5), t.text);
            if let Some(v) = issue.nav {
                ui.icon(Rect::new(ir.right() - 36.0, y, 24.0, heights[i]), glyph::FORWARD, 12.0, t.text3);
                ui.hit(ir, Action::Nav(v));
            }
            y += heights[i];
            if i + 1 < issues.len() {
                ui.hline(x + 16.0, y, w - 32.0, t.border);
            }
        }
    }
    y += 26.0;

    // 배포
    if let Some(st) = &app.status {
        y = section_title(ui, x, y, w, "배포");
        let cols = if w > 640.0 { 3 } else { 2 };
        let gap = 12.0;
        let cw = (w - gap * (cols as f32 - 1.0)) / cols as f32;
        for (i, s) in st.stacks.iter().enumerate() {
            let cx = x + (i % cols) as f32 * (cw + gap);
            let cy = y + (i / cols) as f32 * (112.0 + gap);
            let card = Rect::new(cx, cy, cw, 112.0);
            ui.fill_round(card, 10.0, t.card);
            ui.stroke_round(card, 10.0, t.border, 1.0);
            if ui.hover(card) {
                ui.fill_round(card, 10.0, t.text.alpha(0.03));
            }
            ui.text(Rect::new(cx + 16.0, cy + 13.0, cw - 32.0, 20.0), &s.name, font(14.5).bold(), t.text);
            ui.text(Rect::new(cx + 16.0, cy + 34.0, cw - 32.0, 17.0), &format!("{} · {}", s.repo.as_deref().unwrap_or("?"), s.branch.as_deref().unwrap_or("?")), font(12.0), t.text2);
            let (label, tone) = sig_label(s.signature.status);
            let pw = ui.pill(cx + 16.0, cy + 60.0, label, tone);
            let (sl, stone) = stack_state(s);
            ui.pill(cx + 22.0 + pw, cy + 60.0, sl, stone);
            let tip = s.github_tip.as_deref().map(short_hash).unwrap_or("—");
            ui.text(Rect::new(cx + 16.0, cy + 86.0, cw - 32.0, 16.0), &format!("{tip}  {}", s.github_tip_seen_at.as_deref().map(fmt_relative_str).unwrap_or_default()), font(11.5).mono(), t.text3);
            ui.hit(card, Action::Nav(View::Stacks));
        }
        let rows = st.stacks.len().div_ceil(cols).max(1);
        y += rows as f32 * (112.0 + gap) + 14.0;

        // 서버: 수치로 나타낼 수 있는 것은 막대로, 나머지는 항목으로.
        let (sx, sw, mut sy) = if two { (side_x, side_w, top) } else { (x, w, y) };
        let host = st.host.as_ref();

        let disks: Vec<Meter> = host
            .map(|h| h.disk.as_slice())
            .unwrap_or_default()
            .iter()
            .map(|d| {
                let used = d.used_pct.unwrap_or(0.0);
                let free = d.free_gb.map(|g| format!(" · 여유 {}", fmt_gb(g))).unwrap_or_default();
                Meter {
                    label: d.mount.clone(),
                    value: match d.used_pct {
                        Some(p) => format!("{}%{free}", p.round()),
                        None => format!("?{free}"),
                    },
                    frac: (used / 100.0) as f32,
                    tone: if used >= 90.0 { Tone::Danger } else if used >= 80.0 { Tone::Warn } else { Tone::Accent },
                    mono: true,
                }
            })
            .collect();
        sy = meters(ui, sx, sy, sw, Some("디스크 사용량"), &disks);

        let mut gauges = Vec::new();
        if let Some(c) = &st.containers {
            if let (Some(run), Some(n)) = (c.running, c.total) {
                gauges.push(Meter {
                    label: "컨테이너".into(),
                    value: format!("{run} / {n} 실행 중"),
                    frac: if n > 0 { run as f32 / n as f32 } else { 0.0 },
                    tone: if c.unhealthy.is_empty() { Tone::Ok } else { Tone::Warn },
                    mono: false,
                });
            }
        }
        if let Some(u) = host.and_then(|h| h.ups.as_ref()) {
            let (status, tone) = match u.status {
                UpsStatus::Online => ("전원 연결", if u.low_battery { Tone::Warn } else { Tone::Ok }),
                UpsStatus::OnBattery => ("배터리 사용 중", if u.low_battery { Tone::Danger } else { Tone::Warn }),
                UpsStatus::Unknown => ("알 수 없음", Tone::Neutral),
            };
            let charge = u.charge_pct.map(|c| format!("{}%", c.round())).unwrap_or_else(|| "?".into());
            let runtime = u.runtime_s.map(|s| format!(" · 약 {}분", s / 60)).unwrap_or_default();
            gauges.push(Meter {
                label: format!("UPS · {status}"),
                value: format!("{charge}{runtime}"),
                frac: (u.charge_pct.unwrap_or(0.0) / 100.0) as f32,
                tone,
                mono: false,
            });
        }
        sy = meters(ui, sx, sy, sw, Some("서버"), &gauges);
        if !gauges.is_empty() {
            sy -= 8.0;
        }

        let mut fields = Vec::new();
        if let Some(c) = &st.containers {
            if !c.unhealthy.is_empty() {
                fields.push(f("비정상 컨테이너", c.unhealthy.join(", ")).wrap());
            } else if c.running.is_none() || c.total.is_none() {
                fields.push(f("컨테이너", "알 수 없음"));
            }
        }
        if let Some(h) = host {
            if let Some(u) = &h.updates {
                let fmt = |n: Option<i64>| n.map(|n| n.to_string()).unwrap_or_else(|| "?".into());
                fields.push(f("업데이트", format!("대기 {}건 · 보안 {}건{}", fmt(u.pending), fmt(u.security), if h.reboot_required { " · 재부팅 필요" } else { "" })));
            } else if h.reboot_required {
                fields.push(f("업데이트", "재부팅 필요"));
            }
            if let Some(c) = &h.cert_expires_at {
                let days = parse_utc(c).map(|t| (t - now_unix()) / 86400);
                fields.push(f("인증서 만료", match days {
                    Some(d) => format!("{} · {d}일 남음", fmt_local_str(c)),
                    None => c.clone(),
                }));
            }
            if !h.ssh_banned.is_empty() {
                let ips: Vec<&str> = h.ssh_banned.iter().filter_map(|v| v.as_str()).take(4).collect();
                let more = if ips.is_empty() { String::new() } else { format!(" · {}", ips.join(", ")) };
                fields.push(f("SSH 차단", format!("{}건{more}", h.ssh_banned.len())).wrap());
            }
        }
        for (name, b) in &st.backups {
            let result = match b.last_result {
                signet::api::BackupResult::Ok => "정상",
                signet::api::BackupResult::Stale => "오래됨",
                signet::api::BackupResult::Unknown => "알 수 없음",
            };
            fields.push(f(&format!("백업 {name}"), format!("{result} · 마지막 성공 {}", b.last_ok_at.as_deref().map(fmt_relative_str).unwrap_or_else(|| "없음".into()))));
        }
        if let Some(v) = &st.server_version {
            let c = v.commit.as_deref().map(short_hash).unwrap_or("?");
            let installed = v.installed_at.as_deref().map(|t| format!(" · {} 설치", fmt_relative_str(t))).unwrap_or_default();
            fields.push(f("서버 버전", format!("{c}{}{installed}", if v.dirty { " (커밋되지 않은 변경 포함)" } else { "" })));
        }
        y = y.max(group(ui, sx, sy, sw, if gauges.is_empty() { Some("서버") } else { None }, &fields));
    }
    ui.scroll_end(ScrollId::Page, r, y + off - r.y + 16.0);
}

// ───────────────────────── 설정 ─────────────────────────

pub(crate) const SET_ROW: f32 = 62.0;

/// 여럿 중 하나를 고르는 단추 묶음. 오른쪽 끝을 `right` 에 맞춘다.
pub(crate) fn segmented(ui: &mut Ui, right: f32, y: f32, seg_w: f32, opts: &[(&str, bool, Action)]) {
    let t = ui.t;
    let n = opts.len() as f32;
    let seg = Rect::new(right - seg_w * n - 6.0, y, seg_w * n + 6.0, 32.0);
    ui.fill_round(seg, 8.0, t.neutral_soft);
    for (i, (label, on, action)) in opts.iter().enumerate() {
        let sr = Rect::new(seg.x + 3.0 + i as f32 * seg_w, seg.y + 3.0, seg_w, 26.0);
        if *on {
            ui.fill_round(sr, 6.0, t.card);
            ui.stroke_round(sr, 6.0, t.border, 1.0);
        } else if ui.hover(sr) {
            ui.fill_round(sr, 6.0, t.text.alpha(0.05));
        }
        ui.text_aligned(sr, label, if *on { font(12.5).semibold() } else { font(12.5) }, if *on { t.accent } else { t.text2 }, Align::Center);
        ui.hit(sr, action.clone());
    }
}

/// 설정 한 줄의 왼쪽(제목·설명)을 그리고 줄의 자리를 돌려준다.
pub(crate) fn set_row(ui: &mut Ui, x: f32, y: f32, w: f32, right_w: f32, title: &str, desc: &str) -> Rect {
    let t = ui.t;
    ui.text(Rect::new(x + 18.0, y + 12.0, w - 36.0 - right_w, 20.0), title, font(13.5).semibold(), t.text);
    ui.text(Rect::new(x + 18.0, y + 33.0, w - 36.0 - right_w, 17.0), desc, font(12.0), t.text2);
    Rect::new(x, y, w, SET_ROW)
}

/// 빠진 프로그램을 설치하는 단추의 이름. 무엇을 하는지 알 수 있게 방법을 붙인다.
pub(crate) fn install_label(d: &deps::Report, dep: deps::Dep) -> &'static str {
    match dep {
        deps::Dep::Git if d.winget => "설치 (winget)",
        deps::Dep::Git => "내려받기",
        deps::Dep::OpenSsh if d.ssh.health == deps::Health::Missing => "설치 (관리자)",
        deps::Dep::OpenSsh => "내려받기",
    }
}

/// 한 프로그램의 상태를 한 줄로.
pub(crate) fn dep_desc(dep: deps::Dep, tool: &deps::Tool) -> String {
    let min = match dep {
        deps::Dep::Git => deps::GIT_MIN,
        deps::Dep::OpenSsh => deps::SSH_MIN,
    };
    match tool.health {
        deps::Health::Ok => {
            let ver = tool.version.as_deref().map(|v| format!("{v} 판")).unwrap_or_else(|| "판 알 수 없음".into());
            match (&tool.path, dep) {
                (Some(p), _) => format!("{ver} · {p}"),
                (None, deps::Dep::Git) => format!("{ver} · PATH의 git"),
                (None, deps::Dep::OpenSsh) => ver,
            }
        }
        deps::Health::Missing => match dep {
            deps::Dep::Git => "설치돼 있지 않습니다. 커밋 서명을 git에 등록할 수 없습니다".into(),
            deps::Dep::OpenSsh => "Windows 기능 'OpenSSH 클라이언트'가 없습니다. 키를 만들거나 서명할 수 없습니다".into(),
        },
        deps::Health::TooOld => format!("{} 판은 SSH 서명을 하지 못합니다. {}.{} 이상이 필요합니다", tool.version.as_deref().unwrap_or("지금"), min.0, min.1),
    }
}

/// 설정의 "필요한 프로그램": git 과 OpenSSH 가 있는지, 판이 맞는지. 빠졌으면 설치 단추.
fn deps_section(ui: &mut Ui, app: &App, x: f32, mut y: f32, w: f32) -> f32 {
    y = section_title(ui, x, y, w, "필요한 프로그램");
    let Some(d) = &app.deps else {
        set_card(ui, x, y, w, 1);
        set_row(ui, x, y, w, 0.0, "확인하는 중", "git과 OpenSSH를 찾고 있습니다");
        return y + SET_ROW + 26.0;
    };
    set_card(ui, x, y, w, 2);
    for (dep, title) in [(deps::Dep::Git, "git"), (deps::Dep::OpenSsh, "OpenSSH (ssh-keygen)")] {
        let tool = d.tool(dep);
        let desc = dep_desc(dep, tool);
        if tool.ok() {
            let pw = ui.measure("정상", font(11.5).semibold()) + 16.0;
            let row = set_row(ui, x, y, w, pw + 18.0, title, &desc);
            ui.pill(row.right() - 18.0 - pw, y + 21.0, "정상", Tone::Ok);
        } else {
            let label = install_label(d, dep);
            let (pill, tone) = if tool.health == deps::Health::Missing { ("없음", Tone::Danger) } else { ("판 낮음", Tone::Danger) };
            let bw1 = ui.measure(label, font(13.0).semibold()) + 28.0;
            let bw2 = ui.measure("다시 확인", font(13.0).semibold()) + 28.0;
            let pw = ui.measure(pill, font(11.5).semibold()) + 16.0;
            let row = set_row(ui, x, y, w, bw1 + bw2 + pw + 36.0, title, &desc);
            let mut bx = row.right() - 18.0 - bw2;
            ui.button(Rect::new(bx, y + 15.0, bw2, 32.0), "다시 확인", Btn::Secondary, Action::DepsRecheck, true);
            bx -= 8.0 + bw1;
            ui.button(Rect::new(bx, y + 15.0, bw1, 32.0), label, Btn::Primary, Action::InstallDep(dep), true);
            ui.pill(bx - 10.0 - pw, y + 21.0, pill, tone);
        }
        y += SET_ROW;
    }
    y + 26.0
}

pub(crate) fn set_card(ui: &mut Ui, x: f32, y: f32, w: f32, rows: usize) {
    let card = Rect::new(x, y, w, rows as f32 * SET_ROW);
    ui.fill_round(card, 10.0, ui.t.card);
    ui.stroke_round(card, 10.0, ui.t.border, 1.0);
    for i in 1..rows {
        ui.hline(x + 18.0, y + i as f32 * SET_ROW, w - 36.0, ui.t.border);
    }
}

fn reg_text(s: &RegStatus) -> String {
    let cur = |v: &Option<String>| match v {
        Some(v) => format!("지금 값: {v}"),
        None => "지금 값: 없음 (git 기본값 ssh-keygen)".to_string(),
    };
    match s {
        RegStatus::Registered => "등록됨. 이 PC의 모든 저장소에 적용됩니다 (global)".into(),
        RegStatus::Displaced(v) => format!("등록 해제됨. 다른 프로그램이 값을 바꿨습니다. {}", cur(v)),
        RegStatus::NotRegistered(v) => format!("등록 안 됨. {}", cur(v)),
    }
}

fn settings_page(ui: &mut Ui, app: &App, r: Rect) {
    let t = ui.t;
    let off = ui.scroll_begin(ScrollId::Page, r);
    let (x, w) = column(r, 36.0, 760.0);
    let mut y = r.y + 10.0 - off;
    ui.text(Rect::new(x, y, 300.0, 30.0), "설정", font(22.0).bold(), t.text);
    y += 48.0;

    // 보안
    y = section_title(ui, x, y, w, "잠금");
    set_card(ui, x, y, w, 3);
    let row = set_row(ui, x, y, w, 292.0, "자동 잠금", "마지막 서명 뒤 이 시간이 지나면 잠급니다");
    let lock = app.settings.auto_lock_minutes;
    let opts = [(0, "안 함"), (5, "5분"), (15, "15분"), (60, "1시간"), (240, "4시간")].map(|(m, label)| (label, lock == m, Action::AutoLock(m)));
    segmented(ui, row.right() - 18.0, y + 15.0, 54.0, &opts);
    y += SET_ROW;
    let row = set_row(ui, x, y, w, 60.0, "화면을 잠그면 키도 잠금", "Win+L 등으로 화면이 잠길 때 함께 잠급니다");
    ui.toggle(row.right() - 58.0, y + 20.0, app.settings.lock_on_session_lock, Action::ToggleSessionLock);
    y += SET_ROW;
    let row = set_row(ui, x, y, w, 60.0, "절전에 들어가면 잠금", "PC가 절전 모드로 들어갈 때 함께 잠급니다");
    ui.toggle(row.right() - 58.0, y + 20.0, app.settings.lock_on_sleep, Action::ToggleSleepLock);
    y += SET_ROW + 26.0;

    y = deps_section(ui, app, x, y, w);

    // git 연동
    y = section_title(ui, x, y, w, "git 연동 (gpg.ssh.program)");
    if !app.git.loaded {
        set_card(ui, x, y, w, 1);
        set_row(ui, x, y, w, 0.0, "git 설정 불러오는 중", "잠시만 기다리세요");
        y += SET_ROW + 26.0;
    } else if !app.git.available {
        set_card(ui, x, y, w, 1);
        set_row(ui, x, y, w, 0.0, "git을 실행하지 못했습니다", "git이 설치돼 있고 PATH에 있는지 확인하세요");
        y += SET_ROW + 26.0;
    } else {
        set_card(ui, x, y, w, 2);
        let g = app.global_reg();
        let text = reg_text(&g);
        match g {
            RegStatus::Displaced(_) => {
                let row = set_row(ui, x, y, w, 230.0, "서명할 때 Signet 사용", &text);
                let pw = ui.measure("등록 해제됨", font(11.5).semibold()) + 16.0;
                ui.pill(row.right() - 18.0 - 96.0 - 10.0 - pw, y + 21.0, "등록 해제됨", Tone::Warn);
                ui.button(Rect::new(row.right() - 18.0 - 96.0, y + 15.0, 96.0, 32.0), "다시 등록", Btn::Primary, Action::GitGlobal(true), true);
            }
            _ => {
                let on = g == RegStatus::Registered;
                let row = set_row(ui, x, y, w, 60.0, "서명할 때 Signet 사용", &text);
                ui.toggle(row.right() - 58.0, y + 20.0, on, Action::GitGlobal(!on));
            }
        }
        y += SET_ROW;
        let state = app.signing_state();
        let desc = match state {
            SigningState::On => "켜짐. 커밋·태그에 이 키로 자동 서명합니다 (commit.gpgsign=true)".to_string(),
            SigningState::Off => "꺼짐. 키 설정은 남아 있어 git commit -S 로 한 번씩 서명할 수 있습니다".to_string(),
            SigningState::None => format!(
                "지금: gpg.format={} · commit.gpgsign={} · tag.gpgsign={}",
                app.git.format.as_deref().unwrap_or("없음"),
                app.git.commit_sign.as_deref().unwrap_or("없음"),
                app.git.tag_sign.as_deref().unwrap_or("없음")
            ),
        };
        // 오른쪽 단추: 켜져 있으면 [비활성화][제거], 꺼져 있으면 [켜기][제거], 설정이 없으면 [적용].
        let buttons: &[(&str, Btn, Action)] = match state {
            SigningState::On => &[("비활성화", Btn::Secondary, Action::GitDisableSigning), ("제거", Btn::Secondary, Action::GitRemoveSigning)],
            SigningState::Off => &[("켜기", Btn::Primary, Action::GitApplySigning), ("제거", Btn::Secondary, Action::GitRemoveSigning)],
            SigningState::None => &[("적용", Btn::Primary, Action::GitApplySigning)],
        };
        let bw = |ui: &mut Ui, label: &str| ui.measure(label, font(13.0).semibold()) + 28.0;
        let widths: Vec<f32> = buttons.iter().map(|(l, _, _)| bw(ui, l)).collect();
        let reserve = widths.iter().sum::<f32>() + 8.0 * (widths.len() as f32 - 1.0) + 18.0;
        let row = set_row(ui, x, y, w, reserve, "커밋 자동 서명 (global)", &desc);
        let mut bx = row.right() - 18.0;
        for ((label, kind, action), bw) in buttons.iter().zip(&widths).rev() {
            bx -= bw;
            ui.button(Rect::new(bx, y + 15.0, *bw, 32.0), label, *kind, action.clone(), !app.settings.key_path.is_empty());
            bx -= 8.0;
        }
        y += SET_ROW + 26.0;
    }

    // 화면
    y = section_title(ui, x, y, w, "화면");
    set_card(ui, x, y, w, 2);
    let row = set_row(ui, x, y, w, 250.0, "테마", "'시스템'은 Windows 설정을 따릅니다");
    let mode = app.settings.theme;
    let opts = [(ThemeMode::System, "시스템"), (ThemeMode::Light, "밝게"), (ThemeMode::Dark, "어둡게")].map(|(m, label)| (label, mode == m, Action::Theme(m)));
    segmented(ui, row.right() - 18.0, y + 15.0, 72.0, &opts);
    y += SET_ROW;
    set_row(ui, x, y, w, 0.0, "왼쪽 메뉴 너비", "메뉴 오른쪽 경계를 끌어서 조절합니다");
    y += SET_ROW + 26.0;

    // 알림 · 일반
    y = section_title(ui, x, y, w, "알림 · 시작 · 종료");
    set_card(ui, x, y, w, 3);
    let row = set_row(ui, x, y, w, 60.0, "정보 알림도 표시", "긴급과 주의는 항상 알립니다. 켜면 정보 알림도 Windows 알림으로 띄웁니다");
    ui.toggle(row.right() - 58.0, y + 20.0, app.settings.notify_info, Action::ToggleNotifyInfo);
    y += SET_ROW;
    let row = set_row(ui, x, y, w, 60.0, "Windows 시작 시 실행", "로그인하면 트레이에서 시작합니다. 키는 잠긴 상태입니다");
    ui.toggle(row.right() - 58.0, y + 20.0, app.autostart, Action::ToggleAutostart);
    y += SET_ROW;
    let desc = if app.settings.close_to_tray {
        "창을 닫아도 트레이에서 계속 실행합니다. 종료는 트레이 메뉴의 '끝내기'"
    } else {
        "창을 닫으면 앱이 종료되고 키가 잠깁니다. 다음 서명 때 다시 실행됩니다"
    };
    let row = set_row(ui, x, y, w, 60.0, "닫을 때 트레이로 최소화", desc);
    ui.toggle(row.right() - 58.0, y + 20.0, app.settings.close_to_tray, Action::ToggleCloseToTray);
    y += SET_ROW + 26.0;

    // 서버 · 자료
    y = section_title(ui, x, y, w, "서버 · 데이터");
    set_card(ui, x, y, w, 2);
    let token = match &app.conn {
        Conn::NoToken => "토큰 없음 (서버 미등록)",
        Conn::Unauthorized => "토큰이 폐기됐거나 맞지 않습니다",
        _ => "토큰은 Windows 자격 증명 관리자에 저장돼 있습니다",
    };
    let server = if app.settings.server_url.is_empty() { "서버 주소 없음" } else { app.settings.server_url.as_str() };
    let token = if settings::server_locked() { format!("{token} · 이 빌드에 고정된 주소") } else { token.to_string() };
    let row = set_row(ui, x, y, w, 130.0, server, &token);
    ui.button(Rect::new(row.right() - 18.0 - 100.0, y + 15.0, 100.0, 32.0), if app.conn == Conn::NoToken { "등록" } else { "다시 등록" }, Btn::Secondary, Action::Reenroll, app.key.is_some());
    y += SET_ROW;
    let dir = paths::data_dir().to_string_lossy().to_string();
    let row = set_row(ui, x, y, w, 120.0, "데이터 폴더", &dir);
    ui.button(Rect::new(row.right() - 18.0 - 92.0, y + 15.0, 92.0, 32.0), "폴더 열기", Btn::Secondary, Action::OpenDataDir, true);
    y += SET_ROW + 22.0;

    let about = format!(
        "Signet {} · 이 PC에서 직접 빌드한 실행 파일입니다. 자동 업데이트는 없습니다. 서명은 Windows OpenSSH가 처리합니다.{}",
        env!("CARGO_PKG_VERSION"),
        if app.settings.server_url.starts_with("http://") { " (테스트 서버 사용 중)" } else { "" }
    );
    y += ui.text_wrap(x + 2.0, y, w - 4.0, &about, font(12.0), t.text3);
    ui.scroll_end(ScrollId::Page, r, y + off - r.y + 28.0);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wrap_cols_counts_wide_chars_twice() {
        assert_eq!(wrap_cols("abcdef", 4.0), vec!["abcd", "ef"]);
        assert_eq!(wrap_cols("가나다", 4.0), vec!["가나", "다"]);
        assert_eq!(wrap_cols("a가b나", 4.0), vec!["a가b", "나"]);
        assert_eq!(wrap_cols("", 4.0), vec![""]);
        // 한 글자가 칸보다 넓어도 멈추지 않고 한 글자씩 내보낸다.
        assert_eq!(wrap_cols("가나", 1.0), vec!["가", "나"]);
    }

    #[test]
    fn sizes_and_durations() {
        assert_eq!(fmt_gb(687.0), "687GB");
        assert_eq!(fmt_gb(8826.0), "8.8TB");
        assert_eq!(fmt_secs(14.0), "14초");
        assert_eq!(fmt_secs(150.0), "2분 30초");
    }
}
