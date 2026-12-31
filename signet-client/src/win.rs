//! 창 만들기와 메시지 처리. 화면 내용은 `views`·`dialogs` 가 그리고, 여기서는 Win32 와의 연결만 맡는다.

use std::cell::{Cell, RefCell};
use std::path::Path;
use std::sync::atomic::{AtomicIsize, Ordering};

use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::*;
use windows::Win32::Graphics::Dwm::DwmSetWindowAttribute;
use windows::Win32::Graphics::Gdi::*;
use windows::Win32::System::Com::{CoCreateInstance, CoInitializeEx, CoTaskMemFree, CLSCTX_INPROC_SERVER, COINIT_APARTMENTTHREADED};
use windows::Win32::System::DataExchange::{CloseClipboard, EmptyClipboard, OpenClipboard, SetClipboardData};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::System::Memory::{GlobalAlloc, GlobalLock, GlobalUnlock, GMEM_MOVEABLE};
use windows::Win32::System::Power::{GetPwrCapabilities, RegisterPowerSettingNotification, POWERBROADCAST_SETTING, SYSTEM_POWER_CAPABILITIES};
use windows::Win32::System::Registry::*;
use windows::Win32::System::RemoteDesktop::WTSRegisterSessionNotification;
use windows::Win32::UI::Controls::{EM_SETLIMITTEXT, EM_SETPASSWORDCHAR, EM_SETSEL, WM_MOUSELEAVE};
use windows::Win32::UI::HiDpi::{GetDpiForSystem, GetDpiForWindow, GetSystemMetricsForDpi, SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2};
use windows::Win32::UI::Input::KeyboardAndMouse::*;
use windows::Win32::UI::Shell::Common::COMDLG_FILTERSPEC;
use windows::Win32::UI::Shell::{FileOpenDialog, FileSaveDialog, IFileOpenDialog, IFileSaveDialog, IShellItem, SHCreateItemFromParsingName, ShellExecuteW, FOS_FILEMUSTEXIST, FOS_FORCEFILESYSTEM, FOS_OVERWRITEPROMPT, SIGDN_FILESYSPATH};
use windows::Win32::UI::WindowsAndMessaging::*;

use signet::paths;
use signet::settings::ThemeMode;
use signet::util::{from_wide, wide, wipe_wide};

use crate::app::{take_msg, Action, App, Deferred, EditId, WinKind};
use crate::gfx::{Gfx, Hit, Rect, ScrollArea, Surface, Theme};

/// 창의 식별자. 화면과 앱의 코드는 이 이름으로만 쓴다.
pub type Handle = HWND;

const WM_APP_MSG: u32 = WM_APP + 1;
pub const WM_APP_TRAY: u32 = WM_APP + 2;

static MAIN_HWND: AtomicIsize = AtomicIsize::new(0);

const CLASS: PCWSTR = w!("SignetWindow");
const TIMER_TICK: usize = 1;
const TIMER_TOAST: usize = 2;
const RUN_KEY: PCWSTR = w!(r"Software\Microsoft\Windows\CurrentVersion\Run");
const RUN_VALUE: PCWSTR = w!("signet");

thread_local! {
    pub static APP: RefCell<Option<App>> = const { RefCell::new(None) };
    pub static GFX: RefCell<Option<Gfx>> = const { RefCell::new(None) };
    /// 입력 칸의 글자색, 바탕색, 바탕 붓.
    static EDIT_THEME: Cell<(u32, u32, isize)> = const { Cell::new((0, 0xFFFFFF, 0)) };
    static TASKBAR_CREATED: Cell<u32> = const { Cell::new(0) };
}

/// 앱 상태를 빌려 쓴다. 이미 쓰는 중이면(메시지가 겹쳐 들어온 경우) 아무것도 하지 않는다.
pub fn with_app<R>(f: impl FnOnce(&mut App) -> R) -> Option<R> {
    APP.with(|c| c.try_borrow_mut().ok().and_then(|mut g| g.as_mut().map(f)))
}

// ───────────────────────── 창 하나 ─────────────────────────

struct EditCtl {
    id: EditId,
    hwnd: HWND,
    placed: Option<(i32, i32, i32, i32)>,
}

pub struct Win {
    pub hwnd: HWND,
    pub surface: Surface,
    pub hits: Vec<Hit>,
    pub scrolls: Vec<ScrollArea>,
    pub mouse: Option<(f32, f32)>,
    pub down: bool,
    pressed: Option<Action>,
    hover: Option<Rect>,
    tracking: bool,
    edits: Vec<EditCtl>,
    font: HFONT,
    font_scale: f32,
}

fn kind_of(hwnd: HWND) -> Option<WinKind> {
    match unsafe { GetWindowLongPtrW(hwnd, GWLP_USERDATA) } {
        1 => Some(WinKind::Main),
        2 => Some(WinKind::Prompt),
        3 => Some(WinKind::Alert),
        _ => None,
    }
}

/// 다른 스레드가 보낸 소식(`post`)이 있음을 화면 스레드에 알린다.
pub fn wake() {
    let h = MAIN_HWND.load(Ordering::SeqCst);
    if h != 0 {
        unsafe {
            let _ = PostMessageW(Some(HWND(h as *mut _)), WM_APP_MSG, WPARAM(0), LPARAM(0));
        }
    }
}

/// 창을 만들기 전에 한 번 부른다.
pub fn init() {
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
    }
    register_class();
}

fn register_class() {
    unsafe {
        let hinst = GetModuleHandleW(None).map(|h| HINSTANCE(h.0)).unwrap_or_default();
        let wc = WNDCLASSEXW {
            cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
            style: CS_HREDRAW | CS_VREDRAW,
            lpfnWndProc: Some(wndproc),
            hInstance: hinst,
            hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
            lpszClassName: CLASS,
            ..Default::default()
        };
        RegisterClassExW(&wc);
        TASKBAR_CREATED.set(RegisterWindowMessageW(w!("TaskbarCreated")));
    }
}

impl Win {
    pub fn create(kind: WinKind) -> Option<Win> {
        unsafe {
            let hinst = GetModuleHandleW(None).map(|h| HINSTANCE(h.0)).unwrap_or_default();
            let s = GetDpiForSystem() as f32 / 96.0;
            let px = |v: f32| (v * s).round() as i32;
            let (ex, style, title, x, y, cw, ch) = match kind {
                WinKind::Main => (WINDOW_EX_STYLE(0), WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN, w!("Signet"), CW_USEDEFAULT, CW_USEDEFAULT, px(1060.0), px(700.0)),
                WinKind::Prompt => (WS_EX_TOPMOST | WS_EX_DLGMODALFRAME, WS_POPUP | WS_CAPTION | WS_SYSMENU | WS_CLIPCHILDREN, w!("Signet 키 잠금"), 0, 0, px(440.0), px(480.0)),
                WinKind::Alert => (WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, WS_POPUP | WS_CLIPCHILDREN, w!("Signet 긴급 알림"), 0, 0, px(392.0), px(176.0)),
            };
            let hwnd = CreateWindowExW(ex, CLASS, title, style, x, y, cw, ch, None, None, Some(hinst), None).ok()?;
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, kind as isize + 1);
            if kind == WinKind::Main {
                MAIN_HWND.store(hwnd.0 as isize, Ordering::SeqCst);
            }
            // 창을 만드는 동안에는 아직 어떤 창인지 몰라 Windows 의 테두리로 계산됐다. 다시 계산하게 한다 (WM_NCCALCSIZE).
            let _ = SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE);
            if kind == WinKind::Alert {
                // 테두리 없는 창에 둥근 모서리와 그림자를 준다 (Windows 11).
                let round: u32 = 2;
                let _ = DwmSetWindowAttribute(hwnd, windows::Win32::Graphics::Dwm::DWMWA_WINDOW_CORNER_PREFERENCE, &round as *const u32 as *const _, 4);
            }
            let mut win = Win {
                hwnd,
                surface: Surface::new(hwnd),
                hits: Vec::new(),
                scrolls: Vec::new(),
                mouse: None,
                down: false,
                pressed: None,
                hover: None,
                tracking: false,
                edits: Vec::new(),
                font: HFONT::default(),
                font_scale: 0.0,
            };
            let ids: &[(EditId, bool)] = match kind {
                WinKind::Main => &[
                    (EditId::NewPass, true),
                    (EditId::NewPass2, true),
                    (EditId::Device, false),
                    (EditId::User, false),
                    (EditId::Password, true),
                    (EditId::Otp, false),
                    (EditId::StackName, false),
                    (EditId::StackBranch, false),
                    (EditId::StackReason, false),
                    (EditId::ServerUrl, false),
                    (EditId::MCurPass, true),
                    (EditId::MNewPass, true),
                    (EditId::MNewPass2, true),
                    (EditId::MOtpPass, true),
                    (EditId::MOtpCode, false),
                    (EditId::MAcctPass, true),
                    (EditId::MAddName, false),
                    (EditId::MAddPass, true),
                    (EditId::MGhToken, true),
                    (EditId::MOwner, false),
                ],
                WinKind::Prompt => &[(EditId::PromptPass, true)],
                WinKind::Alert => &[],
            };
            for (i, &(id, password)) in ids.iter().enumerate() {
                let mut st = WS_CHILD.0 | ES_AUTOHSCROLL as u32;
                if password {
                    st |= ES_PASSWORD as u32;
                }
                if let Ok(h) = CreateWindowExW(WINDOW_EX_STYLE(0), w!("EDIT"), PCWSTR::null(), WINDOW_STYLE(st), 0, 0, 10, 10, Some(hwnd), Some(HMENU((100 + i) as *mut _)), Some(hinst), None) {
                    if password {
                        SendMessageW(h, EM_SETPASSWORDCHAR, Some(WPARAM(0x25CF)), None);
                    }
                    SendMessageW(h, EM_SETLIMITTEXT, Some(WPARAM(if matches!(id, EditId::Otp | EditId::MOtpCode) { 8 } else { 256 })), None);
                    win.edits.push(EditCtl { id, hwnd: h, placed: None });
                }
            }
            win.apply_font();
            Some(win)
        }
    }

    fn apply_font(&mut self) {
        let s = self.surface.scale();
        if s == self.font_scale {
            return;
        }
        unsafe {
            let font = CreateFontW(-(14.0 * s).round() as i32, 0, 0, 0, 400, 0, 0, 0, DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY, 0, w!("Segoe UI"));
            for e in &self.edits {
                SendMessageW(e.hwnd, WM_SETFONT, Some(WPARAM(font.0 as usize)), Some(LPARAM(1)));
            }
            if !self.font.is_invalid() {
                let _ = DeleteObject(HGDIOBJ(self.font.0));
            }
            self.font = font;
            self.font_scale = s;
            for e in &mut self.edits {
                e.placed = None;
            }
        }
    }

    /// 이번 프레임에 그려진 자리로 입력 칸을 옮긴다. 그려지지 않은 칸은 숨긴다.
    pub fn place_edits(&mut self, placed: &[(EditId, Rect)]) {
        self.apply_font();
        let s = self.surface.scale();
        for e in &mut self.edits {
            let want = placed.iter().find(|(id, _)| *id == e.id).map(|(_, r)| ((r.x * s).round() as i32, (r.y * s).round() as i32, (r.w * s).round() as i32, (r.h * s).round() as i32));
            if want == e.placed {
                continue;
            }
            unsafe {
                match want {
                    Some((x, y, w, h)) => {
                        let _ = SetWindowPos(e.hwnd, None, x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW);
                    }
                    None => {
                        if GetFocus() == e.hwnd {
                            let _ = SetFocus(Some(self.hwnd));
                        }
                        let _ = ShowWindow(e.hwnd, SW_HIDE);
                    }
                }
            }
            e.placed = want;
        }
    }

    fn edit(&self, id: EditId) -> Option<HWND> {
        self.edits.iter().find(|e| e.id == id).map(|e| e.hwnd)
    }

    pub fn edit_text(&self, id: EditId) -> String {
        let Some(h) = self.edit(id) else { return String::new() };
        unsafe {
            let n = GetWindowTextLengthW(h).max(0) as usize;
            let mut buf = vec![0u16; n + 1];
            GetWindowTextW(h, &mut buf);
            let s = from_wide(&buf);
            wipe_wide(&mut buf);
            s
        }
    }

    pub fn set_edit_text(&self, id: EditId, s: &str) {
        if let Some(h) = self.edit(id) {
            let t = wide(s);
            unsafe {
                let _ = SetWindowTextW(h, PCWSTR(t.as_ptr()));
            }
        }
    }

    pub fn focus_edit(&self, id: EditId) {
        if let Some(h) = self.edit(id) {
            unsafe {
                let _ = SetFocus(Some(h));
                SendMessageW(h, EM_SETSEL, Some(WPARAM(0)), Some(LPARAM(-1)));
            }
        }
    }

    /// 지금 입력을 받고 있는 칸.
    pub fn focused_edit(&self) -> Option<EditId> {
        let cur = unsafe { GetFocus() };
        self.edits.iter().find(|e| e.hwnd == cur && e.placed.is_some()).map(|e| e.id)
    }

    /// Tab: 보이는 입력 칸 사이를 돈다.
    pub fn focus_next(&self, back: bool) {
        // 화면에 놓인 순서대로 (위에서 아래, 왼쪽에서 오른쪽).
        let mut placed: Vec<(i32, i32, HWND)> = self.edits.iter().filter_map(|e| e.placed.map(|(x, y, _, _)| (y, x, e.hwnd))).collect();
        placed.sort_by_key(|(y, x, _)| (*y, *x));
        let visible: Vec<HWND> = placed.into_iter().map(|(_, _, h)| h).collect();
        if visible.is_empty() {
            return;
        }
        let cur = unsafe { GetFocus() };
        let n = visible.len();
        let next = match visible.iter().position(|h| *h == cur) {
            Some(i) if back => (i + n - 1) % n,
            Some(i) => (i + 1) % n,
            None => 0,
        };
        unsafe {
            let _ = SetFocus(Some(visible[next]));
            SendMessageW(visible[next], EM_SETSEL, Some(WPARAM(0)), Some(LPARAM(-1)));
        }
    }

    fn hit_at(&self, p: (f32, f32)) -> Option<&Hit> {
        // 나중에 그린 것이 위에 있다.
        self.hits.iter().rev().find(|h| h.rect.contains(p))
    }
}

// ───────────────────────── 메시지 ─────────────────────────

fn point(lp: LPARAM, scale: f32) -> (f32, f32) {
    let x = (lp.0 & 0xFFFF) as i16 as f32;
    let y = ((lp.0 >> 16) & 0xFFFF) as i16 as f32;
    (x / scale, y / scale)
}

fn win_mut(app: &mut App, k: WinKind) -> Option<&mut Win> {
    app.wins[k as usize].as_mut()
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    let Some(kind) = kind_of(hwnd) else {
        return unsafe { DefWindowProcW(hwnd, msg, wp, lp) };
    };
    let result = unsafe { handle(hwnd, kind, msg, wp, lp) };
    if matches!(msg, WM_LBUTTONUP | WM_APP_MSG | WM_APP_TRAY | WM_KEYDOWN) {
        run_deferred();
    }
    result
}

unsafe fn handle(hwnd: HWND, kind: WinKind, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    unsafe {
        match msg {
            WM_PAINT => {
                // 먼저 유효화한다: 그리는 도중에 생긴 무효화(입력 칸을 숨길 때 등)가 지워지지 않게.
                let _ = ValidateRect(Some(hwnd), None);
                with_app(|app| {
                    GFX.with(|g| {
                        if let Some(g) = g.borrow_mut().as_mut() {
                            app.paint(kind, g);
                        }
                    })
                });
                LRESULT(0)
            }
            WM_ERASEBKGND => LRESULT(1),
            // 제목 표시줄을 앱이 직접 그린다. 창의 종류(크기 조절·맞춤·그림자)는 그대로 두고 안쪽 영역만 넓힌다.
            WM_NCCALCSIZE if wp.0 != 0 && kind == WinKind::Main => {
                // 좌우와 아래의 (보이지 않는) 크기 조절 테두리는 Windows 것을 쓰고, 위쪽만 창 끝까지 쓴다.
                let p = &mut *(lp.0 as *mut NCCALCSIZE_PARAMS);
                let top = p.rgrc[0].top;
                DefWindowProcW(hwnd, msg, wp, lp);
                p.rgrc[0].top = top;
                if IsZoomed(hwnd).as_bool() {
                    // 최대화한 창은 테두리 두께만큼 화면 밖으로 나가 있다. 그만큼 내려서 내용이 잘리지 않게 한다.
                    let dpi = GetDpiForWindow(hwnd);
                    p.rgrc[0].top += GetSystemMetricsForDpi(SM_CYSIZEFRAME, dpi) + GetSystemMetricsForDpi(SM_CXPADDEDBORDER, dpi);
                }
                LRESULT(0)
            }
            // 암호 창: 크기를 바꾸지 않으니 창 전체를 안쪽 영역으로 쓴다.
            WM_NCCALCSIZE if wp.0 != 0 && kind == WinKind::Prompt => LRESULT(0),
            WM_NCHITTEST if kind != WinKind::Alert => {
                let r = DefWindowProcW(hwnd, msg, wp, lp);
                if r.0 != HTCLIENT as isize {
                    return r;
                }
                let mut pt = POINT { x: (lp.0 & 0xFFFF) as i16 as i32, y: ((lp.0 >> 16) & 0xFFFF) as i16 as i32 };
                let _ = ScreenToClient(hwnd, &mut pt);
                let s = GetDpiForWindow(hwnd) as f32 / 96.0;
                if kind == WinKind::Main && !IsZoomed(hwnd).as_bool() {
                    // 위쪽 가장자리: 잡고 끌면 세로 크기가 바뀐다.
                    let edge = (5.0 * s).round() as i32;
                    if pt.y < edge {
                        let mut rc = RECT::default();
                        let _ = GetClientRect(hwnd, &mut rc);
                        let corner = edge * 3;
                        let code = if pt.x < corner {
                            HTTOPLEFT
                        } else if pt.x >= rc.right - corner {
                            HTTOPRIGHT
                        } else {
                            HTTOP
                        };
                        return LRESULT(code as isize);
                    }
                }
                let p = (pt.x as f32 / s, pt.y as f32 / s);
                // 버튼 같은 것이 없는 제목 자리면 잡고 끌 수 있다 (두 번 누르면 최대화, 오른쪽 버튼은 창 메뉴).
                let caption = with_app(|app| {
                    let over_control = win_mut(app, kind).is_some_and(|w| w.hit_at(p).is_some());
                    !over_control && app.is_caption(kind, p)
                })
                .unwrap_or(false);
                LRESULT(if caption { HTCAPTION } else { HTCLIENT } as isize)
            }
            WM_SIZE => {
                let _ = InvalidateRect(Some(hwnd), None, false);
                LRESULT(0)
            }
            WM_MOUSEMOVE => {
                with_app(|app| {
                    let Some(w) = win_mut(app, kind) else { return };
                    let p = point(lp, w.surface.scale());
                    w.mouse = Some(p);
                    if !w.tracking {
                        let mut t = TRACKMOUSEEVENT { cbSize: std::mem::size_of::<TRACKMOUSEEVENT>() as u32, dwFlags: TME_LEAVE, hwndTrack: hwnd, dwHoverTime: 0 };
                        let _ = TrackMouseEvent(&mut t);
                        w.tracking = true;
                    }
                    let hover = w.hit_at(p).map(|h| h.rect);
                    if hover != w.hover {
                        w.hover = hover;
                        let _ = InvalidateRect(Some(hwnd), None, false);
                    }
                    // 왼쪽 메뉴의 경계를 잡고 끄는 중이면 너비를 따라 바꾼다.
                    // 놓는 것을 놓쳤으면(다른 창이 마우스를 가져감) 끌던 스크롤 막대를 놓는다.
                    let held = wp.0 & 0x0001 != 0; // MK_LBUTTON
                    match w.pressed {
                        Some(Action::SidebarDrag) if w.down => app.drag_sidebar(p.0),
                        Some(Action::ScrollBar(_)) if w.down && held => app.drag_scroll(p.1),
                        Some(Action::ScrollBar(_)) => app.drag_scroll_end(),
                        _ => {}
                    }
                });
                LRESULT(0)
            }
            // 왼쪽 메뉴의 경계 위에서는 좌우 크기 조절 커서를 보인다.
            WM_SETCURSOR if kind == WinKind::Main && wp.0 == hwnd.0 as usize && (lp.0 & 0xFFFF) == HTCLIENT as isize => {
                let mut pt = POINT::default();
                let _ = GetCursorPos(&mut pt);
                let _ = ScreenToClient(hwnd, &mut pt);
                let resize = with_app(|app| {
                    let Some(w) = win_mut(app, kind) else { return false };
                    let s = w.surface.scale();
                    let p = (pt.x as f32 / s, pt.y as f32 / s);
                    w.pressed == Some(Action::SidebarDrag) || (!w.down && w.hit_at(p).is_some_and(|h| h.action == Action::SidebarDrag))
                })
                .unwrap_or(false);
                if resize {
                    SetCursor(LoadCursorW(None, IDC_SIZEWE).ok());
                    LRESULT(1)
                } else {
                    DefWindowProcW(hwnd, msg, wp, lp)
                }
            }
            WM_MOUSELEAVE => {
                with_app(|app| {
                    if let Some(w) = win_mut(app, kind) {
                        w.mouse = None;
                        w.tracking = false;
                        w.hover = None;
                        if !w.down {
                            w.pressed = None;
                        }
                        let _ = InvalidateRect(Some(hwnd), None, false);
                    }
                });
                LRESULT(0)
            }
            WM_LBUTTONDOWN => {
                with_app(|app| {
                    if let Some(w) = win_mut(app, kind) {
                        let p = point(lp, w.surface.scale());
                        w.mouse = Some(p);
                        w.down = true;
                        w.pressed = w.hit_at(p).map(|h| h.action.clone());
                        let bar = match w.pressed {
                            Some(Action::ScrollBar(id)) => Some(id),
                            _ => None,
                        };
                        SetCapture(hwnd);
                        let _ = InvalidateRect(Some(hwnd), None, false);
                        if let Some(id) = bar {
                            app.scroll_press(id, p.1);
                        }
                    }
                });
                LRESULT(0)
            }
            WM_LBUTTONUP => {
                let _ = ReleaseCapture();
                with_app(|app| {
                    let Some(w) = win_mut(app, kind) else { return };
                    let p = point(lp, w.surface.scale());
                    w.down = false;
                    let pressed = w.pressed.take();
                    let under = w.hit_at(p).map(|h| h.action.clone());
                    let _ = InvalidateRect(Some(hwnd), None, false);
                    if pressed == Some(Action::SidebarDrag) {
                        // 끌기가 끝났다: 어디에서 놓았든 너비를 저장한다.
                        app.drag_sidebar_end();
                        return;
                    }
                    if matches!(pressed, Some(Action::ScrollBar(_))) {
                        app.drag_scroll_end();
                        return;
                    }
                    if let (Some(a), Some(b)) = (pressed, under) {
                        if a == b {
                            app.action(kind, a);
                        }
                    }
                });
                LRESULT(0)
            }
            WM_MOUSEWHEEL => {
                let delta = ((wp.0 >> 16) & 0xFFFF) as i16 as f32 / 120.0;
                with_app(|app| {
                    let Some(w) = win_mut(app, kind) else { return };
                    let Some(m) = w.mouse else { return };
                    let Some((id, max)) = w.scrolls.iter().rev().find(|s| s.rect.contains(m)).map(|s| (s.id, s.max())) else { return };
                    let cur = app.scroll.get(&id).copied().unwrap_or(0.0);
                    app.scroll.insert(id, (cur - delta * 56.0).clamp(0.0, max));
                    let _ = InvalidateRect(Some(hwnd), None, false);
                });
                LRESULT(0)
            }
            WM_CTLCOLOREDIT => {
                let (text, bg, brush) = EDIT_THEME.get();
                let hdc = HDC(wp.0 as *mut _);
                SetTextColor(hdc, COLORREF(text));
                SetBkColor(hdc, COLORREF(bg));
                LRESULT(brush)
            }
            WM_SETFOCUS if kind == WinKind::Prompt => {
                with_app(|app| {
                    if let Some(w) = win_mut(app, kind) {
                        if w.edits.iter().any(|e| e.placed.is_some()) {
                            w.focus_next(false);
                        }
                    }
                });
                LRESULT(0)
            }
            WM_CLOSE => {
                with_app(|app| app.close_requested(kind));
                LRESULT(0)
            }
            WM_DESTROY => {
                if kind == WinKind::Main {
                    PostQuitMessage(0);
                }
                LRESULT(0)
            }
            WM_TIMER => {
                match wp.0 {
                    TIMER_TICK => {
                        with_app(|app| app.tick());
                    }
                    TIMER_TOAST => {
                        let _ = KillTimer(Some(hwnd), TIMER_TOAST);
                        with_app(|app| app.clear_toast());
                    }
                    _ => {}
                }
                LRESULT(0)
            }
            WM_APP_MSG => {
                while let Some(m) = take_msg() {
                    if with_app(|app| app.handle(m)).is_none() {
                        break;
                    }
                }
                LRESULT(0)
            }
            WM_APP_TRAY => {
                match (lp.0 as u32) & 0xFFFF {
                    WM_LBUTTONUP | WM_LBUTTONDBLCLK => {
                        with_app(|app| app.show_main());
                    }
                    WM_RBUTTONUP | WM_CONTEXTMENU => tray_menu(hwnd),
                    // 알림 풍선을 눌렀을 때.
                    0x0405 => {
                        with_app(|app| app.action(WinKind::Main, Action::AlertOpen));
                    }
                    _ => {}
                }
                LRESULT(0)
            }
            WM_GETMINMAXINFO if kind == WinKind::Main => {
                let s = GetDpiForWindow(hwnd) as f32 / 96.0;
                let info = &mut *(lp.0 as *mut MINMAXINFO);
                info.ptMinTrackSize = POINT { x: (880.0 * s) as i32, y: (580.0 * s) as i32 };
                LRESULT(0)
            }
            WM_DPICHANGED => {
                let rc = &*(lp.0 as *const RECT);
                let _ = SetWindowPos(hwnd, None, rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top, SWP_NOZORDER | SWP_NOACTIVATE);
                let _ = InvalidateRect(Some(hwnd), None, false);
                LRESULT(0)
            }
            WM_SETTINGCHANGE if kind == WinKind::Main => {
                with_app(|app| {
                    let theme = theme_for(app.settings.theme);
                    if app.theme.dark != theme.dark {
                        app.set_theme(theme);
                    }
                });
                LRESULT(0)
            }
            // 화면이 잠길 때 (WTS_SESSION_LOCK = 7)
            WM_WTSSESSION_CHANGE if wp.0 == 7 => {
                with_app(|app| app.session_locked());
                LRESULT(0)
            }
            // 절전에 들어갈 때 (PBT_APMSUSPEND = 4)
            WM_POWERBROADCAST if wp.0 == 4 => {
                with_app(|app| app.suspending());
                LRESULT(1)
            }
            // 화면 상태가 바뀔 때 (PBT_POWERSETTINGCHANGE = 0x8013). Modern Standby 기기에서만 받는다(start_timers).
            WM_POWERBROADCAST if wp.0 == 0x8013 && lp.0 != 0 => {
                let s = &*(lp.0 as *const POWERBROADCAST_SETTING);
                if s.PowerSetting == CONSOLE_DISPLAY_STATE && s.DataLength >= 4 && display_off(std::ptr::read_unaligned(s.Data.as_ptr() as *const u32)) {
                    with_app(|app| app.suspending());
                }
                LRESULT(1)
            }
            m if m != 0 && m == TASKBAR_CREATED.get() => {
                // 탐색기가 다시 시작됐다. 트레이 아이콘을 다시 넣는다.
                with_app(|app| app.tray.readd());
                LRESULT(0)
            }
            _ => DefWindowProcW(hwnd, msg, wp, lp),
        }
    }
}

fn tray_menu(hwnd: HWND) {
    let Some((unlocked, has_key)) = with_app(|app| (app.unlocked(), !app.settings.key_path.is_empty())) else { return };
    unsafe {
        let Ok(menu) = CreatePopupMenu() else { return };
        let _ = AppendMenuW(menu, MF_STRING, 1, w!("Signet 열기"));
        let _ = AppendMenuW(menu, MF_SEPARATOR, 0, PCWSTR::null());
        let lock_flags = if has_key { MF_STRING } else { MF_STRING | MF_GRAYED };
        let _ = AppendMenuW(menu, lock_flags, 2, if unlocked { w!("지금 잠그기") } else { w!("잠금 해제…") });
        let _ = AppendMenuW(menu, MF_SEPARATOR, 0, PCWSTR::null());
        let _ = AppendMenuW(menu, MF_STRING, 3, w!("끝내기"));
        let mut pt = POINT::default();
        let _ = GetCursorPos(&mut pt);
        let _ = SetForegroundWindow(hwnd);
        let cmd = TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_NONOTIFY, pt.x, pt.y, None, hwnd, None).0;
        let _ = DestroyMenu(menu);
        match cmd {
            1 => {
                with_app(|app| app.show_main());
            }
            2 => {
                with_app(|app| app.action(WinKind::Main, Action::ToggleLock));
            }
            3 => {
                with_app(|app| app.tray.remove());
                PostQuitMessage(0);
            }
            _ => {}
        }
    }
}

/// 미뤄 둔 일을 한다. 대화 상자는 자기 메시지 고리를 돌리므로 앱 상태를 빌린 채로 열면 안 된다.
fn run_deferred() {
    thread_local!(static BUSY: Cell<bool> = const { Cell::new(false) });
    if BUSY.replace(true) {
        return;
    }
    while let Some(Some((d, owner))) = with_app(|app| app.deferred.pop().map(|d| (d, app.hwnd(WinKind::Main).unwrap_or_default()))) {
        match d {
            Deferred::PickKey => {
                let r = pick(owner, Some(&paths::ssh_dir()));
                with_app(|app| app.picked_key(r));
            }
            Deferred::SaveText(name, text) => {
                let r = match pick_save(owner, &name) {
                    Some(p) => std::fs::write(&p, text).map(|_| Some(p)).map_err(|e| e.to_string()),
                    None => Ok(None),
                };
                with_app(|app| app.saved_text(r));
            }
            Deferred::Open(target) => {
                let t = wide(&target);
                unsafe {
                    ShellExecuteW(Some(owner), w!("open"), PCWSTR(t.as_ptr()), PCWSTR::null(), PCWSTR::null(), SW_SHOWNORMAL);
                }
            }
            Deferred::RunAs(exe, params) => {
                let (e, p, d) = (wide(&exe), wide(&params), wide(&paths::system_dir().to_string_lossy()));
                unsafe {
                    ShellExecuteW(Some(owner), w!("runas"), PCWSTR(e.as_ptr()), PCWSTR(p.as_ptr()), PCWSTR(d.as_ptr()), SW_SHOWNORMAL);
                }
            }
        }
    }
    BUSY.set(false);
}

/// 메시지 고리. 입력 칸에서 누른 Enter·Esc·Tab 과 스크롤 키는 앱이 먼저 본다.
pub fn run_loop() {
    unsafe {
        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).as_bool() {
            if msg.message == WM_KEYDOWN {
                let vk = msg.wParam.0 as u16;
                if [VK_RETURN, VK_ESCAPE, VK_TAB, VK_PRIOR, VK_NEXT, VK_HOME, VK_END, VK_UP, VK_DOWN].iter().any(|k| k.0 == vk) {
                    let root = GetAncestor(msg.hwnd, GA_ROOT);
                    if let Some(kind) = kind_of(root) {
                        let shift = GetKeyState(VK_SHIFT.0 as i32) < 0;
                        let handled = with_app(|app| app.key(kind, vk, shift)).unwrap_or(false);
                        run_deferred();
                        if handled {
                            continue;
                        }
                    }
                }
            }
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
}

// ───────────────────────── 창 다루기 ─────────────────────────

pub fn invalidate(h: HWND) {
    unsafe {
        let _ = InvalidateRect(Some(h), None, false);
    }
}

pub fn is_visible(h: HWND) -> bool {
    unsafe { IsWindowVisible(h).as_bool() }
}

pub fn show(h: HWND, activate: bool) {
    unsafe {
        if activate {
            let _ = ShowWindow(h, if IsIconic(h).as_bool() { SW_RESTORE } else { SW_SHOW });
            let _ = SetForegroundWindow(h);
        } else {
            let _ = ShowWindow(h, SW_SHOWNOACTIVATE);
        }
    }
}

pub fn hide(h: HWND) {
    unsafe {
        let _ = ShowWindow(h, SW_HIDE);
    }
}

pub fn is_zoomed(h: HWND) -> bool {
    unsafe { IsZoomed(h).as_bool() }
}

/// 창 버튼이 눌렸다. Windows 의 제목 표시줄 버튼과 같은 명령을 창에 보낸다 (지금 처리 중인 메시지가 끝난 뒤에 실행된다).
pub fn window_command(h: HWND, a: &Action) {
    let cmd = match a {
        Action::WinMinimize => SC_MINIMIZE,
        Action::WinMaximize if is_zoomed(h) => SC_RESTORE,
        Action::WinMaximize => SC_MAXIMIZE,
        Action::WinClose => SC_CLOSE,
        _ => return,
    };
    unsafe {
        let _ = PostMessageW(Some(h), WM_SYSCOMMAND, WPARAM(cmd as usize), LPARAM(0));
    }
}

/// 앱을 끝낸다 (메시지 루프가 멈춘다).
pub fn quit() {
    unsafe { PostQuitMessage(0) };
}

fn work_area() -> RECT {
    let mut rc = RECT { left: 0, top: 0, right: 1280, bottom: 720 };
    unsafe {
        let _ = SystemParametersInfoW(SPI_GETWORKAREA, 0, Some(&mut rc as *mut RECT as *mut _), SYSTEM_PARAMETERS_INFO_UPDATE_FLAGS(0));
    }
    rc
}

/// 창의 외부 크기를 구한다 (안쪽 크기 + 테두리).
fn outer_size(h: HWND, cw: f32, ch: f32) -> (i32, i32) {
    unsafe {
        let s = GetDpiForWindow(h) as f32 / 96.0;
        let (mut wr, mut cr) = (RECT::default(), RECT::default());
        let _ = GetWindowRect(h, &mut wr);
        let _ = GetClientRect(h, &mut cr);
        let dx = (wr.right - wr.left) - (cr.right - cr.left);
        let dy = (wr.bottom - wr.top) - (cr.bottom - cr.top);
        ((cw * s).round() as i32 + dx, (ch * s).round() as i32 + dy)
    }
}

/// 암호·확인 창: 화면 가운데 조금 위. 화면이 낮으면 작업 영역에 맞춰 줄인다(내용은 `dialogs::prompt` 가 좁혀 그린다).
pub fn place_prompt(h: HWND, cw: f32, ch: f32) {
    let (w, hh) = outer_size(h, cw, ch);
    let wa = work_area();
    let hh = hh.min(wa.bottom - wa.top);
    let x = wa.left + ((wa.right - wa.left) - w) / 2;
    let y = wa.top + (((wa.bottom - wa.top) - hh) as f32 * 0.4) as i32;
    unsafe {
        let _ = SetWindowPos(h, Some(HWND_TOPMOST), x, y, w, hh, SWP_NOACTIVATE);
    }
}

/// 경보 창: 화면 오른쪽 아래.
pub fn place_alert(h: HWND, cw: f32, ch: f32) {
    let (w, hh) = outer_size(h, cw, ch);
    let wa = work_area();
    let margin = unsafe { GetDpiForWindow(h) } as i32 * 16 / 96;
    unsafe {
        let _ = SetWindowPos(h, Some(HWND_TOPMOST), wa.right - w - margin, wa.bottom - hh - margin, w, hh, SWP_NOACTIVATE);
    }
}

/// 화면 상태 알림의 이름 (GUID_CONSOLE_DISPLAY_STATE). 값: 0 꺼짐, 1 켜짐, 2 어두워짐.
const CONSOLE_DISPLAY_STATE: windows::core::GUID = windows::core::GUID::from_u128(0x6fe69556_704a_47a0_8f24_c28d936fda47);

fn display_off(state: u32) -> bool {
    state == 0
}

pub fn start_timers(main: HWND) {
    unsafe {
        SetTimer(Some(main), TIMER_TICK, 15_000, None);
        // 화면 잠금 소식을 받는다 (NOTIFY_FOR_THIS_SESSION = 0).
        let _ = WTSRegisterSessionNotification(main, 0);
        // Modern Standby(S0 저전력 대기) 기기는 대기에 들어갈 때 PBT_APMSUSPEND 를 보내지 않는다. 화면이 꺼지는 것이
        // 대기의 시작이라 그 소식을 대신 받는다. 다른 기기에서는 화면만 꺼지는 것이 절전이 아니므로 받지 않는다.
        let mut caps = SYSTEM_POWER_CAPABILITIES::default();
        if GetPwrCapabilities(&mut caps) != 0 && caps.AoAc != 0 {
            let _ = RegisterPowerSettingNotification(HANDLE(main.0), &CONSOLE_DISPLAY_STATE, DEVICE_NOTIFY_WINDOW_HANDLE);
        }
    }
}

pub fn start_toast_timer(main: HWND) {
    unsafe {
        SetTimer(Some(main), TIMER_TOAST, 1800, None);
    }
}

pub fn set_window_icons(h: HWND, small: HICON, big: HICON) {
    unsafe {
        SendMessageW(h, WM_SETICON, Some(WPARAM(ICON_SMALL as usize)), Some(LPARAM(small.0 as isize)));
        SendMessageW(h, WM_SETICON, Some(WPARAM(ICON_BIG as usize)), Some(LPARAM(big.0 as isize)));
    }
}

// ───────────────────────── 색 ─────────────────────────

fn reg_dword(sub: PCWSTR, value: PCWSTR) -> Option<u32> {
    let mut data = 0u32;
    let mut size = 4u32;
    unsafe {
        RegGetValueW(HKEY_CURRENT_USER, sub, value, RRF_RT_REG_DWORD, None, Some(&mut data as *mut u32 as *mut _), Some(&mut size)).ok().ok()?;
    }
    Some(data)
}

/// 설정에서 고른 테마. "시스템" 이면 Windows 의 앱 모드를 따른다.
pub fn theme_for(mode: ThemeMode) -> Theme {
    match mode {
        ThemeMode::Light => Theme::light(),
        ThemeMode::Dark => Theme::dark(),
        ThemeMode::System => system_theme(),
    }
}

/// Windows 의 앱 색 설정(밝게/어둡게)을 따른다.
pub fn system_theme() -> Theme {
    let light = reg_dword(w!(r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"), w!("AppsUseLightTheme")).unwrap_or(1);
    if light == 0 {
        Theme::dark()
    } else {
        Theme::light()
    }
}

pub fn set_edit_theme(t: &Theme) {
    let (_, _, old) = EDIT_THEME.get();
    unsafe {
        if old != 0 {
            let _ = DeleteObject(HGDIOBJ(old as *mut _));
        }
        let brush = CreateSolidBrush(COLORREF(t.field.colorref()));
        EDIT_THEME.set((t.text.colorref(), t.field.colorref(), brush.0 as isize));
    }
}

pub fn apply_dark_title(h: HWND, dark: bool) {
    let v: i32 = dark as i32;
    unsafe {
        let _ = DwmSetWindowAttribute(h, windows::Win32::Graphics::Dwm::DWMWA_USE_IMMERSIVE_DARK_MODE, &v as *const i32 as *const _, 4);
    }
}

// ───────────────────────── 그 밖 ─────────────────────────

pub fn copy_to_clipboard(owner: HWND, s: &str) {
    let text = wide(s);
    unsafe {
        if OpenClipboard(Some(owner)).is_err() {
            return;
        }
        let _ = EmptyClipboard();
        if let Ok(mem) = GlobalAlloc(GMEM_MOVEABLE, text.len() * 2) {
            let p = GlobalLock(mem) as *mut u16;
            if !p.is_null() {
                std::ptr::copy_nonoverlapping(text.as_ptr(), p, text.len());
                let _ = GlobalUnlock(mem);
                // CF_UNICODETEXT = 13
                let _ = SetClipboardData(13, Some(HANDLE(mem.0)));
            }
        }
        let _ = CloseClipboard();
    }
}

/// 파일 또는 폴더를 고르는 대화 상자.
fn pick(owner: HWND, start: Option<&Path>) -> Option<String> {
    unsafe {
        let dlg: IFileOpenDialog = CoCreateInstance(&FileOpenDialog, None, CLSCTX_INPROC_SERVER).ok()?;
        let opts = dlg.GetOptions().ok()?;
        dlg.SetOptions(opts | FOS_FORCEFILESYSTEM | FOS_FILEMUSTEXIST).ok()?;
        if let Some(dir) = start {
            let d = wide(&dir.to_string_lossy());
            if let Ok(item) = SHCreateItemFromParsingName::<_, _, IShellItem>(PCWSTR(d.as_ptr()), None) {
                let _ = dlg.SetFolder(&item);
            }
        }
        dlg.Show(Some(owner)).ok()?;
        let item = dlg.GetResult().ok()?;
        let p = item.GetDisplayName(SIGDN_FILESYSPATH).ok()?;
        let s = p.to_string().ok();
        CoTaskMemFree(Some(p.0 as *const _));
        s
    }
}

/// 텍스트를 저장할 자리를 고르는 대화 상자. 있는 파일을 고르면 덮어쓸지 Windows 가 묻는다.
fn pick_save(owner: HWND, name: &str) -> Option<String> {
    unsafe {
        let dlg: IFileSaveDialog = CoCreateInstance(&FileSaveDialog, None, CLSCTX_INPROC_SERVER).ok()?;
        let opts = dlg.GetOptions().ok()?;
        dlg.SetOptions(opts | FOS_FORCEFILESYSTEM | FOS_OVERWRITEPROMPT).ok()?;
        let types = [
            COMDLG_FILTERSPEC { pszName: w!("로그 파일 (*.log)"), pszSpec: w!("*.log") },
            COMDLG_FILTERSPEC { pszName: w!("모든 파일"), pszSpec: w!("*.*") },
        ];
        dlg.SetFileTypes(&types).ok()?;
        dlg.SetDefaultExtension(w!("log")).ok()?;
        let n = wide(name);
        dlg.SetFileName(PCWSTR(n.as_ptr())).ok()?;
        dlg.Show(Some(owner)).ok()?;
        let p = dlg.GetResult().ok()?.GetDisplayName(SIGDN_FILESYSPATH).ok()?;
        let s = p.to_string().ok();
        CoTaskMemFree(Some(p.0 as *const _));
        s
    }
}

fn autostart_command() -> String {
    format!("\"{}\" --background", paths::tray_exe().to_string_lossy())
}

/// Windows 시작 때 실행하도록 등록돼 있는지.
pub fn autostart_get() -> bool {
    let mut buf = [0u16; 1024];
    let mut size = (buf.len() * 2) as u32;
    let ok = unsafe { RegGetValueW(HKEY_CURRENT_USER, RUN_KEY, RUN_VALUE, RRF_RT_REG_SZ, None, Some(buf.as_mut_ptr() as *mut _), Some(&mut size)).is_ok() };
    ok && paths::normalize(&from_wide(&buf)) == paths::normalize(&autostart_command())
}

pub fn autostart_set(on: bool) {
    unsafe {
        if on {
            let v = wide(&autostart_command());
            let _ = RegSetKeyValueW(HKEY_CURRENT_USER, RUN_KEY, RUN_VALUE, REG_SZ.0, Some(v.as_ptr() as *const _), (v.len() * 2) as u32);
        } else {
            let _ = RegDeleteKeyValueW(HKEY_CURRENT_USER, RUN_KEY, RUN_VALUE);
        }
    }
}
