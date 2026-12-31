//! 관리 화면 (서버 0.12): 내 계정 · 서명 키 · 계정 · GitHub · 서버 설정.
//! 상태와 흐름은 `manage.rs` 에 있다.

use signet::api::AccountInfo;

use crate::app::{Action, App, EditId, ScrollId};
use crate::dialogs::short_fp;
use crate::gfx::{font, glyph, rgb, Align, Btn, Color, Rect, Tone, Ui};
use crate::manage::{has_repo, role_label, setting_label, MAct, NoticeKind, Op, Phase, Tab, ROLES};
use crate::views::{banner, column, section_title, segmented, set_card, set_row, when, SET_ROW};

fn go(op: Op) -> Action {
    Action::Manage(MAct::Go(op))
}

fn ma(a: MAct) -> Action {
    Action::Manage(a)
}

fn labeled_field(ui: &mut Ui, x: f32, y: f32, w: f32, label: &str, id: EditId) -> f32 {
    ui.text(Rect::new(x + 2.0, y, w, 18.0), label, font(12.0).semibold(), ui.t.text2);
    ui.field(Rect::new(x, y + 22.0, w, 38.0), id, false);
    y + 22.0 + 38.0 + 14.0
}

fn checkbox(ui: &mut Ui, x: f32, y: f32, on: bool) {
    let t = ui.t;
    let r = Rect::new(x, y, 18.0, 18.0);
    if on {
        ui.fill_round(r, 4.5, t.accent);
        ui.icon(r, glyph::CHECK, 11.0, rgb(0xFFFFFF));
    } else {
        ui.fill_round(r, 4.5, t.field);
        ui.stroke_round(r, 4.5, t.field_border, 1.5);
    }
}

/// 오른쪽 끝에 맞춰 버튼들을 놓는다. `(이름, 종류, 동작, 켜짐)`.
fn buttons_right(ui: &mut Ui, right: f32, y: f32, items: &[(&str, Btn, Action, bool)]) {
    let mut x = right;
    for (label, kind, action, enabled) in items.iter().rev() {
        let w = ui.measure(label, font(13.0).semibold()) + 28.0;
        x -= w;
        ui.button(Rect::new(x, y, w, 32.0), label, *kind, action.clone(), *enabled);
        x -= 8.0;
    }
}

pub fn page(ui: &mut Ui, app: &App, r: Rect) {
    let t = ui.t;
    let mg = &app.manage;
    let off = ui.scroll_begin(ScrollId::Page, r);
    let (x, w) = column(r, 36.0, 760.0);
    let mut y = r.y + 10.0 - off;
    ui.text(Rect::new(x, y, 300.0, 30.0), "관리", font(22.0).bold(), t.text);
    if mg.logged_in() {
        let who = mg.me.as_ref().map(|m| format!("{} · {}", m.account.as_deref().unwrap_or("?"), role_label(m.role.as_deref().unwrap_or("")))).unwrap_or_default();
        buttons_right(ui, x + w, y, &[("새로 고침", Btn::Secondary, ma(MAct::Reload), true), ("로그아웃", Btn::Secondary, ma(MAct::Logout), true)]);
        let bw = ui.measure("새로 고침", font(13.0).semibold()) + ui.measure("로그아웃", font(13.0).semibold()) + 56.0 + 8.0;
        ui.text_aligned(Rect::new(x + 200.0, y, w - 200.0 - bw - 14.0, 32.0), &who, font(12.5), t.text2, Align::Right);
    }
    y += 48.0;

    if let Some((kind, text)) = &mg.notice {
        let (tone, g) = match kind {
            NoticeKind::Ok => (Tone::Ok, glyph::COMPLETED),
            NoticeKind::Info => (Tone::Accent, glyph::INFO),
            NoticeKind::Error => (Tone::Danger, glyph::ERROR),
        };
        let top = y;
        y = banner(ui, x, y, w - 40.0, tone, g, text);
        ui.icon_button(Rect::new(x + w - 34.0, top + 4.0, 32.0, 32.0), glyph::WIN_CLOSE, ma(MAct::CloseNotice));
    }

    if !mg.logged_in() {
        y = login(ui, app, x, y, w, r.bottom() - y - 28.0);
        ui.scroll_end(ScrollId::Page, r, y + off - r.y + 28.0);
        return;
    }

    // 탭: admin 이 아니면 내 계정만.
    if mg.is_admin() {
        let tabs = [("내 계정", Tab::Me), ("서명 키", Tab::Signers), ("계정", Tab::Accounts), ("GitHub", Tab::Github), ("서버 설정", Tab::Server)]
            .map(|(label, tab)| (label, mg.tab == tab, ma(MAct::Tab(tab))));
        segmented(ui, x + 5.0 * 96.0 + 6.0, y, 96.0, &tabs);
        y += 50.0;
    }
    if let Some(op) = &mg.confirm {
        let text = op.confirm_text();
        let top = y;
        y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, &text);
        let _ = top;
        buttons_right(ui, x + w, y - 6.0, &[("취소", Btn::Secondary, ma(MAct::CancelConfirm), true), ("진행", Btn::Primary, ma(MAct::Confirm), !mg.busy())]);
        y += 46.0;
    }
    for e in mg.load_error_texts() {
        y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, e);
    }
    if mg.me.is_none() {
        y = banner(ui, x, y, w, Tone::Neutral, glyph::INFO, "계정 정보를 불러오는 중입니다…");
        ui.scroll_end(ScrollId::Page, r, y + off - r.y + 28.0);
        return;
    }
    y = match if mg.is_admin() { mg.tab } else { Tab::Me } {
        Tab::Me => me_tab(ui, app, x, y, w),
        Tab::Signers => signers_tab(ui, app, x, y, w),
        Tab::Accounts => accounts_tab(ui, app, x, y, w),
        Tab::Github => github_tab(ui, app, x, y, w),
        Tab::Server => server_tab(ui, app, x, y, w),
    };
    ui.scroll_end(ScrollId::Page, r, y + off - r.y + 28.0);
}

// ───────────────────────── 로그인 ─────────────────────────

const LOGIN_W: f32 = 400.0;

/// 가운데에 놓는 로그인 카드: 표식, 제목, 서버 주소, 입력 칸, 오류, 버튼, 안내.
fn login(ui: &mut Ui, app: &App, x: f32, y: f32, w: f32, view_h: f32) -> f32 {
    let t = ui.t;
    let mg = &app.manage;
    if app.settings.server_url.is_empty() {
        return banner(ui, x, y, w, Tone::Warn, glyph::WARNING, "서버 주소가 없습니다. 먼저 서명 키 화면에서 서버에 등록하세요.");
    }
    let cw = LOGIN_W.min(w);
    let (ix, iw) = (24.0, cw - 48.0);
    let need_otp = mg.need_otp;
    let err_h = mg.error.as_ref().map(|e| ui.wrap_height(e, font(12.5), iw - 40.0) + 20.0 + 14.0).unwrap_or(0.0);
    let h = 28.0 + 48.0 + 16.0 + 26.0 + 20.0 + 24.0 + 74.0 * if need_otp { 3.0 } else { 2.0 } + err_h + 4.0 + 42.0 + 16.0 + 18.0 + 24.0;
    // 화면 높이에 여유가 있으면 조금 위쪽 가운데에 둔다.
    let cy = y + ((view_h - h) * 0.32).max(0.0);
    let cx = x + (w - cw) / 2.0;
    let card = Rect::new(cx, cy, cw, h);
    ui.fill_round(card, 14.0, t.card);
    ui.stroke_round(card, 14.0, t.border, 1.0);

    let mut fy = cy + 28.0;
    ui.mark(Rect::new(cx + (cw - 48.0) / 2.0, fy, 48.0, 48.0), t.brand);
    fy += 48.0 + 16.0;
    ui.text_aligned(Rect::new(cx, fy, cw, 26.0), "서버 계정으로 로그인", font(18.0).bold(), t.text, Align::Center);
    fy += 26.0;
    let host = app.settings.server_url.trim_start_matches("https://").trim_start_matches("http://").trim_end_matches('/');
    ui.text_aligned(Rect::new(cx + 16.0, fy, cw - 32.0, 20.0), host, font(12.5), t.text3, Align::Center);
    fy += 20.0 + 24.0;

    fy = labeled_field(ui, cx + ix, fy, iw, "아이디", EditId::User);
    fy = labeled_field(ui, cx + ix, fy, iw, "비밀번호", EditId::Password);
    if need_otp {
        fy = labeled_field(ui, cx + ix, fy, iw, "OTP 코드 (인증 앱의 6자리)", EditId::Otp);
    }
    if let Some(e) = &mg.error {
        let eh = ui.wrap_height(e, font(12.5), iw - 40.0) + 20.0;
        let (fg, bg) = ui.tone(Tone::Danger);
        ui.fill_round(Rect::new(cx + ix, fy, iw, eh), 8.0, bg);
        ui.icon(Rect::new(cx + ix + 8.0, fy + 8.0, 22.0, 20.0), glyph::ERROR, 13.0, fg);
        ui.text_wrap(cx + ix + 34.0, fy + 10.0, iw - 44.0, e, font(12.5), t.text);
        fy += eh + 14.0;
    }
    fy += 4.0;
    let busy = mg.phase == Phase::LoggingIn;
    ui.button(Rect::new(cx + ix, fy, iw, 42.0), if busy { "로그인 중…" } else { "로그인" }, Btn::Primary, ma(MAct::Login), !busy);
    fy += 42.0 + 16.0;
    ui.text_aligned(Rect::new(cx + 16.0, fy, cw - 32.0, 18.0), "로그인은 이 화면에 있는 동안만 유지됩니다", font(12.0), t.text3, Align::Center);
    card.bottom() + 28.0
}

// ───────────────────────── 내 계정 ─────────────────────────

/// 카드의 머리: 아이콘, 제목, 한 줄 설명, 오른쪽 알약. 내용이 시작할 y 를 돌려준다.
fn card_head(ui: &mut Ui, card: Rect, g: char, tone: Tone, title: &str, sub: &str, pill: Option<(&str, Tone)>) -> f32 {
    let t = ui.t;
    ui.icon_tile(Rect::new(card.x + 22.0, card.y + 22.0, 36.0, 36.0), g, tone);
    let pw = pill.map(|(l, _)| ui.measure(l, font(11.5).semibold()) + 16.0 + 12.0).unwrap_or(0.0);
    let tw = card.w - 22.0 - 48.0 - 22.0 - pw;
    ui.text(Rect::new(card.x + 70.0, card.y + 20.0, tw, 22.0), title, font(14.5).bold(), t.text);
    ui.text(Rect::new(card.x + 70.0, card.y + 42.0, tw, 18.0), sub, font(12.0), t.text2);
    if let Some((label, tone)) = pill {
        let w = ui.measure(label, font(11.5).semibold()) + 16.0;
        ui.pill(card.right() - 22.0 - w, card.y + 24.0, label, tone);
    }
    card.y + 22.0 + 36.0 + 22.0
}

fn card_bg(ui: &mut Ui, r: Rect, border: Color) {
    ui.fill_round(r, 12.0, ui.t.card);
    ui.stroke_round(r, 12.0, border, 1.0);
}

fn me_tab(ui: &mut Ui, app: &App, x: f32, mut y: f32, w: f32) -> f32 {
    let t = ui.t;
    let mg = &app.manage;
    let Some(me) = &mg.me else { return y };
    let busy = mg.busy();
    let admin = me.is_admin();
    let name = me.account.as_deref().unwrap_or("?");
    let role = me.role.as_deref().unwrap_or("");

    // 내 정보: 이니셜, 이름, 역할, 보이는 저장소, OTP.
    let card = Rect::new(x, y, w, 92.0);
    card_bg(ui, card, t.border);
    let (acx, acy) = (x + 22.0 + 24.0, y + 46.0);
    ui.circle(acx, acy, 24.0, t.brand);
    let initial: String = name.chars().next().map(|c| c.to_uppercase().collect()).unwrap_or_default();
    ui.text_aligned(Rect::new(acx - 24.0, acy - 24.0, 48.0, 48.0), &initial, font(19.0).bold(), Color::WHITE, Align::Center);
    ui.text(Rect::new(x + 84.0, y + 20.0, w - 260.0, 24.0), name, font(17.0).bold(), t.text);
    let mut px = x + 84.0;
    px += ui.pill(px, y + 52.0, role_label(role), if admin { Tone::Accent } else { Tone::Neutral }) + 10.0;
    let repos = match &me.repos {
        None => "모든 저장소를 봅니다".to_string(),
        Some(r) if r.is_empty() => "보이는 저장소가 없습니다".to_string(),
        Some(r) => format!("저장소 {}개: {}", r.len(), r.join(", ")),
    };
    ui.text(Rect::new(px, y + 51.0, x + w - 22.0 - 140.0 - px, 22.0), &repos, font(12.5), t.text2);
    let (label, tone) = if me.otp_set { ("OTP 켜짐", Tone::Ok) } else { ("OTP 꺼짐", Tone::Danger) };
    let pw = ui.measure(label, font(11.5).semibold()) + 16.0;
    ui.pill(x + w - 22.0 - pw, y + 36.0, label, tone);
    y += 92.0 + 16.0;

    if me.setup_only() {
        // OTP 가 필요한 계정(관리 계정은 늘, 그 밖에는 OTP 필수 서버에서)으로 OTP 없이 로그인했다:
        // 이 세션으로는 OTP 켜기와 비밀번호만 된다.
        let text = if admin {
            "관리 계정은 OTP를 켜야 쓸 수 있습니다. 아래에서 OTP를 켜고 OTP 코드로 다시 로그인하면 다른 관리 기능과 스택 요청을 쓸 수 있습니다."
        } else {
            "이 서버는 OTP를 켠 계정만 쓸 수 있습니다. 아래에서 OTP를 켜고 OTP 코드로 다시 로그인하면 스택 요청을 쓸 수 있습니다."
        };
        y = banner(ui, x, y, w, if admin { Tone::Danger } else { Tone::Warn }, glyph::WARNING, text);
    } else if !me.otp_set {
        let text = if admin {
            "관리자 계정에 OTP가 꺼져 있습니다. 비밀번호만 새면 서버 전체를 바꿀 수 있습니다. 아래에서 OTP를 켜세요."
        } else {
            "이 계정에 OTP가 꺼져 있습니다. OTP를 켜면 비밀번호가 새도 로그인할 수 없습니다."
        };
        y = banner(ui, x, y, w, if admin { Tone::Danger } else { Tone::Warn }, glyph::WARNING, text);
    }

    // OTP 를 켜는 중이면 QR 카드를 넓게 먼저 보인다.
    if mg.otp_setup.is_some() {
        y = otp_setup(ui, app, x, y, w) + 16.0;
    }

    // OTP · 비밀번호: 넓으면 두 칸, 좁으면 한 칸씩.
    // OTP 를 켜는 중이면 위의 QR 카드가 그 일을 하므로 작은 OTP 카드는 두지 않는다.
    let show_otp = mg.otp_setup.is_none();
    let two = w >= 640.0;
    let gap = 16.0;
    let cw = if two { (w - gap) / 2.0 } else { w };
    let otp_h = if show_otp { otp_card_height(ui, app, cw) } else { 0.0 };
    let pw_h = 80.0 + 74.0 * 3.0 + 4.0 + 40.0 + 22.0;
    let (oy, py) = match (show_otp, two) {
        (true, true) => (y, y),
        (true, false) => (y, y + otp_h + gap),
        (false, _) => (y, y),
    };
    let h = if two && show_otp { otp_h.max(pw_h) } else { pw_h };
    if show_otp {
        otp_card(ui, app, Rect::new(x, oy, cw, if two { h } else { otp_h }));
    }
    let pr = Rect::new(if two && show_otp { x + cw + gap } else { x }, py, cw, h);
    card_bg(ui, pr, t.border);
    let mut fy = card_head(ui, pr, glyph::KEY, Tone::Neutral, "비밀번호 바꾸기", "10자 이상. 다음 로그인부터 씁니다", None);
    let (ix, iw) = (pr.x + 22.0, pr.w - 44.0);
    fy = labeled_field(ui, ix, fy, iw, "현재 비밀번호", EditId::MCurPass);
    fy = labeled_field(ui, ix, fy, iw, "새 비밀번호", EditId::MNewPass);
    labeled_field(ui, ix, fy, iw, "새 비밀번호 확인", EditId::MNewPass2);
    let sending = mg.sending == Some(Op::Password);
    ui.button(Rect::new(ix, pr.bottom() - 22.0 - 40.0, iw, 40.0), if sending { "바꾸는 중…" } else { "비밀번호 바꾸기" }, Btn::Primary, go(Op::Password), !busy);
    pr.bottom().max(oy + if show_otp && two { h } else { otp_h }) + 26.0
}

const OTP_LOST: &str = "휴대폰이나 인증 앱을 잃어버렸으면 관리자에게 OTP 해제를 요청하세요. 해제한 뒤 여기서 다시 켭니다.";

const OTP_DESC_OFF: &str = "로그인할 때 비밀번호에 더해 인증 앱(Google Authenticator 등)의 6자리 코드를 확인합니다. 비밀번호를 넣으면 등록할 QR 코드가 나옵니다.";

fn otp_on_text(app: &App) -> &'static str {
    match app.manage.me.as_ref().map(|m| m.otp) {
        Some(true) => "켜져 있습니다. 로그인할 때마다 인증 앱의 코드를 묻습니다.",
        _ => "켜져 있습니다. 이번 로그인은 OTP 없이 했습니다 (OTP 필수가 아닌 서버).",
    }
}

fn otp_card_height(ui: &mut Ui, app: &App, cw: f32) -> f32 {
    let me_on = app.manage.me.as_ref().is_some_and(|m| m.otp_set);
    let iw = cw - 44.0;
    if me_on {
        80.0 + ui.wrap_height(otp_on_text(app), font(12.5), iw - 44.0) + 22.0 + 24.0 + ui.wrap_height(OTP_LOST, font(12.0), iw) + 22.0
    } else {
        80.0 + ui.wrap_height(OTP_DESC_OFF, font(12.5), iw) + 16.0 + 74.0 + 4.0 + 40.0 + 22.0
    }
}

fn otp_card(ui: &mut Ui, app: &App, r: Rect) {
    let t = ui.t;
    let mg = &app.manage;
    let Some(me) = &mg.me else { return };
    let busy = mg.busy();
    let admin = me.is_admin();
    let border = if !me.otp_set && admin { t.danger.alpha(0.55) } else { t.border };
    card_bg(ui, r, border);
    let (pill, tone) = if me.otp_set { ("켜짐", Tone::Ok) } else { ("꺼짐", Tone::Danger) };
    let mut fy = card_head(ui, r, glyph::SHIELD, if me.otp_set { Tone::Ok } else { Tone::Warn }, "2단계 인증 (OTP)", "인증 앱의 코드로 한 번 더 확인합니다", Some((pill, tone)));
    let (ix, iw) = (r.x + 22.0, r.w - 44.0);
    if me.otp_set {
        let text = otp_on_text(app);
        let bh = ui.wrap_height(text, font(12.5), iw - 44.0) + 22.0;
        let (fg, bg) = ui.tone(Tone::Ok);
        ui.fill_round(Rect::new(ix, fy, iw, bh), 8.0, bg);
        ui.icon(Rect::new(ix + 10.0, fy + 10.0, 22.0, 20.0), glyph::COMPLETED, 13.0, fg);
        ui.text_wrap(ix + 38.0, fy + 11.0, iw - 48.0, text, font(12.5), t.text);
        // 아래쪽: 다른 카드의 버튼 자리에 맞춰 둔다.
        let lh = ui.wrap_height(OTP_LOST, font(12.0), iw);
        ui.text_wrap(ix, r.bottom() - 22.0 - lh, iw, OTP_LOST, font(12.0), t.text3);
    } else {
        fy += ui.text_wrap(ix, fy, iw, OTP_DESC_OFF, font(12.5), t.text2) + 16.0;
        labeled_field(ui, ix, fy, iw, "비밀번호", EditId::MOtpPass);
        let sending = mg.sending == Some(Op::OtpBegin);
        ui.button(Rect::new(ix, r.bottom() - 22.0 - 40.0, iw, 40.0), if sending { "준비하는 중…" } else { "QR 코드 받기" }, Btn::Primary, go(Op::OtpBegin), !busy);
    }
}

/// OTP 켜기의 두 번째 단계: 왼쪽에 QR, 오른쪽에 순서대로 할 일.
fn otp_setup(ui: &mut Ui, app: &App, x: f32, y: f32, w: f32) -> f32 {
    let t = ui.t;
    let mg = &app.manage;
    let busy = mg.busy();
    let Some(s) = &mg.otp_setup else { return y };
    let rows = s.qr.len();
    let cols = s.qr.iter().map(|l| l.chars().count()).max().unwrap_or(0);
    let n = rows.max(cols) as f32 + 8.0; // 둘레 4칸 여백
    let module = (200.0 / n).floor().max(2.0);
    let side = module * n;

    let pad = 24.0;
    let rx = x + pad + side + 28.0;
    let rw = x + w - pad - rx;
    let step1 = "인증 앱(Google Authenticator 등)에서 QR 코드를 찍습니다. 찍을 수 없으면 아래 비밀값을 직접 넣습니다.";
    let step2 = "앱에 나온 6자리 코드를 넣고 확인합니다. 켜지면 OTP 코드로 다시 로그인합니다.";
    let s1h = ui.wrap_height(step1, font(12.5), rw - 34.0);
    let s2h = ui.wrap_height(step2, font(12.5), rw - 34.0);
    let right_h = 26.0 + 14.0 + s1h + 12.0 + 40.0 + 22.0 + s2h + 12.0 + 40.0 + 16.0 + 36.0;
    let h = pad * 2.0 + side.max(right_h);
    let card = Rect::new(x, y, w, h);
    card_bg(ui, card, t.accent.alpha(0.6));

    // QR: 화소 경계에 맞춰 그려 칸 사이에 틈이 보이지 않게 한다. 한 줄의 이어진 칸은 한 번에 채운다.
    let qx = (x + pad).round();
    let qy = (y + pad).round();
    ui.fill_round(Rect::new(qx - 1.0, qy - 1.0, side + 2.0, side + 2.0), 6.0, t.border);
    ui.fill_round(Rect::new(qx, qy, side, side), 5.0, Color::WHITE);
    if rows > 0 {
        let dark = Color(0.0, 0.0, 0.0, 1.0);
        for (ry, line) in s.qr.iter().enumerate() {
            let cells: Vec<bool> = line.chars().map(|c| c == '1').collect();
            let mut cx = 0;
            while cx < cells.len() {
                if !cells[cx] {
                    cx += 1;
                    continue;
                }
                let start = cx;
                while cx < cells.len() && cells[cx] {
                    cx += 1;
                }
                let run = (cx - start) as f32;
                ui.fill(Rect::new(qx + (start as f32 + 4.0) * module, qy + (ry as f32 + 4.0) * module, run * module, module), dark);
            }
        }
    } else {
        ui.text_aligned(Rect::new(qx, qy, side, side), "QR 없음", font(12.5), rgb(0x6B7482), Align::Center);
    }

    // 오른쪽: 제목, 1단계(비밀값), 2단계(코드)
    let mut fy = y + pad;
    ui.text(Rect::new(rx, fy, rw, 26.0), "인증 앱에 등록하기", font(16.0).bold(), t.text);
    fy += 26.0 + 14.0;
    let step = |ui: &mut Ui, n: &str, fy: f32, text: &str| -> f32 {
        let (fg, bg) = ui.tone(Tone::Accent);
        ui.circle(rx + 11.0, fy + 9.0, 11.0, bg);
        ui.text_aligned(Rect::new(rx, fy - 2.0, 22.0, 22.0), n, font(12.0).bold(), fg, Align::Center);
        ui.text_wrap(rx + 34.0, fy, rw - 34.0, text, font(12.5), ui.t.text2)
    };
    fy += step(ui, "1", fy, step1) + 12.0;
    if let Some(secret) = &s.secret {
        let grouped: String = secret.chars().collect::<Vec<_>>().chunks(4).map(|c| c.iter().collect::<String>()).collect::<Vec<_>>().join(" ");
        let sr = Rect::new(rx + 34.0, fy, rw - 34.0, 40.0);
        ui.fill_round(sr, 8.0, t.neutral_soft);
        ui.text(Rect::new(sr.x + 12.0, fy, sr.w - 90.0, 40.0), &grouped, font(13.5).semibold(), t.text);
        ui.button(Rect::new(sr.right() - 66.0, fy + 6.0, 58.0, 28.0), "복사", Btn::Secondary, Action::Copy(secret.clone()), true);
    }
    fy += 40.0 + 22.0;
    fy += step(ui, "2", fy, step2) + 12.0;
    ui.field(Rect::new(rx + 34.0, fy, 180.0, 40.0), EditId::MOtpCode, false);
    fy += 40.0 + 16.0;
    let sending = mg.sending == Some(Op::OtpConfirm);
    let bw = ui.button_auto(rx + 34.0, fy, if sending { "확인하는 중…" } else { "확인하고 켜기" }, Btn::Primary, go(Op::OtpConfirm), !busy);
    ui.button_auto(rx + 34.0 + bw + 8.0, fy, "취소", Btn::Secondary, ma(MAct::OtpCancel), !busy);
    card.bottom()
}

// ───────────────────────── 서명 키 ─────────────────────────

fn signers_tab(ui: &mut Ui, app: &App, x: f32, mut y: f32, w: f32) -> f32 {
    let t = ui.t;
    let mg = &app.manage;
    let busy = mg.busy();
    let blocker = app.approve_blocker().err();
    if let Some(why) = &blocker {
        y = banner(ui, x, y, w, Tone::Neutral, glyph::INFO, &format!("{why} 승인에는 이 PC의 서명 키로 한 서명이 필요합니다. 거부와 제거는 지금도 할 수 있습니다."));
    }
    let mine = app.key.as_ref().map(|k| k.fingerprint.as_str());

    // 목록은 이 PC 의 조회 토큰으로 받는다. 받지 못했으면 없다고 말하지 않는다.
    let Some(signers) = app.signers.as_deref() else {
        return banner(ui, x, y, w, Tone::Neutral, glyph::INFO, "서명 키 목록을 아직 받지 못했습니다. 이 PC가 서버에 등록되어 있고 연결되어야 보입니다.") + 10.0;
    };

    y = section_title(ui, x, y, w, &format!("승인 대기 ({})", app.pending_signers.len()));
    if app.pending_signers.is_empty() {
        set_card(ui, x, y, w, 1);
        set_row(ui, x, y, w, 0.0, "기다리는 키가 없습니다", "새 PC가 키를 등록하면 여기에 나오고 알림이 옵니다");
        y += SET_ROW + 26.0;
    } else {
        for p in &app.pending_signers {
            let replaces = p.replaces == Some(true);
            let h = if replaces { 112.0 } else { 86.0 };
            let card = Rect::new(x, y, w, h);
            ui.fill_round(card, 10.0, t.card);
            ui.stroke_round(card, 10.0, if replaces { t.warn } else { t.border }, 1.0);
            let own = Some(p.fingerprint.as_str()) == mine;
            ui.text(Rect::new(x + 18.0, y + 12.0, w - 250.0, 20.0), &p.principal, font(13.5).semibold(), t.text);
            let who = [
                p.account.as_ref().map(|a| format!("계정 {a}")),
                p.ip.as_ref().map(|i| format!("주소 {i}")),
                p.requested_at.as_ref().map(|_| format!("요청 {}", when(&p.requested_at))),
            ]
            .into_iter()
            .flatten()
            .collect::<Vec<_>>()
            .join(" · ");
            ui.text(Rect::new(x + 18.0, y + 34.0, w - 250.0, 17.0), &who, font(12.0), t.text2);
            ui.text(Rect::new(x + 18.0, y + 54.0, w - 250.0, 17.0), &p.fingerprint, font(11.5).mono(), t.text2);
            if replaces {
                ui.text(Rect::new(x + 18.0, y + 80.0, w - 36.0, 18.0), "같은 이름의 기존 기기가 있습니다. 승인하면 그 기기는 조회가 끊깁니다.", font(12.0).semibold(), t.warn);
            }
            if own {
                ui.pill(x + w - 18.0 - 70.0, y + 14.0, "이 PC", Tone::Accent);
            } else {
                buttons_right(
                    ui,
                    x + w - 18.0,
                    y + 12.0,
                    &[
                        ("거부", Btn::Secondary, go(Op::SignerReject { fp: p.fingerprint.clone(), name: p.principal.clone() }), !busy),
                        ("승인", Btn::Primary, go(Op::SignerApprove { fp: p.fingerprint.clone(), name: p.principal.clone(), replaces }), !busy && blocker.is_none()),
                    ],
                );
            }
            y += h + 10.0;
        }
        y += 16.0;
    }

    y = section_title(ui, x, y, w, &format!("허용된 키 ({})", signers.len()));
    if signers.is_empty() {
        set_card(ui, x, y, w, 1);
        set_row(ui, x, y, w, 0.0, "허용된 키가 없습니다", "허용된 키가 없는 서버에서는 admin 계정의 첫 키가 승인 없이 들어갑니다");
        return y + SET_ROW + 26.0;
    }
    set_card(ui, x, y, w, signers.len());
    for s in signers {
        let own = Some(s.fingerprint.as_str()) == mine;
        let desc = match &s.comment {
            Some(c) if !c.is_empty() => format!("{} · {c}", short_fp(&s.fingerprint)),
            _ => short_fp(&s.fingerprint),
        };
        let row = set_row(ui, x, y, w, 150.0, &s.principal, &desc);
        let bw = ui.measure("제거", font(13.0).semibold()) + 28.0;
        ui.button(Rect::new(row.right() - 18.0 - bw, y + 15.0, bw, 32.0), "제거", Btn::Secondary, go(Op::SignerRemove { fp: s.fingerprint.clone(), name: s.principal.clone() }), !busy);
        if own {
            ui.pill(row.right() - 18.0 - bw - 10.0 - 50.0, y + 21.0, "이 PC", Tone::Accent);
        }
        y += SET_ROW;
    }
    y + 26.0
}

// ───────────────────────── 계정 ─────────────────────────

fn repos_summary(a: &AccountInfo) -> String {
    match &a.repos {
        None => "모든 저장소".into(),
        Some(r) if r.is_empty() => "보이는 저장소 없음".into(),
        Some(r) if r.len() <= 2 => r.join(", "),
        Some(r) => format!("저장소 {}개", r.len()),
    }
}

const ACCT_ROW: f32 = 68.0;
/// 펼친 계정의 설정 칸에서 왼쪽 이름 칸의 너비와 한 줄의 높이.
const PANEL_LABEL_W: f32 = 150.0;
const PANEL_ROW: f32 = 56.0;
const REPO_ROW: f32 = 32.0;

/// 이름 첫 글자를 넣은 동그라미. 관리자는 진한 파랑, 나머지는 옅은 파랑(펼친 줄에서는 카드 색).
fn avatar(ui: &mut Ui, cx: f32, cy: f32, r: f32, name: &str, admin: bool, on_soft: bool) {
    let t = ui.t;
    let (fg, bg) = if admin {
        (Color::WHITE, t.brand)
    } else if on_soft {
        // 옅은 파랑 줄 위에서는 바탕과 섞이지 않게 카드 색으로 채운다.
        (ui.tone(Tone::Accent).0, t.card)
    } else {
        ui.tone(Tone::Accent)
    };
    ui.circle(cx, cy, r, bg);
    let initial: String = name.chars().next().map(|c| c.to_uppercase().collect()).unwrap_or_default();
    ui.text_aligned(Rect::new(cx - r, cy - r, r * 2.0, r * 2.0), &initial, font(r * 0.8).bold(), fg, Align::Center);
}

fn panel_height(app: &App, a: &AccountInfo, iw: f32) -> f32 {
    let mg = &app.manage;
    let admin = a.role.as_deref() == Some("admin");
    let mut h = 8.0 + PANEL_ROW; // 역할
    h += PANEL_ROW; // 보이는 저장소 (admin 은 안내 한 줄)
    if !admin && mg.acct_repos.is_some() {
        let n = mg.repo_choices(a).len().max(1);
        let cols = if iw - PANEL_LABEL_W >= 360.0 { 2 } else { 1 };
        h += n.div_ceil(cols) as f32 * REPO_ROW + 10.0;
    }
    h + PANEL_ROW * 2.0 + 8.0
}

fn accounts_tab(ui: &mut Ui, app: &App, x: f32, mut y: f32, w: f32) -> f32 {
    let t = ui.t;
    let mg = &app.manage;
    let busy = mg.busy();
    let Some(list) = &mg.accounts else {
        return banner(ui, x, y, w, Tone::Neutral, glyph::INFO, "계정 목록을 불러오는 중입니다…");
    };

    // 목록 카드: 머리 + 계정마다 한 줄 (펼치면 그 아래에 설정 칸).
    let iw = w - 44.0;
    let rows_h: f32 = list
        .accounts
        .iter()
        .map(|a| ACCT_ROW + if mg.acct.as_deref() == Some(a.name.as_str()) { panel_height(app, a, iw) + 12.0 } else { 0.0 })
        .sum();
    let head = 80.0;
    let card = Rect::new(x, y, w, head + rows_h + 10.0);
    card_bg(ui, card, t.border);
    let count = match list.max {
        Some(max) => format!("{}개 / 최대 {max}개 · 계정을 누르면 역할, 저장소, 비밀번호를 고칩니다", list.accounts.len()),
        None => format!("{}개 · 계정을 누르면 역할, 저장소, 비밀번호를 고칩니다", list.accounts.len()),
    };
    card_head(ui, card, glyph::PEOPLE, Tone::Accent, "계정", &count, None);
    let mut ry = y + head;
    for (i, a) in list.accounts.iter().enumerate() {
        let open = mg.acct.as_deref() == Some(a.name.as_str());
        let role = a.role.as_deref().unwrap_or("");
        let row = Rect::new(x + 10.0, ry, w - 20.0, ACCT_ROW);
        if i > 0 && !open && mg.acct.as_deref() != list.accounts.get(i - 1).map(|p| p.name.as_str()) {
            ui.hline(x + 22.0, ry, w - 44.0, t.border);
        }
        if open {
            ui.fill_round(row, 10.0, t.accent_soft);
        } else if ui.hover(row) {
            ui.fill_round(row, 10.0, t.text.alpha(0.04));
        }
        avatar(ui, x + 22.0 + 20.0, ry + ACCT_ROW / 2.0, 20.0, &a.name, role == "admin", open);
        let tx = x + 76.0;
        let nw = ui.measure(&a.name, font(14.0).semibold());
        ui.text(Rect::new(tx, ry + 14.0, nw + 4.0, 20.0), &a.name, font(14.0).semibold(), t.text);
        if a.me {
            ui.pill(tx + nw + 10.0, ry + 14.0, "나", Tone::Accent);
        }
        let created = a.created_at.as_ref().map(|_| format!(" · 만든 날 {}", when(&a.created_at))).unwrap_or_default();
        let sub = format!("{} · {}{created}", role_label(role), repos_summary(a));
        ui.text(Rect::new(tx, ry + 37.0, w - 76.0 - 150.0, 18.0), &sub, font(12.0), t.text2);
        // 오른쪽: OTP 상태와 펼침 표시
        ui.icon(Rect::new(x + w - 22.0 - 20.0, ry, 20.0, ACCT_ROW), if open { glyph::CHEVRON_UP } else { glyph::CHEVRON_DOWN }, 11.0, t.text3);
        let (label, tone) = if a.otp { ("OTP", Tone::Ok) } else { ("OTP 없음", Tone::Warn) };
        let pw = ui.measure(label, font(11.5).semibold()) + 16.0;
        ui.pill(x + w - 22.0 - 20.0 - 10.0 - pw, ry + (ACCT_ROW - 20.0) / 2.0, label, tone);
        ui.hit(row, ma(MAct::AcctSelect(a.name.clone())));
        ry += ACCT_ROW;
        if open {
            ry = account_panel(ui, app, a, x + 22.0, ry + 4.0, iw) + 8.0;
        }
    }
    y = card.bottom() + 20.0;

    // 계정 추가
    let full = list.max.is_some_and(|m| list.accounts.len() as u32 >= m);
    let two = w >= 620.0;
    let fields_h = if two { 74.0 } else { 74.0 * 2.0 };
    let h = 80.0 + fields_h + 4.0 + 32.0 + 24.0;
    let card = Rect::new(x, y, w, h);
    card_bg(ui, card, t.border);
    let blocker = app.approve_blocker().err();
    let sub = match (&blocker, full) {
        (_, true) => "계정 수가 최대입니다. 쓰지 않는 계정을 지운 뒤 추가하세요".to_string(),
        (Some(why), _) => format!("이 PC의 키로 승인해야 만들 수 있습니다. {why}"),
        (None, _) => "이 PC의 키로 승인합니다. 만든 뒤 아이디와 비밀번호를 따로 알려 줍니다".to_string(),
    };
    let mut fy = card_head(ui, card, glyph::ADD, Tone::Neutral, "계정 추가", &sub, None);
    let (ix, iw) = (x + 22.0, w - 44.0);
    if two {
        let half = (iw - 16.0) / 2.0;
        labeled_field(ui, ix, fy, half, "이름 (영문, 숫자, . _ -)", EditId::MAddName);
        fy = labeled_field(ui, ix + half + 16.0, fy, half, "비밀번호 (10자 이상)", EditId::MAddPass);
    } else {
        fy = labeled_field(ui, ix, fy, iw, "이름 (영문, 숫자, . _ -)", EditId::MAddName);
        fy = labeled_field(ui, ix, fy, iw, "비밀번호 (10자 이상)", EditId::MAddPass);
    }
    fy += 4.0;
    ui.text(Rect::new(ix + 2.0, fy, 60.0, 32.0), "역할", font(12.0).semibold(), t.text2);
    let opts = ROLES.map(|r| (role_label(r), mg.add_role == Some(r), ma(MAct::AddRole(r))));
    segmented(ui, ix + 48.0 + 3.0 * 96.0 + 6.0, fy, 96.0, &opts);
    let adding = matches!(mg.sending, Some(Op::Account { op: "add", .. }));
    let label = if adding { "준비하는 중…" } else { "계정 추가 (승인)" };
    let bw = ui.measure(label, font(13.0).semibold()) + 40.0;
    ui.button(Rect::new(x + w - 22.0 - bw, fy, bw, 32.0), label, Btn::Primary, go(Op::Account { op: "add", name: String::new(), role: None }), !busy && !full && blocker.is_none());
    card.bottom() + 26.0
}

/// 펼친 계정의 설정 칸: 왼쪽에 이름, 오른쪽에 조절하는 것. 역할, 보이는 저장소, 비밀번호 재설정, OTP 해제·삭제.
fn account_panel(ui: &mut Ui, app: &App, a: &AccountInfo, px: f32, y: f32, pw: f32) -> f32 {
    let t = ui.t;
    let mg = &app.manage;
    let busy = mg.busy();
    let role = a.role.as_deref().unwrap_or("");
    let admin = role == "admin";
    let h = panel_height(app, a, pw);
    let panel = Rect::new(px, y, pw, h);
    ui.fill_round(panel, 10.0, t.text.alpha(if t.dark { 0.04 } else { 0.025 }));
    ui.stroke_round(panel, 10.0, t.border, 1.0);
    let lx = px + 18.0;
    let cx = px + PANEL_LABEL_W;
    let cw = px + pw - 18.0 - cx;
    let label = |ui: &mut Ui, y: f32, s: &str| ui.text(Rect::new(lx, y, PANEL_LABEL_W - 24.0, PANEL_ROW), s, font(12.5).semibold(), ui.t.text2);
    let note = |ui: &mut Ui, x: f32, y: f32, w: f32, s: &str| ui.text(Rect::new(x, y, w, PANEL_ROW), s, font(12.0), ui.t.text3);
    let mut ry = y + 8.0;

    // 역할
    label(ui, ry, "역할");
    if a.me {
        note(ui, cx, ry, cw, "자기 역할은 바꿀 수 없습니다");
    } else {
        let opts = ROLES.map(|r| (role_label(r), role == r, go(Op::Account { op: "role", name: a.name.clone(), role: Some(r.to_string()) })));
        segmented(ui, cx + 3.0 * 96.0 + 6.0, ry + 12.0, 96.0, &opts);
        note(ui, cx + 3.0 * 96.0 + 20.0, ry, cw - 3.0 * 96.0 - 20.0, "관리자로 올릴 때는 키로 승인");
    }
    ry += PANEL_ROW;
    ui.hline(lx, ry, pw - 36.0, t.border);

    // 보이는 저장소
    label(ui, ry, "보이는 저장소");
    if admin {
        note(ui, cx, ry, cw, "관리자는 항상 모든 저장소를 봅니다");
        ry += PANEL_ROW;
    } else {
        let all = mg.acct_repos.is_none();
        let opts = [("전부", all, ma(MAct::AcctReposAll(true))), ("고른 것만", !all, ma(MAct::AcctReposAll(false)))];
        segmented(ui, cx + 2.0 * 88.0 + 6.0, ry + 12.0, 88.0, &opts);
        let bx = cx + 2.0 * 88.0 + 6.0 + 10.0;
        let bw = ui.button_auto(bx, ry + 12.0, "저장", Btn::Primary, go(Op::Account { op: "repos", name: a.name.clone(), role: None }), !busy);
        let desc = match &mg.repo_names {
            Some(Err(e)) => format!("목록을 받지 못했습니다. {e}"),
            None => "목록을 받는 중…".into(),
            _ if all => "모든 저장소의 스택과 알림이 보입니다".into(),
            _ => "고른 저장소의 스택과 알림만 보입니다".into(),
        };
        note(ui, bx + bw + 14.0, ry, (px + pw - 18.0 - bx - bw - 14.0).max(0.0), &desc);
        ry += PANEL_ROW;
        if !all {
            let names = mg.repo_choices(a);
            let chosen = mg.acct_repos.as_deref().unwrap_or(&[]);
            let cols = if pw - PANEL_LABEL_W >= 360.0 { 2 } else { 1 };
            let colw = cw / cols as f32;
            if names.is_empty() {
                note(ui, cx, ry - 12.0, cw, "고를 저장소가 없습니다");
            }
            for (i, name) in names.iter().enumerate() {
                let (col, row) = (i % cols, i / cols);
                let rr = Rect::new(cx + col as f32 * colw - 6.0, ry + row as f32 * REPO_ROW, colw - 8.0, REPO_ROW - 4.0);
                if ui.hover(rr) {
                    ui.fill_round(rr, 6.0, t.text.alpha(0.05));
                }
                checkbox(ui, rr.x + 6.0, rr.y + 5.0, has_repo(chosen, name));
                ui.text(Rect::new(rr.x + 34.0, rr.y, rr.w - 40.0, rr.h), name, font(12.5), t.text);
                ui.hit(rr, ma(MAct::AcctRepoToggle(name.clone())));
            }
            ry += names.len().max(1).div_ceil(cols) as f32 * REPO_ROW + 10.0;
        }
    }
    ui.hline(lx, ry, pw - 36.0, t.border);

    // 비밀번호 재설정. 자기 계정은 서버가 받지 않는다(400 self): 내 계정 탭에서 바꾼다.
    label(ui, ry, "비밀번호 재설정");
    let protected = app.account_protected(&a.name);
    if a.me {
        note(ui, cx, ry, cw, "자기 비밀번호는 내 계정 탭에서 바꿉니다");
    } else {
        let fw = (cw - 110.0).min(260.0);
        ui.field(Rect::new(cx, ry + 9.0, fw, 38.0), EditId::MAcctPass, false);
        let hashing = matches!(&mg.sending, Some(Op::Account { op: "passwd", .. }));
        let bw = ui.button_auto(cx + fw + 8.0, ry + 12.0, if hashing { "준비하는 중…" } else { "바꾸기" }, Btn::Secondary, go(Op::Account { op: "passwd", name: a.name.clone(), role: None }), !busy);
        note(ui, cx + fw + 8.0 + bw + 14.0, ry, (cw - fw - bw - 30.0).max(0.0), if protected { "10자 이상 · 이 PC의 키로 승인" } else { "10자 이상" });
    }
    ry += PANEL_ROW;
    ui.hline(lx, ry, pw - 36.0, t.border);

    // OTP 해제 · 삭제. 자기 계정에는 내놓지 않는다.
    label(ui, ry, "그 밖");
    if a.me {
        note(ui, cx, ry, cw, "자기 계정은 OTP를 해제하거나 지울 수 없습니다");
    } else {
        let w1 = ui.button_auto(cx, ry + 12.0, "OTP 해제", Btn::Secondary, go(Op::Account { op: "clear_otp", name: a.name.clone(), role: None }), !busy && a.otp);
        let w2 = ui.button_auto(cx + w1 + 8.0, ry + 12.0, "계정 삭제", Btn::Secondary, go(Op::Account { op: "remove", name: a.name.clone(), role: None }), !busy);
        let hint = if protected { "OTP 해제는 이 PC의 키로 승인합니다. 지워도 서명 키는 남습니다" } else { "지워도 그 계정으로 등록한 서명 키는 남습니다" };
        note(ui, cx + w1 + w2 + 30.0, ry, (cw - w1 - w2 - 30.0).max(0.0), hint);
    }
    panel.bottom()
}

// ───────────────────────── GitHub ─────────────────────────

fn github_tab(ui: &mut Ui, app: &App, x: f32, mut y: f32, w: f32) -> f32 {
    let t = ui.t;
    let mg = &app.manage;
    let busy = mg.busy();
    let gh = app.status.as_ref().and_then(|s| s.github.as_ref());

    // 상태는 이 PC 의 조회 토큰으로 받는다. 받지 못했거나 서버가 뺐으면 없다고 말하지 않는다.
    let hidden = match &app.status {
        None => Some("서버 상태를 아직 받지 못했습니다. 이 PC가 서버에 등록되어 있고 연결되어야 보입니다."),
        Some(s) if !s.remote_stacks.given => Some("토큰 상태와 소유자 목록은 관리자 계정으로 등록한 PC에서만 보입니다. 아래 요청은 여기서도 보낼 수 있습니다."),
        _ => None,
    };
    y = section_title(ui, x, y, w, "토큰 상태");
    match gh {
        None if hidden.is_some() => y = banner(ui, x, y, w, Tone::Neutral, glyph::INFO, hidden.unwrap_or_default()),
        None => {
            set_card(ui, x, y, w, 1);
            set_row(ui, x, y, w, 0.0, "토큰 없음", "서버에 GitHub 토큰이 없습니다. 아래에서 넣으세요");
            y += SET_ROW + 16.0;
        }
        Some(g) => {
            let excess = g.excess.as_ref().filter(|e| !e.is_empty());
            set_card(ui, x, y, w, 2);
            let (label, tone, desc) = match g.token.as_deref() {
                Some("ok") => ("정상", Tone::Ok, format!("{} 토큰", g.kind.as_deref().unwrap_or("종류 모름"))),
                Some("rejected") => ("거부됨", Tone::Danger, "GitHub가 토큰을 받지 않습니다 (만료·폐기). 새 토큰으로 바꾸세요".to_string()),
                Some("invalid") => ("형식 오류", Tone::Danger, "서버의 토큰 파일 형식이 올바르지 않습니다. 새 토큰으로 바꾸세요".to_string()),
                _ => ("알 수 없음", Tone::Neutral, "아직 확인하지 않았습니다".to_string()),
            };
            let row = set_row(ui, x, y, w, 120.0, "토큰", &desc);
            let pw = ui.measure(label, font(11.5).semibold()) + 16.0;
            ui.pill(row.right() - 18.0 - pw, y + 21.0, label, tone);
            y += SET_ROW;
            let expires = match &g.expires {
                Some(_) => format!("만료 {}", when(&g.expires)),
                None => "만료일 없음".into(),
            };
            let perm = match (&g.excess, excess) {
                (None, _) => "권한은 아직 확인하지 않았습니다".to_string(),
                (_, Some(x)) => format!("필요 없는 권한: {}", x.join(", ")),
                _ => "읽기 권한만 있습니다".to_string(),
            };
            let row = set_row(ui, x, y, w, 120.0, &expires, &perm);
            let (label, tone) = match (&g.excess, excess) {
                (None, _) => ("확인 전", Tone::Neutral),
                (_, Some(_)) => ("권한 과다", Tone::Warn),
                _ => ("읽기 전용", Tone::Ok),
            };
            let pw = ui.measure(label, font(11.5).semibold()) + 16.0;
            ui.pill(row.right() - 18.0 - pw, y + 21.0, label, tone);
            y += SET_ROW + 16.0;
            if excess.is_some() {
                let text = if g.kind.as_deref() == Some("classic") {
                    "classic 토큰은 읽기 전용으로 만들 수 없습니다. fine-grained 토큰으로 바꾸세요."
                } else {
                    "토큰에 쓰기 권한이 있습니다. 토큰이 새면 저장소를 바꿀 수 있습니다. 읽기 전용 토큰으로 바꾸세요."
                };
                y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, text);
            }
        }
    }
    y += 10.0;

    // 토큰 교체
    y = section_title(ui, x, y, w, "토큰 교체");
    let help = "fine-grained 토큰을 만들고 저장소 권한에서 Metadata, Contents, Actions 를 Read-only 로만 주세요. 쓰기 권한은 주지 않습니다.";
    let hh = ui.wrap_height(help, font(12.5), w - 40.0);
    let h = 18.0 + hh + 14.0 + 38.0 + 20.0;
    let card = Rect::new(x, y, w, h);
    ui.fill_round(card, 10.0, t.card);
    ui.stroke_round(card, 10.0, t.border, 1.0);
    let mut fy = y + 18.0;
    fy += ui.text_wrap(x + 20.0, fy, w - 40.0, help, font(12.5), t.text2) + 14.0;
    let bw = ui.measure("교체", font(13.0).semibold()) + 28.0;
    ui.field(Rect::new(x + 20.0, fy, w - 40.0 - bw - 8.0, 38.0), EditId::MGhToken, false);
    ui.button(Rect::new(x + w - 20.0 - bw, fy + 3.0, bw, 32.0), "교체", Btn::Primary, go(Op::GhToken), !busy);
    y += h + 26.0;

    // 저장소 소유자
    y = section_title(ui, x, y, w, "저장소 소유자");
    let rs = app.status.as_ref().map(|s| &s.remote_stacks);
    let owners = rs.map(|r| r.owners.as_slice()).unwrap_or(&[]);
    let added = rs.map(|r| r.owners_added.as_slice()).unwrap_or(&[]);
    if !owners.is_empty() {
        set_card(ui, x, y, w, owners.len());
        for o in owners {
            let mine = added.iter().any(|a| a.eq_ignore_ascii_case(o));
            let row = set_row(ui, x, y, w, 110.0, o, if mine { "관리 화면에서 추가함" } else { "토큰 소유자 또는 서버 설정에 적힌 소유자 (여기서 지울 수 없음)" });
            if mine {
                let bw = ui.measure("삭제", font(13.0).semibold()) + 28.0;
                ui.button(Rect::new(row.right() - 18.0 - bw, y + 15.0, bw, 32.0), "삭제", Btn::Secondary, go(Op::OwnerRemove(o.clone())), !busy);
            }
            y += SET_ROW;
        }
        y += 14.0;
    }
    let blocker = app.approve_blocker().err();
    let note = match &blocker {
        Some(why) => format!("소유자를 더하면 그 소유자의 저장소를 스택으로 추가할 수 있게 됩니다. 이 PC의 키로 승인해야 합니다. {why}"),
        None => "소유자를 더하면 그 소유자의 저장소를 스택으로 추가할 수 있게 됩니다. 이 PC의 키로 승인합니다.".to_string(),
    };
    let nh = ui.wrap_height(&note, font(12.5), w - 40.0);
    let h = 18.0 + nh + 14.0 + 38.0 + 20.0;
    let card = Rect::new(x, y, w, h);
    ui.fill_round(card, 10.0, t.card);
    ui.stroke_round(card, 10.0, t.border, 1.0);
    let mut fy = y + 18.0;
    fy += ui.text_wrap(x + 20.0, fy, w - 40.0, &note, font(12.5), if blocker.is_some() { t.warn } else { t.text2 }) + 14.0;
    let bw = ui.measure("추가 (승인)", font(13.0).semibold()) + 28.0;
    ui.field(Rect::new(x + 20.0, fy, w - 40.0 - bw - 8.0, 38.0), EditId::MOwner, false);
    ui.button(Rect::new(x + w - 20.0 - bw, fy + 3.0, bw, 32.0), "추가 (승인)", Btn::Primary, go(Op::OwnerAdd(String::new())), !busy && blocker.is_none());
    y + h + 26.0
}

// ───────────────────────── 서버 설정 ─────────────────────────

fn server_tab(ui: &mut Ui, app: &App, x: f32, mut y: f32, w: f32) -> f32 {
    let mg = &app.manage;
    let Some(s) = mg.settings else {
        return banner(ui, x, y, w, Tone::Neutral, glyph::INFO, "서버 설정을 불러오는 중입니다…");
    };
    let blocker = app.approve_blocker().err();
    y = section_title(ui, x, y, w, "보안");
    // "서명 키 등록 시 관리자 승인"은 서버 0.13 부터 항상 켜져 있고 끌 수 없어 보이지 않는다.
    set_card(ui, x, y, w, 1);
    let (key, on) = ("require_otp", s.require_otp);
    let desc = if on { "켜짐. OTP 없는 계정은 로그인할 수 없습니다" } else { "꺼짐. 비밀번호만으로도 로그인됩니다" };
    let row = set_row(ui, x, y, w, 60.0, setting_label(key), desc);
    ui.toggle(row.right() - 58.0, y + 20.0, on, go(Op::Setting { key, value: !on }));
    y += SET_ROW;
    y += 14.0;
    let note = match blocker {
        Some(why) => format!("끄는 것(느슨하게 바꾸는 것)은 이 PC의 키로 승인해야 합니다. {why}"),
        None => "끄는 것(느슨하게 바꾸는 것)은 이 PC의 키로 승인합니다. 켜는 것은 승인 없이 됩니다.".to_string(),
    };
    let note = format!("{note} 새 서명 키는 항상 이미 허용된 키의 승인으로 들어갑니다.");
    y += ui.text_wrap(x + 2.0, y, w - 4.0, &note, font(12.0), ui.t.text3);
    let _ = mg.busy();
    y + 26.0
}
