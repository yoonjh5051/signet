//! 개요: 잠금 상태, 경고, 배포, 서버.

use signet::api::UpsStatus;
use signet::util::{fmt_local_str, fmt_relative_str, now_unix, parse_utc, short_hash};

use crate::app::{Action, App, ScrollId, View};
use crate::gfx::{font, glyph, Btn, Rect, Tone, Ui};

use super::{column, f, fmt_gb, group, meters, section_title, sig_label, stack_state, Meter};

/// 개요를 두 단으로 나누기 시작하는 내용 너비와, 두 단 사이의 간격.
const TWO_COL_MIN: f32 = 1100.0;
const COL_GAP: f32 = 28.0;

// ───────────────────────── 개요 ─────────────────────────

pub(super) fn overview(ui: &mut Ui, app: &App, r: Rect) {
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
