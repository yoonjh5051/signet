//! 트레이 아이콘과 Windows 알림.

use windows::Win32::Foundation::HWND;
use windows::Win32::UI::Shell::{
    Shell_NotifyIconW, NIF_ICON, NIF_INFO, NIF_MESSAGE, NIF_TIP, NIIF_ERROR, NIIF_INFO, NIIF_WARNING, NIM_ADD, NIM_DELETE, NIM_MODIFY, NOTIFYICONDATAW,
};
use windows::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, HICON, SM_CXICON, SM_CXSMICON};

use crate::app::WM_APP_TRAY;
use crate::gfx::{self, rgb, Color, Gfx, Rect, Theme};

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum TrayState {
    Locked,
    Unlocked,
    /// 확인하지 않은 경보가 있다.
    Alert,
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Level {
    Info,
    Warning,
    Critical,
}

pub struct Tray {
    hwnd: HWND,
    locked: HICON,
    unlocked: HICON,
    alert: HICON,
    big: HICON,
    /// 어두운 테마에서 창·작업 표시줄에 쓰는 회색 아이콘.
    small_gray: HICON,
    big_gray: HICON,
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
        let accent = rgb(0x1668E3);
        let gray = rgb(0x6B7482);
        let tray = Tray {
            hwnd,
            locked: draw(gfx, small, theme, gray, false),
            unlocked: draw(gfx, small, theme, accent, false),
            alert: draw(gfx, small, theme, accent, true),
            big: draw(gfx, big, theme, accent, false),
            small_gray: draw(gfx, small, theme, gray, false),
            big_gray: draw(gfx, big, theme, gray, false),
            state: TrayState::Locked,
            tip: "Signet".into(),
        };
        tray.send(NIM_ADD, None);
        tray
    }

    /// 창과 작업 표시줄에 쓸 아이콘 (작은 것, 큰 것). 어두운 테마에서는 파란색 대신 회색이다.
    /// 트레이 아이콘은 색으로 잠금 상태를 알리므로 테마와 상관없이 그대로 둔다.
    pub fn window_icons(&self, dark: bool) -> (HICON, HICON) {
        if dark {
            (self.small_gray, self.big_gray)
        } else {
            (self.unlocked, self.big)
        }
    }

    fn icon(&self) -> HICON {
        match self.state {
            TrayState::Locked => self.locked,
            TrayState::Unlocked => self.unlocked,
            TrayState::Alert => self.alert,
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
