//! 배포 기록 하나의 로그 화면.

use signet::api::Deploy;
use signet::util::{fmt_local_str, short_hash};

use crate::app::{Action, App, DeployLogView, LogState, ScrollId};
use crate::gfx::{font, glyph, Btn, Rect, Tone, Ui};

use super::{banner, column, deploy_result_label};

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

/// 배포 기록 하나의 로그. 서버가 준 텍스트를 그대로 보여 주고, 단계가 바뀌는 줄(`── 이름`)만 눈에 띄게 한다.
pub(super) fn deploy_log_pane(ui: &mut Ui, app: &App, lv: &DeployLogView, r: Rect) {
    const LINE: f32 = 18.0;
    let t = ui.t;
    let (x, w) = column(r, 32.0, 1100.0);
    let mut y = r.y + 10.0;

    ui.icon_button(Rect::new(x - 6.0, y, 32.0, 32.0), glyph::BACK, Action::CloseDeployLog);
    ui.text(Rect::new(x + 34.0, y, w - 240.0, 32.0), "배포 로그", font(20.0).bold(), t.text);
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
    let has_log = |d: &Deploy| d.log.as_deref().is_some_and(|l| !l.trim().is_empty());
    if matches!(&lv.state, LogState::Loaded(d) if has_log(d)) {
        let mut right = x + w;
        for (label, a) in [("내보내기…", Action::ExportDeployLog), ("전체 복사", Action::CopyDeployLog)] {
            let bw = ui.measure(label, font(13.0).semibold()) + 28.0;
            ui.button(Rect::new(right - bw, r.y + 10.0, bw, 32.0), label, Btn::Secondary, a, true);
            right -= bw + 8.0;
        }
    }
    y += 28.0;

    // 머리는 그대로 두고 그 아래만 굴린다: 긴 로그의 끝에서도 버튼을 바로 누를 수 있다.
    let r = Rect::new(r.x, y, r.w, r.bottom() - y);
    let off = ui.scroll_begin(ScrollId::Detail, r);
    y += 4.0 - off;

    match &lv.state {
        LogState::Loading => {
            ui.text(Rect::new(x + 2.0, y, w, 20.0), "불러오는 중…", font(13.5), t.text2);
            y += 30.0;
        }
        LogState::Failed(e) => {
            y = banner(ui, x, y, w, Tone::Danger, glyph::ERROR, &format!("로그를 불러오지 못했습니다. {e}"));
        }
        LogState::Loaded(d) => match d.log.as_deref().filter(|_| has_log(d)) {
            None => {
                y = banner(ui, x, y, w, Tone::Neutral, glyph::INFO, "이 배포에는 로그가 없습니다.");
            }
            Some(log) => {
                if let Some(note) = d.log_cut() {
                    y = banner(ui, x, y, w, Tone::Neutral, glyph::INFO, &note);
                }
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
}
