//! 암호·확인 창, 경보 창, 첫 실행 안내.

use signet::api::Repo;
use signet::deps;
use signet::util::{fmt_local_str, fmt_relative_str, short_hash};

use crate::app::{taken_by, Action, App, EditId, EnrollPhase, ObStep, Onboard, Prompt, ScrollId, StackDialog, StackPhase};
use crate::net::StackOp;
use crate::gfx::{font, glyph, rgb, Align, Btn, Rect, Tone, Ui};

/// 줄인 지문. 서버가 준 값이라 모양을 믿지 않는다: 영문·숫자가 아닌 글자가 섞였으면 자르지 않고 그대로 둔다.
pub fn short_fp(fp: &str) -> String {
    let body = fp.strip_prefix("SHA256:").unwrap_or(fp);
    if body.len() > 16 && body.is_ascii() {
        format!("SHA256:{}…{}", &body[..8], &body[body.len() - 6..])
    } else {
        fp.to_string()
    }
}

/// 서명 키의 지문 형식인가: `SHA256:` 과 base64 43자. 서버가 보내는 지문은 항상 이 형식이다.
pub fn valid_fp(fp: &str) -> bool {
    fp.strip_prefix("SHA256:").is_some_and(|b| b.len() == 43 && b.bytes().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'+' | b'/')))
}

/// 지문 전체를 두 줄로 나눈 것. 한 줄에 다 넣으면 창 폭에 잘려 뒤쪽을 비교할 수 없다.
pub fn fp_lines(fp: &str) -> (&str, &str) {
    fp.split_at_checked(29).unwrap_or((fp, ""))
}

// ───────────────────────── 암호 · 확인 창 ─────────────────────────

/// 승인 창에 지문을 끝까지 보일 때 늘어나는 높이.
pub const APPROVE_FP_H: f32 = 72.0;

/// 암호 창의 원래 높이. 화면이 낮으면 창은 이보다 낮게 열리고, 그때는 [`prompt`] 가 좁혀 그린다.
pub fn prompt_height(p: &Prompt) -> f32 {
    match &p.approve {
        Some(a) => 486.0 + if a.fp.is_some() { APPROVE_FP_H } else { 0.0 },
        None if p.job.is_some() => 486.0,
        None => 336.0,
    }
}

pub fn prompt(ui: &mut Ui, app: &App) {
    let t = ui.t;
    let Some(p) = &app.prompt else { return };
    let (w, h) = (ui.w, ui.h);
    let pad = 28.0;
    let inner = w - pad * 2.0;
    // 화면이 낮아 창이 줄었다: 표식을 빼고 사이를 좁혀 암호 칸과 버튼이 창 안에 남게 한다.
    let tight = h < prompt_height(p) - 1.0;

    // Windows 에서는 제목 표시줄이 없는 창이라 닫기 버튼을 직접 둔다. 바탕 어디를 잡아도 창이 움직인다.
    if cfg!(windows) {
        ui.caption_button(Rect::new(w - 46.0, 0.0, 46.0, 32.0), glyph::WIN_CLOSE, Action::PromptCancel, true);
    }
    if !tight {
        ui.mark(Rect::new((w - 52.0) / 2.0, 26.0, 52.0, 52.0), rgb(0x6B7482));
        // 잠금 상태를 알리는 작은 배지
        let bx = w / 2.0 + 18.0;
        ui.circle(bx, 70.0, 12.0, t.bg);
        ui.circle(bx, 70.0, 10.0, t.text2);
        ui.icon(Rect::new(bx - 10.0, 60.0, 20.0, 20.0), glyph::LOCK, 10.5, rgb(0xFFFFFF));
    }

    let title = if let Some(a) = &p.approve {
        a.title()
    } else if p.job.is_some() {
        "서명하려면 잠금을 해제하세요"
    } else {
        "키 잠금 해제"
    };
    ui.text_aligned(Rect::new(pad, if tight { 14.0 } else { 94.0 }, inner, 28.0), title, font(18.0).bold(), t.text, Align::Center);
    let key_line = match &app.key {
        Some(k) => format!("{} · {}", app.key_name(), short_fp(&k.fingerprint)),
        None => app.key_name(),
    };
    let mut y = if tight { 50.0 } else { 160.0 };
    if !tight {
        ui.text_aligned(Rect::new(pad, 124.0, inner, 18.0), &key_line, font(12.5), t.text2, Align::Center);
    }
    let gap = if tight { 10.0 } else { 18.0 };
    if let Some(a) = &p.approve {
        // 무엇을, 무엇에, 어느 서버에 승인하는지. 이 서명은 이 요청 한 번에만 쓰인다.
        // 새 키를 승인할 때는 지문을 끝까지 보인다. 서명은 지문에 하고, 이름은 서버가 준 것이라 믿을 수 없다.
        let more = if a.fp.is_some() { APPROVE_FP_H } else { 0.0 };
        let card = Rect::new(pad, y, inner, 134.0 + more);
        ui.fill_round(card, 10.0, t.warn_soft);
        let label = |ui: &mut Ui, ly: f32, s: &str| ui.text(Rect::new(card.x + 16.0, ly, 64.0, 18.0), s, font(11.5).semibold(), t.text3);
        let vx = card.x + 84.0;
        let vw = card.w - 100.0;
        label(ui, y + 14.0, "할 일");
        ui.text(Rect::new(vx, y + 13.0, vw, 20.0), &a.what, font(13.5).semibold(), t.text);
        label(ui, y + 44.0, "대상");
        ui.text(Rect::new(vx, y + 43.0, vw, 20.0), &a.target, font(13.5), t.text);
        if let Some(fp) = &a.fp {
            label(ui, y + 74.0, "지문");
            let (head, tail) = fp_lines(fp);
            ui.text(Rect::new(vx, y + 73.0, vw, 18.0), head, font(12.0).mono(), t.text);
            ui.text(Rect::new(vx, y + 91.0, vw, 18.0), tail, font(12.0).mono(), t.text);
            ui.text(Rect::new(card.x + 16.0, y + 116.0, card.w - 32.0, 18.0), "새 PC의 Signet에 보이는 지문과 같을 때만 승인하세요.", font(11.5).semibold(), t.warn);
        }
        label(ui, y + 74.0 + more, "서버");
        ui.text(Rect::new(vx, y + 73.0 + more, vw, 20.0), &a.server, font(13.5), t.text);
        ui.text(Rect::new(card.x + 16.0, y + 104.0 + more, card.w - 32.0, 18.0), "이 승인은 이 요청 한 번에만, 5분 안에 쓰입니다.", font(11.5), t.text2);
        y += 134.0 + more + gap;
    } else if let Some(job) = &p.job {
        // 어느 저장소의 어떤 커밋인지
        let card = Rect::new(pad, y, inner, 134.0);
        ui.fill_round(card, 10.0, t.neutral_soft);
        let label = |ui: &mut Ui, ly: f32, s: &str| ui.text(Rect::new(card.x + 16.0, ly, 64.0, 18.0), s, font(11.5).semibold(), t.text3);
        let vx = card.x + 84.0;
        let vw = card.w - 100.0;

        label(ui, y + 14.0, "저장소");
        let name = std::path::Path::new(&job.repo.toplevel).file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
        ui.text(Rect::new(vx, y + 13.0, vw, 20.0), &name, font(13.5).semibold(), t.text);
        ui.text(Rect::new(vx, y + 33.0, vw, 16.0), &job.repo.toplevel, font(11.5), t.text3);

        label(ui, y + 60.0, "브랜치");
        match &job.repo.branch {
            Some(b) => {
                ui.pill(vx, y + 59.0, b, Tone::Accent);
            }
            None => ui.text(Rect::new(vx, y + 60.0, vw, 18.0), "분리된 HEAD", font(13.0), t.text2),
        }

        label(ui, y + 92.0, job.payload.kind.label());
        let subject = if job.payload.subject.is_empty() { "(제목 없음)" } else { &job.payload.subject };
        ui.text(Rect::new(vx, y + 91.0, vw, 20.0), subject, font(13.5), t.text);
        if let Some(a) = &job.payload.author {
            ui.text(Rect::new(vx, y + 110.0, vw, 16.0), &format!("작성자 {a}"), font(11.5), t.text3);
        }
        y += 134.0 + gap;
    }

    ui.text(Rect::new(pad + 2.0, y, inner, 18.0), &if tight { format!("키 암호 · {key_line}") } else { "키 암호".to_string() }, font(12.0).semibold(), t.text2);
    y += 24.0;
    ui.field(Rect::new(pad, y, inner, 42.0), EditId::PromptPass, p.error.is_some());
    y += 50.0;
    if let Some(e) = &p.error {
        ui.text(Rect::new(pad + 2.0, y, inner, 18.0), e, font(12.5), t.danger);
    } else if p.approve.is_some() {
        ui.text(Rect::new(pad + 2.0, y, inner, 18.0), "승인은 잠금이 풀려 있어도 매번 암호를 묻습니다.", font(12.0), t.text3);
    } else if p.job.is_none() {
        ui.text(Rect::new(pad + 2.0, y, inner, 18.0), "잠금을 풀면 다음 서명부터 암호를 묻지 않습니다.", font(12.0), t.text3);
    }

    // 버튼
    let by = h - if tight { 12.0 } else { 28.0 } - 40.0;
    let bw = (inner - 12.0) / 2.0;
    let go = if p.approve.is_some() {
        if p.busy { "서명하는 중…" } else { "승인하고 보내기" }
    } else {
        match (p.job.is_some(), p.busy) {
        (true, false) => "잠금 해제하고 서명",
        (true, true) => "서명하는 중…",
        (false, false) => "잠금 해제",
        (false, true) => "확인하는 중…",
        }
    };
    ui.button(Rect::new(pad, by, bw, 40.0), "취소", Btn::Secondary, Action::PromptCancel, !p.busy);
    ui.button(Rect::new(pad + bw + 12.0, by, bw, 40.0), go, Btn::Primary, Action::PromptSubmit, !p.busy);
}

// ───────────────────────── 경보 창 ─────────────────────────

pub fn alert(ui: &mut Ui, app: &App) {
    let t = ui.t;
    let (w, h) = (ui.w, ui.h);
    ui.fill(Rect::new(0.0, 0.0, w, h), t.card);
    ui.stroke_round(Rect::new(0.0, 0.0, w, h), 0.0, t.border, 1.0);
    ui.fill(Rect::new(0.0, 0.0, 4.0, h), t.danger);
    let Some(a) = app.alerts.last() else { return };
    ui.icon_tile(Rect::new(20.0, 18.0, 36.0, 36.0), glyph::ERROR, Tone::Danger);
    let tx = 68.0;
    let tw = w - tx - 18.0;
    ui.text(Rect::new(tx, 16.0, tw, 20.0), &a.title, font(14.0).bold(), t.text);
    ui.clip(Rect::new(tx, 40.0, tw, 72.0));
    ui.text_wrap(tx, 40.0, tw, &a.detail, font(12.5), t.text2);
    ui.unclip();
    if app.alerts.len() > 1 {
        ui.text(Rect::new(20.0, h - 46.0, 120.0, 32.0), &format!("외 {}건", app.alerts.len() - 1), font(12.0), t.text3);
    }
    ui.button(Rect::new(w - 18.0 - 96.0, h - 46.0, 96.0, 32.0), "알림 보기", Btn::Primary, Action::AlertOpen, true);
    ui.button(Rect::new(w - 18.0 - 96.0 - 10.0 - 68.0, h - 46.0, 68.0, 32.0), "닫기", Btn::Secondary, Action::AlertDismiss, true);
}

// ───────────────────────── 첫 실행 안내 ─────────────────────────

const CARD_W: f32 = 560.0;

fn radio(ui: &mut Ui, cx: f32, cy: f32, on: bool) {
    let t = ui.t;
    if on {
        ui.circle(cx, cy, 9.0, t.accent);
        ui.circle(cx, cy, 3.5, rgb(0xFFFFFF));
    } else {
        ui.circle(cx, cy, 9.0, t.field_border);
        ui.circle(cx, cy, 7.5, t.field);
    }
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

/// 고를 수 있는 카드 하나 (라디오 + 제목 + 설명).
fn option_card(ui: &mut Ui, r: Rect, on: bool, title: &str, sub: &str, right_w: f32, action: Action) {
    let t = ui.t;
    ui.fill_round(r, 10.0, if on { t.accent_soft } else { t.card });
    ui.stroke_round(r, 10.0, if on { t.accent } else { t.border }, if on { 1.5 } else { 1.0 });
    if !on && ui.hover(Rect::new(r.x, r.y, r.w, 62.0)) {
        ui.fill_round(r, 10.0, t.text.alpha(0.03));
    }
    radio(ui, r.x + 24.0, r.y + 31.0, on);
    ui.text(Rect::new(r.x + 46.0, r.y + 11.0, r.w - 62.0 - right_w, 20.0), title, font(13.5).semibold(), t.text);
    ui.text(Rect::new(r.x + 46.0, r.y + 32.0, r.w - 62.0 - right_w, 17.0), sub, font(12.0), t.text2);
    ui.hit(Rect::new(r.x, r.y, r.w, 62.0), action);
}

fn labeled_field(ui: &mut Ui, x: f32, y: f32, w: f32, label: &str, id: EditId, error: bool) {
    ui.text(Rect::new(x + 2.0, y, w, 18.0), label, font(12.0).semibold(), ui.t.text2);
    ui.field(Rect::new(x, y + 22.0, w, 38.0), id, error);
}

fn status_box(ui: &mut Ui, x: f32, y: f32, w: f32, tone: Tone, g: char, text: &str) -> f32 {
    let (fg, bg) = ui.tone(tone);
    let th = ui.wrap_height(text, font(13.0), w - 56.0);
    let h = th + 22.0;
    ui.fill_round(Rect::new(x, y, w, h), 9.0, bg);
    ui.icon(Rect::new(x + 12.0, y + 8.0, 24.0, 24.0), g, 15.0, fg);
    ui.text_wrap(x + 44.0, y + 11.0, w - 56.0, text, font(13.0), ui.t.text);
    h + 14.0
}

/// 카드의 높이. 내용에 따라 달라진다.
fn card_height(ui: &mut Ui, app: &App, ob: &Onboard, w: f32) -> f32 {
    let err = ob.error.as_ref().map(|e| ui.wrap_height(e, font(13.0), w - 56.0) + 36.0).unwrap_or(0.0);
    let body = match ob.step {
        ObStep::Key => 52.0 + 72.0 + if ob.use_new { 72.0 + 128.0 } else { 72.0 },
        ObStep::Enroll => {
            let boxed = |ui: &mut Ui, text: &str| ui.wrap_height(text, font(13.0), w - 56.0) + 36.0;
            match ob.phase {
                EnrollPhase::Waiting | EnrollPhase::Done { .. } => 52.0 + 56.0 + 90.0 + replaces_text(ob).map(|s| boxed(ui, s)).unwrap_or(0.0),
                EnrollPhase::Pending => 52.0 + 56.0 + boxed(ui, PENDING_TEXT) + replaces_text(ob).map(|s| boxed(ui, s)).unwrap_or(0.0),
                _ => {
                    52.0 + 56.0
                        + if ob.phase == EnrollPhase::ConfirmReplace { boxed(ui, REPLACE_ASK) } else { 0.0 }
                        + if ob.ask_server { 72.0 } else { 30.0 }
                        + 72.0
                        + 72.0
                        + if ob.need_otp { 72.0 } else { 0.0 }
                        + 30.0
                }
            }
        }
        ObStep::Git => 78.0 + 30.0 + 58.0,
    };
    let missing = deps_box_text(app, ob).map(|s| ui.wrap_height(&s, font(13.0), w - 56.0) + 22.0 + 10.0 + 32.0 + 18.0).unwrap_or(0.0);
    96.0 + missing + body + err + 78.0
}

/// 시작하기 화면에서 빠진 프로그램을 알리는 텍스트. 등록 단계는 서버만 쓰므로 보이지 않는다.
fn deps_box_text(app: &App, ob: &Onboard) -> Option<String> {
    let d = app.deps.as_ref().filter(|d| !d.ok() && ob.step != ObStep::Enroll)?;
    let parts: Vec<String> = [(deps::Dep::OpenSsh, "OpenSSH"), (deps::Dep::Git, "git")]
        .into_iter()
        .filter(|(dep, _)| !d.tool(*dep).ok())
        .map(|(dep, name)| format!("{name}: {}.", crate::views::dep_desc(dep, d.tool(dep))))
        .collect();
    Some(format!("서명에 필요한 프로그램이 준비되지 않았습니다. {}", parts.join(" ")))
}

/// 빠진 프로그램 알림과 설치 버튼. 설치를 마치면 알아서 다시 확인해 사라진다.
fn deps_box(ui: &mut Ui, app: &App, ob: &Onboard, x: f32, mut y: f32, w: f32) -> f32 {
    let (Some(text), Some(d)) = (deps_box_text(app, ob), app.deps.as_ref()) else { return y };
    let (fg, bg) = ui.tone(Tone::Danger);
    let th = ui.wrap_height(&text, font(13.0), w - 56.0);
    let h = th + 22.0 + 10.0 + 32.0 + 12.0;
    ui.fill_round(Rect::new(x, y, w, h), 9.0, bg);
    ui.icon(Rect::new(x + 12.0, y + 8.0, 24.0, 24.0), glyph::WARNING, 15.0, fg);
    ui.text_wrap(x + 44.0, y + 11.0, w - 56.0, &text, font(13.0), ui.t.text);
    let mut bx = x + 44.0;
    let by = y + th + 22.0 + 4.0;
    for (dep, name) in [(deps::Dep::OpenSsh, "OpenSSH"), (deps::Dep::Git, "git")] {
        if !d.tool(dep).ok() {
            let label = format!("{name} {}", crate::views::install_label(d, dep));
            bx += ui.button_auto(bx, by, &label, Btn::Primary, Action::InstallDep(dep), true) + 8.0;
        }
    }
    ui.button_auto(bx, by, "다시 확인", Btn::Secondary, Action::DepsRecheck, true);
    y += h + 14.0;
    y
}

pub fn onboard(ui: &mut Ui, app: &App) {
    let t = ui.t;
    let Some(ob) = &app.onboard else { return };
    let (w, h) = (ui.w, ui.h);
    ui.fill(Rect::new(0.0, 0.0, w, h), t.sidebar);

    let cw = CARD_W.min(w - 48.0);
    let inner = cw - 64.0;
    let ch = card_height(ui, app, ob, inner);
    let cx = (w - cw) / 2.0;
    let cy = ((h - ch) / 2.0 - 8.0).max(44.0);
    let card = Rect::new(cx, cy, cw, ch);
    ui.fill_round(Rect::new(cx, cy + 3.0, cw, ch), 16.0, rgb(0x000000).alpha(if t.dark { 0.25 } else { 0.05 }));
    ui.fill_round(card, 16.0, t.card);
    ui.stroke_round(card, 16.0, t.border, 1.0);

    let x = cx + 32.0;
    let mut y = cy + 28.0;
    ui.mark(Rect::new(x, y, 40.0, 40.0), t.brand);
    let (title, sub) = match (ob.step, ob.single) {
        (ObStep::Key, false) => ("Signet 시작하기", "서명 키 설정"),
        (ObStep::Key, true) => ("서명 키 바꾸기", "이 PC에서 서명에 쓸 키"),
        (ObStep::Enroll, _) => ("서버에 등록", "공개 키 등록, 토큰 발급"),
        (ObStep::Git, _) => ("git 연동", "gpg.ssh.program에 등록"),
    };
    ui.text(Rect::new(x + 54.0, y - 1.0, inner - 190.0, 24.0), title, font(17.0).bold(), t.text);
    ui.text(Rect::new(x + 54.0, y + 22.0, inner - 190.0, 18.0), sub, font(12.5), t.text2);
    if !ob.single {
        // 단계 표시
        let steps = [ObStep::Key, ObStep::Enroll, ObStep::Git];
        let cur = steps.iter().position(|s| *s == ob.step).unwrap_or(0);
        let mut sx = card.right() - 32.0 - 3.0 * 26.0 - 2.0 * 14.0;
        for i in 0..3 {
            let (bg, fg) = if i < cur {
                (t.ok_soft, t.ok)
            } else if i == cur {
                (t.accent, rgb(0xFFFFFF))
            } else {
                (t.neutral_soft, t.text3)
            };
            ui.circle(sx + 13.0, y + 20.0, 13.0, bg);
            if i < cur {
                ui.icon(Rect::new(sx, y + 7.0, 26.0, 26.0), glyph::CHECK, 11.0, fg);
            } else {
                ui.text_aligned(Rect::new(sx, y + 7.0, 26.0, 26.0), &(i + 1).to_string(), font(12.0).bold(), fg, Align::Center);
            }
            if i < 2 {
                ui.hline(sx + 28.0, y + 20.0, 10.0, t.border);
            }
            sx += 40.0;
        }
    }
    y += 40.0 + 28.0;
    y = deps_box(ui, app, ob, x, y, inner);

    match ob.step {
        ObStep::Key => y = step_key(ui, ob, x, y, inner),
        ObStep::Enroll => y = step_enroll(ui, app, ob, x, y, inner),
        ObStep::Git => y = step_git(ui, app, ob, x, y, inner),
    }
    if let Some(e) = &ob.error {
        status_box(ui, x, y, inner, Tone::Danger, glyph::ERROR, e);
    }

    // 아래 버튼
    let by = card.bottom() - 28.0 - 36.0;
    let right = card.right() - 32.0;
    let (primary, primary_action, secondary): (&str, Action, Option<(&str, Action)>) = match ob.step {
        ObStep::Key => (
            match (ob.busy, ob.use_new, ob.single) {
                (true, _, _) => "키를 만드는 중…",
                (_, true, _) => "키 만들기",
                (_, false, true) => "이 키 사용",
                (_, false, false) => "다음",
            },
            Action::ObKeyNext,
            ob.single.then_some(("닫기", Action::ObClose)),
        ),
        ObStep::Enroll => match ob.phase {
            EnrollPhase::Done { .. } | EnrollPhase::Pending => (
                if ob.single { "닫기" } else { "다음" },
                Action::ObEnroll,
                ob.replaces.then_some(("다른 이름으로 다시 등록", Action::ObRename)),
            ),
            EnrollPhase::Waiting => ("서버 반영 대기 중…", Action::ObEnroll, Some(("건너뛰기", Action::ObSkip))),
            EnrollPhase::Checking => ("이름 확인 중…", Action::ObEnroll, None),
            EnrollPhase::ConfirmReplace => ("덮어쓰고 등록", Action::ObEnroll, Some(("이름 바꾸기", Action::ObRename))),
            EnrollPhase::Sending => ("보내는 중…", Action::ObEnroll, None),
            EnrollPhase::Signing => ("키로 서명하는 중…", Action::ObEnroll, None),
            EnrollPhase::Idle => ("등록", Action::ObEnroll, Some((if ob.single { "닫기" } else { "나중에" }, Action::ObSkip))),
        },
        ObStep::Git => ("등록", Action::ObGitRegister, Some(("나중에", Action::ObSkip))),
    };
    let pw = ui.measure(primary, font(13.0).semibold()) + 40.0;
    ui.button(Rect::new(right - pw, by, pw, 36.0), primary, Btn::Primary, primary_action, !ob.busy);
    if let Some((label, action)) = secondary {
        let sw = ui.measure(label, font(13.0).semibold()) + 32.0;
        ui.button(Rect::new(right - pw - 10.0 - sw, by, sw, 36.0), label, Btn::Secondary, action, true);
    }
}

fn step_key(ui: &mut Ui, ob: &Onboard, x: f32, mut y: f32, w: f32) -> f32 {
    let t = ui.t;
    y += ui.text_wrap(x, y, w, "커밋 서명에 쓸 키를 고릅니다. 키 암호는 부팅 후 첫 서명 때 한 번만 입력하고, 저장하지 않습니다.", font(13.0), t.text2).max(36.0) + 14.0;

    let a = Rect::new(x, y, w, 62.0);
    let sub = if ob.existing_path.is_empty() { "키 파일을 고르세요 (개인 키 또는 .pub)".to_string() } else { ob.existing_path.clone() };
    option_card(ui, a, !ob.use_new, "기존 키 사용", &sub, 100.0, Action::ObUseExisting);
    ui.button(Rect::new(a.right() - 14.0 - 88.0, a.y + 15.0, 88.0, 32.0), "찾아보기…", Btn::Secondary, Action::ObBrowseKey, !ob.busy);
    y += 72.0;

    let bh = if ob.use_new { 62.0 + 128.0 } else { 62.0 };
    let b = Rect::new(x, y, w, bh);
    option_card(ui, b, ob.use_new, "새 키 만들기", &format!("ed25519 · {}", ob.new_path), 0.0, Action::ObUseNew);
    if ob.use_new {
        let fx = b.x + 46.0;
        let fw = (b.w - 46.0 - 20.0 - 12.0) / 2.0;
        labeled_field(ui, fx, b.y + 66.0, fw, "키 암호 (8자 이상)", EditId::NewPass, false);
        labeled_field(ui, fx + fw + 12.0, b.y + 66.0, fw, "암호 확인", EditId::NewPass2, false);
        ui.text_wrap(fx, b.y + 140.0, b.w - 46.0 - 20.0, "암호는 저장하지 않습니다. 잊어버리면 복구할 수 없어 새 키를 만들어 다시 등록해야 합니다.", font(12.0), t.text3);
    }
    y + bh + 10.0
}

/// 등록은 접수됐지만 관리자가 승인해야 할 때 보이는 안내 (0.13 부터 첫 키가 아니면 항상 그렇다).
/// 같은 이름의 기기가 있어서 기다리는 경우도 이 안내 하나로 알린다 (`replaces_text` 가 덧붙는다).
const PENDING_TEXT: &str = "등록 요청을 보냈습니다. 관리자의 승인을 기다립니다. 이미 허용된 키가 있는 PC의 관리 화면에서 승인하면 배포 상태와 알림이 보이기 시작합니다. 승인할 PC가 없으면 서버에서 signet add-signer로 넣습니다.";

/// 등록 전 확인에서 같은 이름의 기기가 있을 때 (명세 5.1).
const REPLACE_ASK: &str = "같은 이름의 기기가 있습니다. 등록하면 그 기기는 다시 등록해야 합니다. 덮어쓰거나 기기 이름을 바꾸세요.";

/// 등록 응답에 `replaces` 가 있을 때의 안내 (명세 5절, v0.11).
fn replaces_text(ob: &Onboard) -> Option<&'static str> {
    if !ob.replaces {
        return None;
    }
    Some(match ob.phase {
        EnrollPhase::Pending => "같은 이름의 기존 기기는 이 키가 승인되면 조회가 끊깁니다. 피하려면 다른 이름으로 다시 등록하세요.",
        _ => "같은 이름의 기존 기기는 조회가 끊깁니다. 그 기기는 다시 등록해야 합니다.",
    })
}

fn step_enroll(ui: &mut Ui, app: &App, ob: &Onboard, x: f32, mut y: f32, w: f32) -> f32 {
    let t = ui.t;
    let intro = "signet 계정으로 이 PC의 공개 키를 서버에 등록합니다. 등록하면 배포 상태와 알림을 받을 수 있습니다.";
    y += ui.text_wrap(x, y, w, intro, font(13.0), t.text2).max(36.0) + 14.0;

    // 등록할 키
    let kr = Rect::new(x, y, w, 44.0);
    ui.fill_round(kr, 9.0, t.neutral_soft);
    ui.icon(Rect::new(kr.x + 10.0, kr.y, 28.0, 44.0), glyph::FINGERPRINT, 15.0, t.text2);
    let fp = app.key.as_ref().map(|k| k.fingerprint.clone()).unwrap_or_else(|| "키를 읽는 중…".into());
    ui.text(Rect::new(kr.x + 42.0, kr.y, kr.w - 54.0, 44.0), &fp, font(12.5).mono(), t.text);
    y += 56.0;

    match ob.phase {
        EnrollPhase::Waiting => {
            y += status_box(ui, x, y, w, Tone::Accent, glyph::INFO, "등록 요청을 보냈습니다. 서버에 반영되는 중입니다. 보통 몇 초 걸립니다.");
        }
        EnrollPhase::Done { visible: true } => {
            y += status_box(ui, x, y, w, Tone::Ok, glyph::COMPLETED, "등록됐습니다. 곧 '서명 키 등록' 알림이 오는데, 방금 한 등록이면 정상입니다.");
        }
        EnrollPhase::Pending => {
            y += status_box(ui, x, y, w, Tone::Warn, glyph::INFO, PENDING_TEXT);
        }
        EnrollPhase::Done { visible: false } => {
            y += status_box(ui, x, y, w, Tone::Warn, glyph::WARNING, "요청은 보냈지만 30초 안에 서버에서 확인되지 않았습니다. 잠시 후 '서명 키' 화면에서 확인하세요.");
        }
        _ => {
            if ob.phase == EnrollPhase::ConfirmReplace {
                y += status_box(ui, x, y, w, Tone::Warn, glyph::WARNING, REPLACE_ASK);
            }
            if ob.ask_server {
                labeled_field(ui, x, y, w, "서버 주소 (https://…/ops/v1)", EditId::ServerUrl, false);
                y += 72.0;
            } else {
                // 주소는 빌드에 고정됐거나 이미 정해졌다. 어디에 등록하는지만 보인다.
                let host = app.settings.server_url.trim_start_matches("https://").trim_start_matches("http://");
                ui.icon(Rect::new(x, y, 18.0, 20.0), glyph::GLOBE, 12.0, t.text3);
                ui.text(Rect::new(x + 22.0, y, w - 22.0, 20.0), &format!("서버  {host}"), font(12.5), t.text2);
                y += 30.0;
            }
            labeled_field(ui, x, y, w, "기기 이름 (영문·숫자·. _ -)", EditId::Device, false);
            y += 72.0;
            let fw = (w - 12.0) / 2.0;
            labeled_field(ui, x, y, fw, "아이디", EditId::User, false);
            labeled_field(ui, x + fw + 12.0, y, fw, "비밀번호", EditId::Password, false);
            y += 72.0;
            if ob.need_otp {
                labeled_field(ui, x, y, fw, "OTP 코드 (6자리)", EditId::Otp, false);
                ui.text_wrap(x + fw + 14.0, y + 22.0, fw - 4.0, "OTP를 사용하는 계정입니다. 코드는 한 번만 쓸 수 있습니다.", font(12.0), t.text3);
                y += 72.0;
            }
            ui.text_wrap(x + 2.0, y, w - 4.0, "비밀번호와 OTP는 저장하지 않습니다.", font(12.0), t.text3);
            y += 30.0;
        }
    }
    if matches!(ob.phase, EnrollPhase::Waiting | EnrollPhase::Done { .. } | EnrollPhase::Pending) {
        if let Some(text) = replaces_text(ob) {
            y += status_box(ui, x, y, w, Tone::Warn, glyph::WARNING, text);
        }
    }
    y
}

fn step_git(ui: &mut Ui, app: &App, ob: &Onboard, x: f32, mut y: f32, w: f32) -> f32 {
    let t = ui.t;
    y += ui.text_wrap(x, y, w, "커밋에 서명할 때 Signet을 쓰도록 gpg.ssh.program에 등록할까요? 이 PC의 모든 저장소에 적용됩니다 (global). 기존 값은 보관했다가 해제하면 되돌립니다. 설정에서 언제든 켜고 끌 수 있습니다.", font(13.0), t.text2).max(54.0) + 14.0;
    let current = match &app.git.global_program {
        Some(v) => format!("지금 값 (global): {v}"),
        None if app.git.loaded => "지금 값 (global): 없음 (git 기본값 ssh-keygen)".to_string(),
        None => "지금 값을 읽는 중…".to_string(),
    };
    ui.text(Rect::new(x + 2.0, y, w, 18.0), &current, font(12.0).mono(), t.text3);
    y += 30.0;

    let row = Rect::new(x, y, w, 46.0);
    checkbox(ui, x + 4.0, y + 4.0, ob.git_signing);
    ui.text(Rect::new(x + 32.0, y + 2.0, w - 32.0, 20.0), "git 서명 설정도 함께 적용", font(13.0).semibold(), t.text);
    ui.text(Rect::new(x + 32.0, y + 23.0, w - 32.0, 17.0), "gpg.format=ssh · user.signingkey=이 키 · commit.gpgsign · tag.gpgsign", font(11.5), t.text3);
    ui.hit(row, Action::ObGitSigning);
    y += 58.0;
    y
}

// ───────────────────────── 스택 요청 (등록·제외·재배포·일시정지·승인·되돌리기) ─────────────────────────

const STACK_CARD_W: f32 = 620.0;
const REPO_ROW_H: f32 = 42.0;
const STACK_LOGIN_INTRO: &str = "signet 계정으로 로그인합니다. 로그인은 10분 동안만 유지됩니다.";
const STACK_LOADING: &str = "저장소 목록을 불러오는 중입니다. 몇 초 걸립니다.";
const STACK_WAITING: &str = "요청이 접수됐습니다. 서버가 확인한 결과를 기다리는 중입니다. 보통 몇 초 걸립니다.";
const STACK_NO_RESULT: &str = "요청은 접수됐지만 결과 알림이 아직 오지 않았습니다. 알림 화면에서 확인하세요.";
const STACK_REMOVED: &str = "스택을 제외했습니다. 자동 배포를 멈췄습니다.";
const STACK_REMOVED_CLEANUP: &str = "스택을 제외했습니다. 자동 배포를 멈췄습니다. 고른 정리는 서버가 30초 안에 하고, 결과는 알림으로 옵니다.";
const STACK_DOWN_LABEL: &str = "컨테이너도 내리기";
const STACK_WIPE_LABEL: &str = "배포 폴더도 지우기 (.env와 데이터 포함)";
const CLEANUP_ROW_H: f32 = 34.0;
const STACK_REQUESTED: &str = "재배포 요청이 접수됐습니다. 30초 안에 배포가 시작됩니다. 마지막 커밋이 이미 배포돼 있거나 실패 상태가 아니면 아무 일도 일어나지 않습니다.";
const STACK_KEY_GUIDE: &str = "서버가 저장소를 읽으려면 이 배포 키를 GitHub에 등록해야 합니다. 등록할 때 'Allow write access'는 체크하지 않습니다.";
const STACK_CONFIG_NOTE: &str = "도메인과 헬스체크는 여기서 입력하지 않습니다. 도메인은 서버의 리버스 프록시에 직접 적고, compose 파일에 healthcheck가 있으면 서버가 통과할 때까지 기다립니다.";
const STACK_NO_BRANCHES: &str = "서버가 이 저장소의 브랜치 목록을 읽지 못합니다. 브랜치 이름을 직접 입력하세요.";

/// 제외 창의 안내. `cleanup` 은 고른 정리다 (`none`·`containers`·`all`). `signed` 는 서명한 승인을 받는 서버인가.
fn stack_remove_text(name: &str, cleanup: &str, signed: bool) -> String {
    let what = match cleanup {
        "all" => "컨테이너를 내리고 서버의 배포 폴더를 통째로 지웁니다. 폴더에 둔 .env와 데이터도 같이 지워지고 되돌릴 수 없습니다. 이름 붙은 볼륨과 GitHub 저장소는 그대로입니다.",
        "containers" => "컨테이너를 내립니다. 서버의 폴더와 볼륨, GitHub 저장소는 그대로입니다. 같은 이름·저장소·브랜치로 다시 등록하면 복구됩니다.",
        _ => "서버의 폴더·컨테이너와 GitHub 저장소는 그대로입니다. 같은 이름·저장소·브랜치로 다시 등록하면 복구됩니다.",
    };
    let sign = if signed { " 이 PC의 서명 키로 승인합니다." } else { "" };
    format!("{name}의 자동 배포를 멈춥니다. {what}{sign}")
}

fn stack_removed_text(d: &StackDialog) -> &'static str {
    if d.cleanup() == "none" {
        STACK_REMOVED
    } else {
        STACK_REMOVED_CLEANUP
    }
}

fn stack_redeploy_text(name: &str) -> String {
    format!("{name}의 마지막 커밋 배포를 한 번 더 시도합니다. 서명·이력·CI 확인은 처음과 똑같이 다시 합니다. 다른 커밋으로 되돌리는 기능은 아닙니다.")
}

/// 확인 단계에 보이는 텍스트. 무엇이 일어나는지만 적는다.
fn stack_confirm_text(d: &StackDialog) -> String {
    let name = &d.name;
    let commit = short_hash(&d.commit);
    match d.op {
        StackOp::Remove => stack_remove_text(name, d.cleanup(), d.signed),
        StackOp::Pause => format!("{name}의 배포를 멈춥니다. 감시와 서명 판정은 계속됩니다."),
        StackOp::Resume => format!("{name}의 배포를 재개합니다. 지금의 마지막 커밋부터 다시 판정합니다."),
        StackOp::Approve => format!("{name}의 {commit} 배포를 승인합니다. 승인한 계정이 배포 기록에 남습니다."),
        StackOp::Reject => format!("{name}의 {commit} 배포를 거부합니다. 이 커밋은 배포되지 않습니다."),
        StackOp::Rollback => format!("고른 배포본으로 되돌리고 {name} 배포를 일시정지합니다. 재개하면 마지막 커밋이 다시 배포됩니다."),
        StackOp::AcceptHistory => format!(
            "{name}의 브랜치 이력이 바뀌어 {commit}이 배포본에서 이어지지 않습니다. 이 커밋을 새 기준으로 받아 배포합니다. 이 PC의 서명 키로 승인합니다. 직접 이력을 바꾼 것이 아니면 받지 마세요."
        ),
        _ => stack_redeploy_text(name),
    }
}

/// 요청마다 다른 말: (창 제목, 보내는 버튼, 조심할 일인가).
fn stack_op_words(op: StackOp) -> (&'static str, &'static str, bool) {
    match op {
        StackOp::Add => ("스택 등록", "등록", false),
        StackOp::Remove => ("스택 제외", "제외", true),
        StackOp::Redeploy => ("재배포", "재배포", false),
        StackOp::Pause => ("배포 일시정지", "일시정지", true),
        StackOp::Resume => ("배포 재개", "재개", false),
        StackOp::Approve => ("배포 승인", "승인", false),
        StackOp::Reject => ("승인 거부", "거부", true),
        StackOp::Rollback => ("되돌리기", "되돌리기", true),
        StackOp::AcceptHistory => ("이력 이어 받기", "서명하고 받기", true),
    }
}

const TARGET_ROW_H: f32 = 46.0;

/// 확인 텍스트 아래에 더 그리는 것의 높이: 일시정지의 사유 칸, 되돌리기의 배포본 목록, 승인할 커밋의 제목.
/// `room` 은 창 안에 남은 높이다. 배포본 목록은 거기까지만 늘리고 나머지는 스크롤해서 본다(두 줄은 항상 보인다).
fn confirm_extra_height(d: &StackDialog, room: f32) -> f32 {
    match d.op {
        StackOp::Pause => 60.0 + 14.0,
        StackOp::Remove if d.signed => CLEANUP_ROW_H * 2.0 + 14.0,
        StackOp::Rollback => {
            let all = d.targets.len() as f32 * TARGET_ROW_H + 8.0;
            all.min((room - 14.0).max(TARGET_ROW_H * 2.0 + 8.0)) + 14.0
        }
        StackOp::Approve | StackOp::Reject | StackOp::AcceptHistory if d.subject.is_some() => 44.0 + 14.0,
        _ => 0.0,
    }
}

fn confirm_extra(ui: &mut Ui, d: &StackDialog, x: f32, y: f32, w: f32, extra: f32) {
    let t = ui.t;
    match d.op {
        StackOp::Pause => labeled_field(ui, x, y, w, "사유 (선택, 200자까지)", EditId::StackReason, false),
        StackOp::Remove if d.signed => {
            // 제외하면서 정리할 것. 폴더를 지우려면 컨테이너부터 내려야 해서, 고르면 위의 것도 같이 켜진다.
            for (i, (label, on, action)) in [(STACK_DOWN_LABEL, d.down, Action::StackToggleDown), (STACK_WIPE_LABEL, d.wipe, Action::StackToggleWipe)].into_iter().enumerate() {
                let ry = y + i as f32 * CLEANUP_ROW_H;
                ui.text(Rect::new(x + 2.0, ry, w - 56.0, 22.0), label, font(13.0), t.text);
                ui.toggle(x + w - 40.0, ry, on, action);
            }
        }
        StackOp::Rollback => {
            let list = Rect::new(x, y, w, extra - 14.0);
            ui.fill_round(list, 9.0, t.field);
            ui.stroke_round(list, 9.0, t.field_border, 1.0);
            let view = list.inset(1.0);
            let off = ui.scroll_begin(ScrollId::Targets, view);
            for (i, target) in d.targets.iter().enumerate() {
                let r = Rect::new(x + 5.0, y + 5.0 - off + i as f32 * TARGET_ROW_H, w - 10.0, TARGET_ROW_H - 2.0);
                let on = d.target == Some(i);
                if on {
                    ui.fill_round(r, 7.0, t.accent_soft);
                    ui.stroke_round(r, 7.0, t.accent, 1.0);
                } else if ui.hover(r) {
                    ui.fill_round(r, 7.0, t.hover);
                }
                radio(ui, r.x + 18.0, r.y + r.h / 2.0, on);
                let hw = ui.measure("0000000", font(12.5).mono()) + 4.0;
                ui.text(Rect::new(r.x + 36.0, r.y, hw, r.h), short_hash(&target.commit), font(12.5).mono(), t.text);
                let at = target.finished_at.as_deref().map(fmt_local_str).unwrap_or_default();
                let aw = (ui.measure(&at, font(12.0)) + 4.0).min(r.w * 0.4);
                ui.text(Rect::new(r.x + 36.0 + hw + 10.0, r.y, r.w - 36.0 - hw - 10.0 - aw - 22.0, r.h), target.subject.as_deref().unwrap_or(""), font(13.0), t.text);
                ui.text_aligned(Rect::new(r.right() - aw - 12.0, r.y, aw, r.h), &at, font(12.0), t.text3, Align::Right);
                ui.hit(r, Action::StackPickTarget(i));
            }
            ui.scroll_end(ScrollId::Targets, view, d.targets.len() as f32 * TARGET_ROW_H + 6.0);
        }
        StackOp::Approve | StackOp::Reject | StackOp::AcceptHistory => {
            if let Some(subject) = &d.subject {
                let r = Rect::new(x, y, w, 44.0);
                ui.fill_round(r, 9.0, t.neutral_soft);
                let hw = ui.measure("0000000", font(12.5).mono()) + 4.0;
                ui.text(Rect::new(r.x + 14.0, r.y, hw, r.h), short_hash(&d.commit), font(12.5).mono(), t.text2);
                ui.text(Rect::new(r.x + 14.0 + hw + 10.0, r.y, r.w - hw - 38.0, r.h), subject, font(13.0), t.text);
            }
        }
        _ => {}
    }
}

fn stack_added_text(title: &str, has_key: bool) -> String {
    let head = if title.is_empty() { "스택이 등록됐습니다".to_string() } else { title.to_string() };
    if has_key {
        format!("{head}. 배포 키를 등록하면 서버가 저장소를 읽고 첫 배포를 시작합니다.")
    } else {
        format!("{head}. 서버가 저장소를 읽으면 첫 배포를 시작합니다.")
    }
}

fn box_height(ui: &mut Ui, text: &str, w: f32) -> f32 {
    ui.wrap_height(text, font(13.0), w - 56.0) + 36.0
}

/// 브랜치 고르기 칩. `draw` 가 false 면 높이만 잰다. 이미 등록된 브랜치는 고를 수 없다.
fn branch_chips(ui: &mut Ui, repo: &Repo, picked: &str, x: f32, y: f32, w: f32, draw: bool) -> f32 {
    let t = ui.t;
    let f = font(12.5).semibold();
    let (mut cx, mut row) = (x, 0usize);
    for b in repo.branches.as_deref().unwrap_or(&[]) {
        let taken = taken_by(repo, b).is_some();
        let label = if taken { format!("{b} · 등록됨") } else { b.clone() };
        let cw = (ui.measure(&label, f) + 24.0).min(w);
        if cx + cw > x + w + 0.5 && cx > x {
            cx = x;
            row += 1;
        }
        if row >= 3 {
            break;
        }
        if draw {
            let r = Rect::new(cx, y + row as f32 * 38.0, cw, 32.0);
            let on = !taken && b == picked;
            if on {
                ui.fill_round(r, 16.0, t.accent);
            } else {
                ui.fill_round(r, 16.0, if taken { t.neutral_soft } else { t.field });
                if !taken {
                    ui.stroke_round(r, 16.0, t.field_border, 1.0);
                    if ui.hover(r) {
                        ui.fill_round(r, 16.0, t.text.alpha(0.05));
                    }
                }
            }
            ui.text_aligned(r, &label, f, if on { rgb(0xFFFFFF) } else if taken { t.text3 } else { t.text }, Align::Center);
            if !taken {
                ui.hit(r, Action::StackPickBranch(b.clone()));
            }
        }
        cx += cw + 8.0;
    }
    (row.min(2) + 1) as f32 * 38.0 - 6.0
}

/// 저장소·브랜치·이름을 고르는 부분에서 목록을 뺀 나머지의 높이.
fn picker_rest(ui: &mut Ui, d: &StackDialog, w: f32) -> f32 {
    let mut h = 22.0 + 14.0;
    if let Some(repo) = d.picked() {
        h += 22.0;
        h += if repo.branches.is_some() { branch_chips(ui, repo, &d.branch, 0.0, 0.0, w, false) } else { 38.0 + 6.0 + ui.wrap_height(STACK_NO_BRANCHES, font(12.0), w) };
        h += 14.0 + 60.0 + 14.0;
    }
    h + ui.wrap_height(STACK_CONFIG_NOTE, font(12.0), w) + 6.0
}

fn picker(ui: &mut Ui, d: &StackDialog, x: f32, mut y: f32, w: f32, list_h: f32) -> f32 {
    let t = ui.t;
    ui.text(Rect::new(x + 2.0, y, 80.0, 18.0), "저장소", font(12.0).semibold(), t.text2);
    if let Some(note) = &d.repos_note {
        ui.text_aligned(Rect::new(x + 70.0, y, w - 72.0, 18.0), note, font(12.0), t.warn, Align::Right);
    }
    y += 22.0;
    let list = Rect::new(x, y, w, list_h);
    ui.fill_round(list, 9.0, t.field);
    ui.stroke_round(list, 9.0, t.field_border, 1.0);
    if d.repos.is_empty() {
        ui.text_aligned(list, "고를 수 있는 저장소가 없습니다.", font(13.0), t.text3, Align::Center);
    } else {
        let inner = list.inset(1.0);
        let off = ui.scroll_begin(ScrollId::Repos, inner);
        let mut ry = inner.y + 4.0 - off;
        for (i, repo) in d.repos.iter().enumerate() {
            let r = Rect::new(inner.x + 4.0, ry, inner.w - 8.0, REPO_ROW_H - 4.0);
            let on = d.selected == Some(i);
            if on {
                ui.fill_round(r, 7.0, t.accent_soft);
                ui.stroke_round(r, 7.0, t.accent, 1.0);
            } else if ui.hover(r) {
                ui.fill_round(r, 7.0, t.hover);
            }
            let nf = font(13.5).semibold();
            let nw = ui.measure(&repo.name, nf).min(r.w * 0.5);
            ui.text(Rect::new(r.x + 12.0, r.y, nw + 2.0, r.h), &repo.name, nf, t.text);
            if repo.private {
                ui.pill(r.x + 12.0 + nw + 10.0, r.y + (r.h - 20.0) / 2.0, "비공개", Tone::Neutral);
            }
            // 오른쪽: 이미 등록된 스택이 있으면 그것을, 없으면 마지막 push 시각을 적는다.
            let side = if repo.stacks.is_empty() {
                repo.pushed_at.as_deref().map(fmt_relative_str).unwrap_or_default()
            } else {
                let names: Vec<String> = repo.stacks.iter().map(|s| format!("{} ({})", s.name, s.branch.as_deref().unwrap_or("main"))).collect();
                format!("등록됨: {}", names.join(", "))
            };
            ui.text_aligned(Rect::new(r.x + r.w * 0.5, r.y, r.w * 0.5 - 12.0, r.h), &side, font(12.0), t.text3, Align::Right);
            ui.hit(r, Action::StackPickRepo(i));
            ry += REPO_ROW_H;
        }
        ui.scroll_end(ScrollId::Repos, inner, d.repos.len() as f32 * REPO_ROW_H + 4.0);
    }
    y += list_h + 14.0;

    if let Some(repo) = d.picked() {
        ui.text(Rect::new(x + 2.0, y, w, 18.0), "브랜치", font(12.0).semibold(), t.text2);
        y += 22.0;
        if repo.branches.is_some() {
            y += branch_chips(ui, repo, &d.branch, x, y, w, true);
        } else {
            ui.field(Rect::new(x, y, (w - 12.0) / 2.0, 38.0), EditId::StackBranch, false);
            y += 38.0 + 6.0;
            y += ui.text_wrap(x + 2.0, y, w, STACK_NO_BRANCHES, font(12.0), t.text3);
        }
        y += 14.0;
        let fw = (w - 12.0) / 2.0;
        labeled_field(ui, x, y, fw, "스택 이름 (영문 소문자·숫자·-)", EditId::StackName, false);
        ui.text_wrap(x + fw + 14.0, y + 24.0, fw - 4.0, "서버에서 배포 폴더 이름이 됩니다. 고칠 수 있습니다.", font(12.0), t.text3);
        y += 60.0 + 14.0;
    }
    y += ui.text_wrap(x + 2.0, y, w, STACK_CONFIG_NOTE, font(12.0), t.text3) + 6.0;
    y
}

/// 스택 등록·제외·재배포 창. 로그인 → (저장소 → 브랜치 →) 요청 → 결과 이벤트 순서로 바뀐다.
pub fn stack(ui: &mut Ui, app: &App) {
    let t = ui.t;
    let Some(d) = &app.stack_dlg else { return };
    let (w, h) = (ui.w, ui.h);
    ui.fill(Rect::new(0.0, 0.0, w, h), t.sidebar);

    let adding = d.op == StackOp::Add;
    let (title, go, careful) = stack_op_words(d.op);
    let cw = if adding || d.op == StackOp::Rollback { STACK_CARD_W } else { CARD_W }.min(w - 48.0);
    let inner = cw - 64.0;
    let login = matches!(d.phase, StackPhase::Login | StackPhase::LoggingIn);
    let ready = matches!(d.phase, StackPhase::Ready | StackPhase::Sending);
    let confirm_text = stack_confirm_text(d);
    let added_text = match &d.phase {
        StackPhase::Added { title, deploy_key } => stack_added_text(title, deploy_key.is_some()),
        _ => String::new(),
    };
    let err = d.error.as_ref().filter(|_| login || ready).map(|e| box_height(ui, e, inner)).unwrap_or(0.0);
    // 카드의 위아래 여백, 머리, 버튼, 오류를 뺀 높이
    let room = h - 40.0 - 20.0 - 96.0 - 78.0 - err;
    let extra = confirm_extra_height(d, room - box_height(ui, &confirm_text, inner));
    // 저장소 목록은 창 높이에 맞춰 늘이고 줄인다.
    let mut list_h = 0.0;
    let body = match &d.phase {
        StackPhase::Login | StackPhase::LoggingIn => ui.wrap_height(STACK_LOGIN_INTRO, font(13.0), inner).max(18.0) + 14.0 + 72.0 + if d.need_otp { 72.0 } else { 0.0 } + 26.0,
        StackPhase::Loading => box_height(ui, STACK_LOADING, inner),
        StackPhase::Ready | StackPhase::Sending if adding => {
            let rest = picker_rest(ui, d, inner);
            list_h = (room - rest).min(d.repos.len().max(2) as f32 * REPO_ROW_H + 6.0).clamp(REPO_ROW_H * 2.0 + 6.0, REPO_ROW_H * 6.0 + 6.0);
            rest + list_h
        }
        StackPhase::Ready | StackPhase::Sending => box_height(ui, &confirm_text, inner) + extra,
        StackPhase::Waiting => box_height(ui, STACK_WAITING, inner),
        StackPhase::Done { title } => box_height(ui, title, inner),
        StackPhase::Added { deploy_key, .. } => {
            box_height(ui, &added_text, inner) + if deploy_key.is_some() { ui.wrap_height(STACK_KEY_GUIDE, font(13.0), inner) + 12.0 + 44.0 + 8.0 } else { 0.0 }
        }
        StackPhase::Removed => box_height(ui, stack_removed_text(d), inner),
        StackPhase::Requested => box_height(ui, STACK_REQUESTED, inner),
        StackPhase::NoResult => box_height(ui, STACK_NO_RESULT, inner),
    };
    let ch = 96.0 + body + err + 78.0;
    let cx = (w - cw) / 2.0;
    let cy = ((h - ch) / 2.0 - 8.0).max(40.0);
    let card = Rect::new(cx, cy, cw, ch);
    ui.fill_round(Rect::new(cx, cy + 3.0, cw, ch), 16.0, rgb(0x000000).alpha(if t.dark { 0.25 } else { 0.05 }));
    ui.fill_round(card, 16.0, t.card);
    ui.stroke_round(card, 16.0, t.border, 1.0);

    let x = cx + 32.0;
    let mut y = cy + 28.0;
    ui.icon_tile(Rect::new(x, y, 40.0, 40.0), glyph::PACKAGE, if careful { Tone::Warn } else { Tone::Accent });
    let sub = match (d.op, login) {
        (StackOp::Add, true) => "1단계 · 로그인".to_string(),
        (StackOp::Add, false) if matches!(d.phase, StackPhase::Loading | StackPhase::Ready) => "2단계 · 저장소와 브랜치 고르기".to_string(),
        (_, _) if d.repo.is_empty() => d.name.clone(),
        (_, _) => format!("{} · {}", d.name, d.repo),
    };
    ui.text(Rect::new(x + 54.0, y - 1.0, inner - 54.0, 24.0), title, font(17.0).bold(), t.text);
    ui.text(Rect::new(x + 54.0, y + 22.0, inner - 54.0, 18.0), &sub, font(12.5), t.text2);
    y += 40.0 + 28.0;

    match &d.phase {
        StackPhase::Login | StackPhase::LoggingIn => {
            y += ui.text_wrap(x, y, inner, STACK_LOGIN_INTRO, font(13.0), t.text2).max(18.0) + 14.0;
            let fw = (inner - 12.0) / 2.0;
            labeled_field(ui, x, y, fw, "아이디", EditId::User, false);
            labeled_field(ui, x + fw + 12.0, y, fw, "비밀번호", EditId::Password, false);
            y += 72.0;
            if d.need_otp {
                labeled_field(ui, x, y, fw, "OTP 코드 (6자리)", EditId::Otp, false);
                ui.text_wrap(x + fw + 14.0, y + 22.0, fw - 4.0, "코드는 한 번만 쓸 수 있습니다. 틀렸으면 다음 코드를 기다려 입력하세요.", font(12.0), t.text3);
                y += 72.0;
            }
            ui.text(Rect::new(x + 2.0, y, inner, 18.0), "비밀번호와 OTP, 로그인 정보는 저장하지 않습니다.", font(12.0), t.text3);
            y += 26.0;
        }
        StackPhase::Loading => {
            status_box(ui, x, y, inner, Tone::Accent, glyph::INFO, STACK_LOADING);
        }
        StackPhase::Ready | StackPhase::Sending if adding => {
            y = picker(ui, d, x, y, inner, list_h);
        }
        StackPhase::Ready | StackPhase::Sending => {
            y += status_box(ui, x, y, inner, if careful { Tone::Warn } else { Tone::Accent }, if careful { glyph::WARNING } else { glyph::INFO }, &confirm_text);
            confirm_extra(ui, d, x, y, inner, extra);
            y += extra - 14.0;
        }
        StackPhase::Waiting => {
            status_box(ui, x, y, inner, Tone::Accent, glyph::INFO, STACK_WAITING);
        }
        StackPhase::Added { deploy_key, .. } => {
            y += status_box(ui, x, y, inner, Tone::Ok, glyph::COMPLETED, &added_text);
            if let Some(key) = deploy_key {
                y += ui.text_wrap(x, y, inner, STACK_KEY_GUIDE, font(13.0), t.text2) + 12.0;
                let kr = Rect::new(x, y, inner, 44.0);
                ui.fill_round(kr, 9.0, t.neutral_soft);
                ui.icon(Rect::new(kr.x + 10.0, kr.y, 28.0, 44.0), glyph::KEY, 15.0, t.text2);
                ui.text(Rect::new(kr.x + 42.0, kr.y, kr.w - 42.0 - 78.0, 44.0), key, font(12.5).mono(), t.text);
                ui.button(Rect::new(kr.right() - 70.0, kr.y + 6.0, 62.0, 32.0), "복사", Btn::Secondary, Action::Copy(key.clone()), true);
            }
        }
        StackPhase::Removed => {
            status_box(ui, x, y, inner, Tone::Ok, glyph::COMPLETED, stack_removed_text(d));
        }
        StackPhase::Requested => {
            status_box(ui, x, y, inner, Tone::Ok, glyph::COMPLETED, STACK_REQUESTED);
        }
        StackPhase::Done { title } => {
            status_box(ui, x, y, inner, Tone::Ok, glyph::COMPLETED, title);
        }
        StackPhase::NoResult => {
            status_box(ui, x, y, inner, Tone::Warn, glyph::WARNING, STACK_NO_RESULT);
        }
    }
    if login || ready {
        if let Some(e) = &d.error {
            status_box(ui, x, y + if ready && !adding { 14.0 } else { 0.0 }, inner, Tone::Danger, glyph::ERROR, e);
        }
    }

    // 아래 버튼
    let by = card.bottom() - 28.0 - 36.0;
    let right = card.right() - 32.0;
    let (primary, action, enabled, close): (&str, Action, bool, bool) = match &d.phase {
        StackPhase::Login => ("로그인", Action::StackSubmit, true, true),
        StackPhase::LoggingIn => ("로그인 중…", Action::StackSubmit, false, false),
        StackPhase::Loading => ("불러오는 중…", Action::StackSubmit, false, true),
        StackPhase::Ready => (go, Action::StackSubmit, if adding { d.picked().is_some() } else { d.op != StackOp::Rollback || d.target.is_some() }, true),
        StackPhase::Sending => ("보내는 중…", Action::StackSubmit, false, false),
        StackPhase::Waiting => ("결과를 기다리는 중…", Action::StackSubmit, false, true),
        StackPhase::Added { deploy_key: Some(_), .. } => ("GitHub에 배포 키 등록", Action::OpenDeployKeys(d.repo.clone()), true, true),
        _ => ("닫기", Action::StackClose, true, false),
    };
    let pw = ui.measure(primary, font(13.0).semibold()) + 40.0;
    ui.button(Rect::new(right - pw, by, pw, 36.0), primary, Btn::Primary, action, enabled);
    if close {
        let sw = ui.measure("닫기", font(13.0).semibold()) + 32.0;
        ui.button(Rect::new(right - pw - 10.0 - sw, by, sw, 36.0), "닫기", Btn::Secondary, Action::StackClose, true);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fingerprint_forms() {
        let fp = "SHA256:9ahFiHRfHQFX1afLEISGYA2NcCnuTIa2DsK09SStTtQ";
        assert!(valid_fp(fp));
        assert_eq!(short_fp(fp), "SHA256:9ahFiHRf…SStTtQ");
        let (a, b) = fp_lines(fp);
        assert_eq!(format!("{a}{b}"), fp); // 한 글자도 빠지지 않는다
        assert!(a.len() <= 29 && b.len() <= 29);
        // 서버가 준 이상한 값: 죽지 않고, 승인할 지문으로 받지도 않는다
        for bad in ["", "SHA256:", "SHA256:가나다라마바사아자차카타파하", "MD5:aa", "SHA256:9ahFiHRfHQFX1afLEISGYA2NcCnuTIa2DsK09SStTt\n"] {
            assert!(!valid_fp(bad), "{bad}");
            let _ = (short_fp(bad), fp_lines(bad));
        }
    }
}
