//! 가운데 목록: 배포 · 알림 · 기록 · 서명 키.

use signet::api::event_after;
use signet::util::fmt_relative_str;

use crate::app::{Action, App, AuthIssue, Conn, ScrollId, View};
use crate::gfx::{font, glyph, Align, Color, Rect, Tone, Ui};

use super::{folder_name, outcome_tone, severity_look, sig_label};

const ROW_H: f32 = 62.0;

// ───────────────────────── 가운데 목록 ─────────────────────────

pub(super) struct Row {
    glyph: char,
    tone: Tone,
    title: String,
    sub: String,
    right: String,
    dot: bool,
}

pub(super) fn rows_for(app: &App) -> Vec<Row> {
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
                    sub: format!("{} · {}", s.repo_label(), s.branch.as_deref().unwrap_or("?")),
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

pub(super) fn list_column(ui: &mut Ui, app: &App, r: Rect, rows: &[Row], sel: usize) {
    let t = ui.t;
    let (title, empty) = match app.view {
        View::Stacks => (
            "배포",
            match &app.conn {
                Conn::NoToken => "서버에 등록하면 배포 상태가 표시됩니다.",
                Conn::Unauthorized => match app.auth_issue() {
                    Some(AuthIssue::Pending) => "이 PC의 키가 관리자 승인을 기다리고 있습니다.\n승인되면 배포 상태가 표시됩니다.",
                    Some(AuthIssue::Declined) => "이 PC의 키 등록 요청이 거부되었습니다. 필요하면 서명 키 화면에서 다시 등록하세요.",
                    _ => "토큰 확인 필요. 서명 키 화면에서 다시 등록하세요.",
                },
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
