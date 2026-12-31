//! 오른쪽 상세: 알림, 서명 기록, 서명 키. 스택은 `stack.rs`, 배포 로그는 `deploy_log.rs` 에 있다.

use signet::api::Event;
use signet::signlog::{Outcome, SignRecord};
use signet::util::{fmt_local_str, fmt_relative_str};

use crate::app::{Action, App, AuthIssue, Conn, ScrollId, View};
use crate::gfx::{font, glyph, Btn, Rect, Tone, Ui};

use super::deploy_log::deploy_log_pane;
use super::stack::stack_detail;
use super::{banner, column, f, folder_name, group, header, outcome_tone, pills, severity_look};

// ───────────────────────── 오른쪽 상세 ─────────────────────────

pub(super) fn detail_pane(ui: &mut Ui, app: &App, r: Rect, sel: usize) {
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
    match app.auth_issue() {
        Some(AuthIssue::Pending) => {
            y = banner(ui, x, y, w, Tone::Warn, glyph::INFO, "이 키가 관리자 승인을 기다리고 있습니다. 승인되면 자동으로 연결되니 다시 등록하지 않아도 됩니다.")
        }
        Some(AuthIssue::Declined) => {
            y = banner(ui, x, y, w, Tone::Danger, glyph::ERROR, "이 키의 등록 요청이 거부되었습니다. 필요하면 다시 등록하세요.")
        }
        Some(AuthIssue::Revoked) => {
            y = banner(ui, x, y, w, Tone::Danger, glyph::ERROR, "토큰 확인 필요. 토큰이 폐기됐거나 맞지 않습니다. 같은 키로 다시 등록하면 새 토큰을 받습니다.")
        }
        None => {}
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
    y + ui.text_wrap(x + 2.0, y, w - 4.0, "등록한 키는 관리자가 관리 화면이나 서버에서 지웁니다.", font(12.0), ui.t.text3) + 8.0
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
