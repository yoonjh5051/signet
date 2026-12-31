//! 트레이 아이콘과 Windows 알림.

use windows::Win32::Foundation::HWND;
use windows::Win32::UI::Shell::{
    Shell_NotifyIconW, NIF_ICON, NIF_INFO, NIF_MESSAGE, NIF_TIP, NIIF_ERROR, NIIF_INFO, NIIF_WARNING, NIM_ADD, NIM_DELETE, NIM_MODIFY, NOTIFYICONDATAW,
};
use windows::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, HICON, SM_CXICON, SM_CXSMICON};

pub use crate::app::{Level, TrayState};
use crate::gfx::{self, rgb, Color, Gfx, Rect, Theme, BRAND, BRAND_DARK};
use crate::win::{self, WM_APP_TRAY};

/// 알림을 켜는 시스템 설정 화면.
pub const NOTIFY_SETTINGS: &str = "ms-settings:notifications";

/// macOS 와 이름을 맞춘 것. Windows 에서는 알림이 꺼져 있는지 보지 않는다.
pub fn notifications_off() -> bool {
    false
}

pub fn check_notifications() {}

pub struct Tray {
    hwnd: HWND,
    locked: HICON,
    /// 파란 아이콘은 밝은 테마용과 어두운 테마용을 둘 다 만들어 둔다 (`[밝게, 어둡게]`).
    unlocked: [HICON; 2],
    alert: [HICON; 2],
    big: [HICON; 2],
    dark: bool,
    state: TrayState,
    tip: String,
}

fn put(dst: &mut [u16], s: &str) {
    let n = dst.len() - 1;
    let mut i = 0;
    for u in s.encode_utf16() {
        if i >= n {
            break;
        }
        dst[i] = u;
        i += 1;
    }
    // 대리 쌍의 앞쪽만 남지 않게 한다.
    if i > 0 && (0xD800..0xDC00).contains(&dst[i - 1]) {
        i -= 1;
    }
    dst[i] = 0;
}

fn draw(gfx: &mut Gfx, size: i32, theme: Theme, bg: Color, dot: bool) -> HICON {
    gfx::make_icon(gfx, size, theme, |ui| {
        let s = size as f32;
        ui.mark(Rect::new(0.0, 0.0, s, s), bg);
        if dot {
            ui.circle(s * 0.76, s * 0.24, s * 0.24, rgb(0xFFFFFF));
            ui.circle(s * 0.76, s * 0.24, s * 0.18, rgb(0xE5362D));
        }
    })
    .unwrap_or_default()
}

impl Tray {
    pub fn new(hwnd: HWND, gfx: &mut Gfx, theme: Theme) -> Tray {
        let small = unsafe { GetSystemMetrics(SM_CXSMICON) }.max(16);
        let big = unsafe { GetSystemMetrics(SM_CXICON) }.max(32);
        let blue = [rgb(BRAND), rgb(BRAND_DARK)];
        let gray = rgb(0x6B7482);
        let tray = Tray {
            hwnd,
            locked: draw(gfx, small, theme, gray, false),
            unlocked: blue.map(|c| draw(gfx, small, theme, c, false)),
            alert: blue.map(|c| draw(gfx, small, theme, c, true)),
            big: blue.map(|c| draw(gfx, big, theme, c, false)),
            dark: theme.dark,
            state: TrayState::Locked,
            tip: "Signet".into(),
        };
        tray.send(NIM_ADD, None);
        tray
    }

    /// 창과 작업 표시줄의 아이콘을 단다. 항상 파란색이고, 어두운 테마에서는 조금 어둡다.
    /// 트레이 아이콘은 색으로 잠금 상태를 알리므로 따로 다룬다.
    pub fn dress(&self, h: HWND) {
        let i = self.dark as usize;
        win::set_window_icons(h, self.unlocked[i], self.big[i]);
    }

    /// 테마가 바뀌었다. 트레이의 파란 아이콘도 그 테마의 것으로 바꾼다.
    pub fn set_dark(&mut self, dark: bool) {
        if dark != self.dark {
            self.dark = dark;
            self.send(NIM_MODIFY, None);
        }
    }

    fn icon(&self) -> HICON {
        let i = self.dark as usize;
        match self.state {
            TrayState::Locked => self.locked,
            TrayState::Unlocked => self.unlocked[i],
            TrayState::Alert => self.alert[i],
        }
    }

    fn send(&self, what: windows::Win32::UI::Shell::NOTIFY_ICON_MESSAGE, balloon: Option<(&str, &str, Level)>) {
        let mut d = NOTIFYICONDATAW {
            cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: self.hwnd,
            uID: 1,
            uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP,
            uCallbackMessage: WM_APP_TRAY,
            hIcon: self.icon(),
            ..Default::default()
        };
        put(&mut d.szTip, &self.tip);
        if let Some((title, text, level)) = balloon {
            d.uFlags |= NIF_INFO;
            put(&mut d.szInfoTitle, title);
            put(&mut d.szInfo, if text.is_empty() { " " } else { text });
            d.dwInfoFlags = match level {
                Level::Info => NIIF_INFO,
                Level::Warning => NIIF_WARNING,
                Level::Critical => NIIF_ERROR,
            };
        }
        unsafe {
            let _ = Shell_NotifyIconW(what, &d);
        }
    }

    pub fn update(&mut self, state: TrayState, tip: &str) {
        if state == self.state && tip == self.tip {
            return;
        }
        self.state = state;
        self.tip = tip.to_string();
        self.send(NIM_MODIFY, None);
    }

    /// Windows 알림을 띄운다.
    pub fn notify(&self, title: &str, text: &str, level: Level) {
        self.send(NIM_MODIFY, Some((title, text, level)));
    }

    pub fn readd(&self) {
        self.send(NIM_ADD, None);
    }

    pub fn remove(&self) {
        self.send(NIM_DELETE, None);
    }
}
