//! 왼쪽 메뉴: 잠금 카드, 화면 목록, 서버 연결.

use crate::app::{Action, App, Conn, View};
use crate::gfx::{font, glyph, Rect, Tone, Ui};

use super::SIDEBAR_TOP;

/// 왼쪽 메뉴 맨 위의 잠금 카드 높이.
const LOCK_CARD_H: f32 = 44.0;

// ───────────────────────── 왼쪽 메뉴 ─────────────────────────

pub(super) fn sidebar(ui: &mut Ui, app: &App, r: Rect) {
    let t = ui.t;
    ui.fill(r, t.sidebar);
    ui.mark(Rect::new(18.0, SIDEBAR_TOP + 18.0, 30.0, 30.0), t.brand);
    ui.text(Rect::new(58.0, SIDEBAR_TOP + 15.0, r.w - 70.0, 20.0), "Signet", font(15.5).bold(), t.text);
    let sub = if app.settings.device_name.is_empty() { "git 서명 키 관리".to_string() } else { app.settings.device_name.clone() };
    ui.text(Rect::new(58.0, SIDEBAR_TOP + 34.0, r.w - 70.0, 16.0), &sub, font(11.5), t.text3);

    // 잠금 상태
    let unlocked = app.unlocked();
    // 상태만 한 단어로 적는다 (키 이름은 서명 키 화면에 있다). 카드를 누르면 잠그거나 푼다.
    let card = Rect::new(12.0, SIDEBAR_TOP + 66.0, r.w - 24.0, LOCK_CARD_H);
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
