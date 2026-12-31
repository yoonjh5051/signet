//! signet — 트레이(macOS 는 메뉴 막대)에 상주하는 git 서명 키 관리 에이전트.
//!
//! - 잠금 상태를 보여 주고, 잠긴 채로 서명 요청이 오면 암호 창을 띄운다.
//! - 서버 API에서 배포 상태와 이벤트를 받아 창과 운영체제의 알림으로 보여 준다 (조회 전용).
//!
//! 운영체제마다 다른 것은 `win`(창)·`tray`·`gfx` 의 `backend` 에만 있다. macOS 의 것은 `mac/` 에 있고, 이름과 뜻이 Windows 의 것과 같다.
#![cfg_attr(windows, windows_subsystem = "windows")]

mod app;
mod dialogs;
mod gfx;
mod manage;
mod manage_view;
mod net;
#[cfg(debug_assertions)]
mod preview;
mod signing;
#[cfg_attr(target_os = "macos", path = "mac/tray.rs")]
mod tray;
mod views;
#[cfg_attr(target_os = "macos", path = "mac/win.rs")]
mod win;

use signet::ipc::{self, Request};

use crate::app::{App, WinKind};
use crate::gfx::Gfx;
use crate::tray::Tray;
use crate::win::{Win, APP, GFX};

fn main() {
    let background = std::env::args().any(|a| a == "--background");
    #[cfg(debug_assertions)]
    if let Some(dir) = std::env::args().skip_while(|a| a != "--preview").nth(1) {
        return preview::run(&dir);
    }

    // 예기치 않게 죽으면 이유를 남긴다 (비밀 값은 들어가지 않는다).
    std::panic::set_hook(Box::new(|info| {
        let _ = std::fs::write(signet::paths::data_dir().join("crash.log"), format!("{info}\n"));
    }));

    // 어디서 띄웠든 작업 폴더를 앱이 있는 폴더로 옮긴다. 띄운 곳의 폴더(커밋하던 저장소 등)를 계속 쓰지 않는다.
    if let Some(dir) = signet::paths::exe_dir() {
        let _ = std::env::set_current_dir(dir);
    }

    // 이미 떠 있으면 그 창을 앞으로 가져오고 끝낸다.
    if ipc::tray_running() {
        if !background {
            let _ = ipc::call(&Request::Show);
        }
        return;
    }

    win::init();
    let Ok(mut gfx) = Gfx::new() else { return };
    let theme = win::system_theme();
    win::set_edit_theme(&theme);

    let (Some(main), Some(prompt), Some(alert)) = (Win::create(WinKind::Main), Win::create(WinKind::Prompt), Win::create(WinKind::Alert)) else {
        return;
    };
    let main_hwnd = main.hwnd;
    let tray = Tray::new(main_hwnd, &mut gfx, theme);
    for h in [main.hwnd, prompt.hwnd, alert.hwnd] {
        tray.dress(h);
        win::apply_dark_title(h, theme.dark);
    }

    let mut app = App::new([Some(main), Some(prompt), Some(alert)], tray, theme);
    // 설정에서 테마를 골랐으면 그것으로 바꾼다 (트레이 아이콘은 시스템 테마를 따른다).
    app.set_theme(win::theme_for(app.settings.theme));
    let onboarded = app.settings.onboarded;
    if app.start().is_err() {
        // 거의 동시에 뜬 다른 인스턴스가 먼저 자리를 잡았다.
        app.tray.remove();
        return;
    }
    APP.set(Some(app));
    GFX.set(Some(gfx));
    win::start_timers(main_hwnd);
    if !background || !onboarded {
        win::with_app(|a| a.show_main());
    }

    win::run_loop();
    win::with_app(|a| a.tray.remove());
}
