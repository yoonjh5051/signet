//! 주 창의 화면: 왼쪽 메뉴 · 가운데 목록 · 오른쪽 상세.

mod deploy_log;
mod detail;
mod list;
mod overview;
mod settings_page;
mod sidebar;
mod stack;

use signet::api::{CiState, DeployResult, Mode, Severity, SigStatus, Stack, StackState};
use signet::signlog::Outcome;
use signet::util::{fmt_local_str, fmt_relative_str};
use signet::settings;

use crate::app::{Action, App, View};
use crate::gfx::{font, glyph, Align, Color, Rect, Tone, Ui};

use detail::detail_pane;
use list::{list_column, rows_for};
use overview::overview;
use settings_page::settings_page;
use sidebar::sidebar;

pub(crate) use settings_page::{dep_desc, install_label};

const LIST_W: f32 = 322.0;
const LIST_W_MAX: f32 = 420.0;
/// 왼쪽 메뉴를 넓혀도 오른쪽 내용에 남겨 둘 최소 너비.
const CONTENT_MIN: f32 = 520.0;
/// 화면의 텍스트에 쓰는 이름.
pub(crate) const OS: &str = if cfg!(windows) { "Windows" } else { "macOS" };
/// 앱의 아이콘이 있는 곳.
pub(crate) const TRAY: &str = if cfg!(windows) { "트레이" } else { "메뉴 막대" };
/// 창 위쪽의 띠. 운영체제의 제목 표시줄 대신 앱이 그린다: 잡고 끌면 창이 움직인다.
/// 창 버튼은 Windows 에서는 오른쪽 끝에 앱이 그리고, macOS 에서는 왼쪽 위에 macOS 의 것이 있다.
pub const CAPTION_H: f32 = 32.0;
const CAPTION_BTN_W: f32 = 46.0;
/// 왼쪽 메뉴의 내용이 시작하는 자리. macOS 에서는 왼쪽 위의 창 버튼 아래에서 시작한다.
pub(crate) const SIDEBAR_TOP: f32 = if cfg!(target_os = "macos") { 26.0 } else { 0.0 };
/// 왼쪽 메뉴에서는 로고가 있는 머리 부분까지 잡고 끌 수 있다.
pub const SIDEBAR_HEAD_H: f32 = SIDEBAR_TOP + 58.0;

/// 창 버튼 (최소화·최대화·닫기). 다른 것을 다 그린 뒤에 불러서 맨 위에 오게 한다.
pub fn caption_buttons(ui: &mut Ui, zoomed: bool) {
    let x = ui.w - CAPTION_BTN_W * 3.0;
    ui.caption_button(Rect::new(x, 0.0, CAPTION_BTN_W, CAPTION_H), glyph::WIN_MIN, Action::WinMinimize, false);
    ui.caption_button(Rect::new(x + CAPTION_BTN_W, 0.0, CAPTION_BTN_W, CAPTION_H), if zoomed { glyph::WIN_RESTORE } else { glyph::WIN_MAX }, Action::WinMaximize, false);
    ui.caption_button(Rect::new(x + CAPTION_BTN_W * 2.0, 0.0, CAPTION_BTN_W, CAPTION_H), glyph::WIN_CLOSE, Action::WinClose, true);
}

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

/// 상세 화면의 항목 하나: 작은 제목과 값.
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

#[allow(clippy::too_many_arguments)] // 그리기 함수: 위치·크기·내용·모양을 한 줄에 받는다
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

pub(crate) fn section_title(ui: &mut Ui, x: f32, y: f32, w: f32, s: &str) -> f32 {
    ui.text(Rect::new(x + 2.0, y, w, 18.0), s, font(12.0).semibold(), ui.t.text3);
    y + 26.0
}

pub(crate) const SET_ROW: f32 = 62.0;

/// 여럿 중 하나를 고르는 버튼 묶음. 오른쪽 끝을 `right` 에 맞춘다.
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

pub(crate) fn set_card(ui: &mut Ui, x: f32, y: f32, w: f32, rows: usize) {
    let card = Rect::new(x, y, w, rows as f32 * SET_ROW);
    ui.fill_round(card, 10.0, ui.t.card);
    ui.stroke_round(card, 10.0, ui.t.border, 1.0);
    for i in 1..rows {
        ui.hline(x + 18.0, y + i as f32 * SET_ROW, w - 36.0, ui.t.border);
    }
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
        _ if s.watch_error.is_some() => ("확인 불가", Tone::Danger), // 새 커밋을 받지 못해 최신인지 알 수 없다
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sizes_and_durations() {
        assert_eq!(fmt_gb(687.0), "687GB");
        assert_eq!(fmt_gb(8826.0), "8.8TB");
        assert_eq!(fmt_secs(14.0), "14초");
        assert_eq!(fmt_secs(150.0), "2분 30초");
    }
}
