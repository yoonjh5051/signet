//! 설정: 잠금, 필요한 프로그램, git 연동, 화면, 알림, 서버.

use signet::settings::ThemeMode;
use signet::{deps, paths, settings};

use crate::app::{Action, App, AuthIssue, Conn, RegStatus, ScrollId, SigningState};
use crate::gfx::{font, Btn, Rect, Tone, Ui};

use super::{OS, TRAY};
use super::{column, section_title, segmented, set_card, set_row, SET_ROW};

const TOKEN_STORE: &str = if cfg!(windows) { "토큰은 Windows 자격 증명 관리자에 저장돼 있습니다" } else { "토큰은 macOS 키체인에 저장돼 있습니다" };

// ───────────────────────── 설정 ─────────────────────────

/// 빠진 프로그램을 설치하는 버튼의 이름. 무엇을 하는지 알 수 있게 방법을 붙인다.
pub(crate) fn install_label(d: &deps::Report, dep: deps::Dep) -> &'static str {
    match dep {
        deps::Dep::Git if d.winget => "설치 (winget)",
        deps::Dep::Git if cfg!(target_os = "macos") && d.git.health == deps::Health::Missing => "설치",
        deps::Dep::Git => "내려받기",
        deps::Dep::OpenSsh if cfg!(target_os = "macos") => "안내 열기",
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
            let ver = tool.version.as_deref().map(|v| format!("{v} 버전")).unwrap_or_else(|| "버전 알 수 없음".into());
            match (&tool.path, dep) {
                (Some(p), _) => format!("{ver} · {p}"),
                (None, deps::Dep::Git) => format!("{ver} · PATH의 git"),
                (None, deps::Dep::OpenSsh) => ver,
            }
        }
        deps::Health::Missing => match dep {
            deps::Dep::Git => "설치돼 있지 않습니다. 커밋 서명을 git에 등록할 수 없습니다".into(),
            deps::Dep::OpenSsh if cfg!(target_os = "macos") => "/usr/bin/ssh-keygen이 없습니다. 키를 만들거나 서명할 수 없습니다".into(),
            deps::Dep::OpenSsh => "Windows 기능 'OpenSSH 클라이언트'가 없습니다. 키를 만들거나 서명할 수 없습니다".into(),
        },
        deps::Health::TooOld => format!("{} 버전은 SSH 서명을 하지 못합니다. {}.{} 이상이 필요합니다", tool.version.as_deref().unwrap_or("지금"), min.0, min.1),
    }
}

/// 설정의 "필요한 프로그램": git 과 OpenSSH 가 있는지, 버전이 맞는지. 빠졌으면 설치 버튼.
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
            let (pill, tone) = if tool.health == deps::Health::Missing { ("없음", Tone::Danger) } else { ("버전 낮음", Tone::Danger) };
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

pub(super) fn settings_page(ui: &mut Ui, app: &App, r: Rect) {
    let t = ui.t;
    let off = ui.scroll_begin(ScrollId::Page, r);
    let (x, w) = column(r, 36.0, 760.0);
    let mut y = r.y + 10.0 - off;
    ui.text(Rect::new(x, y, 300.0, 30.0), "설정", font(22.0).bold(), t.text);
    y += 48.0;

    // 보안
    y = section_title(ui, x, y, w, "잠금");
    set_card(ui, x, y, w, 4);
    let row = set_row(ui, x, y, w, 292.0, "자동 잠금", "마지막 서명 뒤 이 시간이 지나면 잠급니다");
    let lock = app.settings.auto_lock_minutes;
    let opts = [(0, "안 함"), (5, "5분"), (15, "15분"), (60, "1시간"), (240, "4시간")].map(|(m, label)| (label, lock == m, Action::AutoLock(m)));
    segmented(ui, row.right() - 18.0, y + 15.0, 54.0, &opts);
    y += SET_ROW;
    let row = set_row(ui, x, y, w, 60.0, "화면을 잠그면 키도 잠금", if cfg!(windows) { "Win+L 등으로 화면이 잠길 때 함께 잠급니다" } else { "⌃⌘Q 등으로 화면이 잠길 때 함께 잠급니다" });
    ui.toggle(row.right() - 58.0, y + 20.0, app.settings.lock_on_session_lock, Action::ToggleSessionLock);
    y += SET_ROW;
    let row = set_row(ui, x, y, w, 60.0, "절전에 들어가면 잠금", "PC가 절전 모드로 들어갈 때 함께 잠급니다");
    ui.toggle(row.right() - 58.0, y + 20.0, app.settings.lock_on_sleep, Action::ToggleSleepLock);
    y += SET_ROW;
    let row = set_row(ui, x, y, w, 60.0, "창 없이 서명하면 알림", "키가 풀려 있어 묻지 않고 서명할 때마다 알립니다");
    ui.toggle(row.right() - 58.0, y + 20.0, app.settings.notify_silent_sign, Action::ToggleSilentSignNotify);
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
        // 오른쪽 버튼: 켜져 있으면 [비활성화][제거], 꺼져 있으면 [켜기][제거], 설정이 없으면 [적용].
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
    let row = set_row(ui, x, y, w, 250.0, "테마", &format!("'시스템'은 {OS} 설정을 따릅니다"));
    let mode = app.settings.theme;
    let opts = [(ThemeMode::System, "시스템"), (ThemeMode::Light, "밝게"), (ThemeMode::Dark, "어둡게")].map(|(m, label)| (label, mode == m, Action::Theme(m)));
    segmented(ui, row.right() - 18.0, y + 15.0, 72.0, &opts);
    y += SET_ROW;
    set_row(ui, x, y, w, 0.0, "왼쪽 메뉴 너비", "메뉴 오른쪽 경계를 끌어서 조절합니다");
    y += SET_ROW + 26.0;

    // 알림 · 일반
    y = section_title(ui, x, y, w, "알림 · 시작 · 종료");
    let muted = crate::tray::notifications_off();
    set_card(ui, x, y, w, if muted { 4 } else { 3 });
    if muted {
        let row = set_row(ui, x, y, w, 230.0, &format!("{OS} 알림이 꺼져 있습니다"), "배포와 서명 알림이 뜨지 않습니다. 긴급 알림 창은 그대로 뜹니다");
        let pw = ui.measure("꺼짐", font(11.5).semibold()) + 16.0;
        ui.pill(row.right() - 18.0 - 110.0 - 10.0 - pw, y + 21.0, "꺼짐", Tone::Warn);
        ui.button(Rect::new(row.right() - 18.0 - 110.0, y + 15.0, 110.0, 32.0), "알림 설정 열기", Btn::Secondary, Action::NotifySettings, true);
        y += SET_ROW;
    }
    let row = set_row(ui, x, y, w, 60.0, "정보 알림도 표시", &format!("긴급과 주의는 항상 알립니다. 켜면 정보 알림도 {OS} 알림으로 띄웁니다"));
    ui.toggle(row.right() - 58.0, y + 20.0, app.settings.notify_info, Action::ToggleNotifyInfo);
    y += SET_ROW;
    let row = set_row(ui, x, y, w, 60.0, if cfg!(windows) { "Windows 시작 시 실행" } else { "로그인할 때 실행" }, &format!("로그인하면 {TRAY}에서 시작합니다. 키는 잠긴 상태입니다"));
    ui.toggle(row.right() - 58.0, y + 20.0, app.autostart, Action::ToggleAutostart);
    y += SET_ROW;
    let desc = if app.settings.close_to_tray {
        if cfg!(windows) {
            "창을 닫아도 트레이에서 계속 실행합니다. 종료는 트레이 메뉴의 '끝내기'"
        } else {
            "창을 닫아도 메뉴 막대에서 계속 실행합니다. 종료는 아이콘을 오른쪽 클릭하고 '끝내기'"
        }
    } else {
        "창을 닫으면 앱이 종료되고 키가 잠깁니다. 다음 서명 때 다시 실행됩니다"
    };
    let row = set_row(ui, x, y, w, 60.0, if cfg!(windows) { "닫을 때 트레이로 최소화" } else { "창을 닫아도 계속 실행" }, desc);
    ui.toggle(row.right() - 58.0, y + 20.0, app.settings.close_to_tray, Action::ToggleCloseToTray);
    y += SET_ROW + 26.0;

    // 서버 · 데이터
    y = section_title(ui, x, y, w, "서버 · 데이터");
    set_card(ui, x, y, w, 2);
    let token = match &app.conn {
        Conn::NoToken => "토큰 없음 (서버 미등록)",
        Conn::Unauthorized => match app.auth_issue() {
            Some(AuthIssue::Pending) => "관리자 승인을 기다리는 중입니다",
            Some(AuthIssue::Declined) => "키 등록 요청이 거부되었습니다",
            _ => "토큰이 폐기됐거나 맞지 않습니다",
        },
        _ => TOKEN_STORE,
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
        "Signet {} · 이 PC에서 직접 빌드한 실행 파일입니다. 자동 업데이트는 없습니다. 서명은 {OS} OpenSSH가 처리합니다.{}",
        env!("CARGO_PKG_VERSION"),
        if app.settings.server_url.starts_with("http://") { " (테스트 서버 사용 중)" } else { "" }
    );
    y += ui.text_wrap(x + 2.0, y, w - 4.0, &about, font(12.0), t.text3);
    ui.scroll_end(ScrollId::Page, r, y + off - r.y + 28.0);
}
