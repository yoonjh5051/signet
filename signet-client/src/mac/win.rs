//! macOS 의 창과 이벤트 (AppKit). Windows 의 `win.rs` 와 같은 이름과 뜻의 함수를 내놓아, 화면과 앱의 동작은 같은 코드를 쓴다.
//!
//! AppKit 은 창을 다루는 도중에 뷰와 위임 객체를 곧바로 다시 부른다. 앱 상태를 빌린 채 그런 일이 일어나지 않도록,
//! 앱이 시키는 창 조작은 모두 `later` 로 지금 처리 중인 일이 끝난 뒤에 한다.

use std::cell::{Cell, RefCell};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use block2::RcBlock;
use objc2::rc::Retained;
use objc2::runtime::{AnyObject, ProtocolObject, Sel};
use objc2::{define_class, msg_send, sel, AnyThread, DefinedClass, MainThreadMarker, MainThreadOnly};
use objc2_app_kit::*;
use objc2_core_foundation::{kCFRunLoopCommonModes, CFRunLoop};
use objc2_foundation::*;

use signet::paths;
use signet::settings::ThemeMode;

use crate::app::{take_msg, Action, App, Deferred, EditId, View, WinKind};
use crate::gfx::{Color, Gfx, Hit, Rect, ScrollArea, Surface, Theme};

thread_local! {
    pub static APP: RefCell<Option<App>> = const { RefCell::new(None) };
    pub static GFX: RefCell<Option<Gfx>> = const { RefCell::new(None) };
    /// 만든 창들. 창을 만들 때만 늘어나고 그 뒤로는 읽기만 한다.
    static NATIVE: RefCell<Vec<Native>> = const { RefCell::new(Vec::new()) };
    static DELEGATE: RefCell<Option<Retained<Delegate>>> = const { RefCell::new(None) };
    /// 입력 칸의 글자색.
    static EDIT_COLOR: Cell<Color> = const { Cell::new(Color::WHITE) };
    /// 그리는 중인 동안 참. 그리는 도중의 무효화는 그리기가 끝나며 지워지므로 뒤로 미룬다.
    static PAINTING: Cell<bool> = const { Cell::new(false) };
    static TOAST: RefCell<Option<Retained<NSTimer>>> = const { RefCell::new(None) };
}

/// 앱 상태를 빌려 쓴다. 이미 쓰는 중이면(이벤트가 겹쳐 들어온 경우) 아무것도 하지 않는다.
pub fn with_app<R>(f: impl FnOnce(&mut App) -> R) -> Option<R> {
    APP.with(|c| c.try_borrow_mut().ok().and_then(|mut g| g.as_mut().map(f)))
}

fn mtm() -> MainThreadMarker {
    MainThreadMarker::new().expect("화면 스레드에서만 부른다")
}

// ───────────────────────── 뒤로 미루기 ─────────────────────────

fn perform(block: &block2::DynBlock<dyn Fn()>) {
    if let Some(main) = CFRunLoop::main() {
        unsafe { main.perform_block(kCFRunLoopCommonModes.map(|m| m.as_ref()), Some(block)) };
        main.wake_up();
    }
}

/// 지금 처리 중인 일이 끝난 뒤에 화면 스레드에서 한다. 부른 차례대로 돈다.
pub fn later(f: impl FnOnce() + 'static) {
    let f = Cell::new(Some(f));
    perform(&RcBlock::new(move || {
        if let Some(f) = f.take() {
            f();
        }
    }));
}

/// 어느 스레드에서든 화면 스레드의 일을 부른다. 스레드를 건너므로 데이터를 담지 않는 함수만 받는다.
pub fn on_main(f: fn()) {
    perform(&RcBlock::new(f));
}

/// 다른 스레드가 보낸 소식(`post`)이 있음을 화면 스레드에 알린다.
pub fn wake() {
    on_main(drain);
}

fn drain() {
    if APP.with(|a| a.try_borrow_mut().is_err()) {
        // 앱 상태를 쓰는 중이다. 소식을 꺼내지 않고 조금 뒤에 다시 온다.
        after(0.02, drain);
        return;
    }
    while let Some(m) = take_msg() {
        if with_app(|app| app.handle(m)).is_none() {
            break;
        }
    }
    run_deferred();
}

/// `secs` 초 뒤에 한 번. 메뉴나 대화 상자가 떠 있어도 돈다.
fn after(secs: f64, f: impl Fn() + 'static) -> Retained<NSTimer> {
    timer(secs, false, f)
}

fn timer(secs: f64, repeats: bool, f: impl Fn() + 'static) -> Retained<NSTimer> {
    let block = RcBlock::new(move |_: std::ptr::NonNull<NSTimer>| f());
    unsafe {
        let t = NSTimer::timerWithTimeInterval_repeats_block(secs, repeats, &block);
        NSRunLoop::mainRunLoop().addTimer_forMode(&t, NSRunLoopCommonModes);
        t
    }
}

// ───────────────────────── 창 하나 ─────────────────────────

/// 창의 식별자. 0 은 없는 창.
#[derive(Clone, Copy, PartialEq, Eq, Default, Debug)]
pub struct Handle(u8);

/// AppKit 쪽의 것. 앱 상태(`Win`)와 따로 두어, 앱 상태를 빌리지 않고도 쓸 수 있다.
struct Native {
    handle: Handle,
    kind: WinKind,
    window: Retained<NSWindow>,
    view: Retained<PaintView>,
    edits: Vec<(EditId, Retained<NSTextField>)>,
    /// 화면에 놓이면 입력을 받을 칸. 숨은 칸은 입력을 받을 수 없어 놓일 때까지 기다린다.
    want_focus: Cell<Option<EditId>>,
    resize_cursor: Cell<bool>,
}

fn native<R>(h: Handle, f: impl FnOnce(&Native) -> R) -> Option<R> {
    NATIVE.with(|n| n.borrow().iter().find(|n| n.handle == h).map(f))
}

pub struct Win {
    pub hwnd: Handle,
    pub surface: Surface,
    pub hits: Vec<Hit>,
    pub scrolls: Vec<ScrollArea>,
    pub mouse: Option<(f32, f32)>,
    pub down: bool,
    pressed: Option<Action>,
    hover: Option<Rect>,
    placed: Vec<(EditId, Rect)>,
}

fn limit(id: EditId) -> usize {
    if matches!(id, EditId::Otp | EditId::MOtpCode) {
        8
    } else {
        256
    }
}

fn size(w: f32, h: f32) -> NSSize {
    NSSize::new(w as f64, h as f64)
}

impl Win {
    pub fn create(kind: WinKind) -> Option<Win> {
        let mtm = mtm();
        let handle = Handle(kind as u8 + 1);
        let (sz, title) = match kind {
            WinKind::Main => (size(1060.0, 700.0), "Signet"),
            WinKind::Prompt => (size(440.0, 480.0), "Signet 키 잠금"),
            WinKind::Alert => (size(392.0, 176.0), "Signet 긴급 알림"),
        };
        let frame = NSRect::new(NSPoint::ZERO, sz);
        let window: Retained<NSWindow> = match kind {
            WinKind::Main => {
                let style = NSWindowStyleMask::Titled | NSWindowStyleMask::Closable | NSWindowStyleMask::Miniaturizable | NSWindowStyleMask::Resizable | NSWindowStyleMask::FullSizeContentView;
                Retained::into_super(MainWindow::new(mtm, frame, style))
            }
            // 암호 창과 경보 창은 다른 앱 위에 뜬다. 앱을 앞으로 끌어내지 않는 패널이라, 암호 창은 그 자리에서 입력만 받고
            // 닫으면 쓰던 앱(터미널 등)이 그대로 입력을 이어받는다.
            WinKind::Prompt => {
                let style = NSWindowStyleMask::Titled | NSWindowStyleMask::Closable | NSWindowStyleMask::FullSizeContentView | NSWindowStyleMask::NonactivatingPanel;
                Retained::into_super(Retained::into_super(Panel::new(mtm, kind, frame, style)))
            }
            WinKind::Alert => {
                let style = NSWindowStyleMask::Borderless | NSWindowStyleMask::NonactivatingPanel;
                Retained::into_super(Retained::into_super(Panel::new(mtm, kind, frame, style)))
            }
        };
        unsafe { window.setReleasedWhenClosed(false) };
        window.setTitle(&NSString::from_str(title));
        window.setTitleVisibility(NSWindowTitleVisibility::Hidden);
        window.setTitlebarAppearsTransparent(true);
        window.setHidesOnDeactivate(false);
        match kind {
            WinKind::Main => {
                window.setContentMinSize(size(880.0, 580.0));
                // 닫으면 숨는 창이라 전체 화면(별도 공간)을 쓰지 않는다. 초록 버튼은 창을 화면에 맞춰 키운다.
                window.setCollectionBehavior(NSWindowCollectionBehavior::FullScreenNone);
                window.center();
            }
            _ => {
                window.setLevel(NSModalPanelWindowLevel);
                window.setCollectionBehavior(NSWindowCollectionBehavior::CanJoinAllSpaces | NSWindowCollectionBehavior::FullScreenAuxiliary);
            }
        }
        let view = PaintView::new(mtm, handle, kind, frame);
        window.setContentView(Some(&view));
        if kind == WinKind::Alert {
            // 테두리 없는 창에 둥근 모서리와 그림자를 준다.
            window.setOpaque(false);
            window.setBackgroundColor(Some(&NSColor::clearColor()));
            window.setHasShadow(true);
            view.setWantsLayer(true);
            if let Some(l) = view.layer() {
                let _: () = unsafe { msg_send![&l, setCornerRadius: 12.0f64] };
                l.setMasksToBounds(true);
            }
        }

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
        let delegate = delegate();
        window.setDelegate(Some(ProtocolObject::from_ref(&*delegate)));
        let edits = ids.iter().map(|&(id, password)| (id, text_field(mtm, password, &delegate, &view))).collect();
        NATIVE.with(|n| n.borrow_mut().push(Native { handle, kind, window, view, edits, want_focus: Cell::new(None), resize_cursor: Cell::new(false) }));
        Some(Win { hwnd: handle, surface: Surface::new(handle), hits: Vec::new(), scrolls: Vec::new(), mouse: None, down: false, pressed: None, hover: None, placed: Vec::new() })
    }

    /// 이번 프레임에 그려진 자리로 입력 칸을 옮긴다. 그려지지 않은 칸은 숨긴다.
    pub fn place_edits(&mut self, placed: &[(EditId, Rect)]) {
        if self.placed == placed {
            return;
        }
        self.placed = placed.to_vec();
        let (h, placed) = (self.hwnd, self.placed.clone());
        later(move || {
            native(h, |n| {
                for (id, field) in &n.edits {
                    match placed.iter().find(|(i, _)| i == id) {
                        Some((_, r)) => {
                            // 글자가 칸의 왼쪽 끝에서 2pt 들어가 그려진다. 그만큼 밖으로 넓혀 자리를 맞춘다.
                            let tall = 18.0;
                            let origin = NSPoint::new(r.x as f64 - 2.0, (r.y + (r.h - tall) / 2.0).round() as f64);
                            field.setFrame(NSRect::new(origin, size(r.w + 4.0, tall)));
                            field.setHidden(false);
                        }
                        None => {
                            if field.currentEditor().is_some() {
                                n.window.makeFirstResponder(None);
                            }
                            field.setHidden(true);
                        }
                    }
                }
            });
            apply_focus(h);
        });
    }

    fn field<R>(&self, id: EditId, f: impl FnOnce(&NSTextField) -> R) -> Option<R> {
        native(self.hwnd, |n| n.edits.iter().find(|(i, _)| *i == id).map(|(_, e)| f(e)))?
    }

    pub fn edit_text(&self, id: EditId) -> String {
        self.field(id, |e| e.stringValue().to_string()).unwrap_or_default()
    }

    pub fn set_edit_text(&self, id: EditId, s: &str) {
        self.field(id, |e| e.setStringValue(&NSString::from_str(s)));
    }

    pub fn focus_edit(&self, id: EditId) {
        let h = self.hwnd;
        native(h, |n| n.want_focus.set(Some(id)));
        later(move || apply_focus(h));
    }

    /// 지금 입력을 받고 있는 칸.
    pub fn focused_edit(&self) -> Option<EditId> {
        let id = native(self.hwnd, focused)??;
        self.placed.iter().any(|(i, _)| *i == id).then_some(id)
    }

    /// Tab: 보이는 입력 칸 사이를 돈다.
    pub fn focus_next(&self, back: bool) {
        // 화면에 놓인 순서대로 (위에서 아래, 왼쪽에서 오른쪽).
        let mut placed = self.placed.clone();
        placed.sort_by(|(_, a), (_, b)| (a.y, a.x).partial_cmp(&(b.y, b.x)).unwrap_or(std::cmp::Ordering::Equal));
        let n = placed.len();
        if n == 0 {
            return;
        }
        let cur = self.focused_edit();
        let next = match placed.iter().position(|(id, _)| Some(*id) == cur) {
            Some(i) if back => (i + n - 1) % n,
            Some(i) => (i + 1) % n,
            None => 0,
        };
        self.focus_edit(placed[next].0);
    }

    fn hit_at(&self, p: (f32, f32)) -> Option<&Hit> {
        // 나중에 그린 것이 위에 있다.
        self.hits.iter().rev().find(|h| h.rect.contains(p))
    }
}

fn text_field(mtm: MainThreadMarker, password: bool, delegate: &Delegate, parent: &NSView) -> Retained<NSTextField> {
    let e: Retained<NSTextField> = if password { Retained::into_super(Retained::into_super(SecretField::new(mtm))) } else { Retained::into_super(LineField::new(mtm)) };
    e.setBezeled(false);
    e.setBordered(false);
    e.setDrawsBackground(false);
    e.setFocusRingType(NSFocusRingType::None);
    e.setFont(Some(&NSFont::systemFontOfSize(14.0)));
    e.setUsesSingleLineMode(true);
    e.setLineBreakMode(NSLineBreakMode::ByClipping);
    if let Some(c) = e.cell() {
        c.setScrollable(true);
    }
    e.setTextColor(Some(&ns_color(EDIT_COLOR.get())));
    e.setHidden(true);
    unsafe { e.setDelegate(Some(ProtocolObject::from_ref(delegate))) };
    parent.addSubview(&e);
    e
}

/// 여러 줄을 넣으려 할 때 남길 첫 줄. 줄이 바뀌지 않으면 없다.
///
/// 그냥 두면 AppKit 이 줄바꿈을 빈칸으로 바꾼다. 줄 끝까지 복사한 암호에 보이지 않는 빈칸이 붙어 틀린 암호가 된다.
/// Windows 의 입력 칸도 첫 줄만 받는다.
fn first_line(s: &str) -> Option<&str> {
    s.find(['\n', '\r', '\u{b}', '\u{c}', '\u{85}', '\u{2028}', '\u{2029}']).map(|i| &s[..i])
}

/// 입력 칸 둘(보통, 암호)에 같은 것을 더한다: 붙여넣은 텍스트는 첫 줄만 받는다.
macro_rules! one_line_field {
    ($name:ident, $class:literal, $base:ty) => {
        define_class!(
            #[unsafe(super($base))]
            #[thread_kind = MainThreadOnly]
            #[name = $class]
            struct $name;

            impl $name {
                #[unsafe(method(textView:shouldChangeTextInRange:replacementString:))]
                fn should_change(&self, t: &NSTextView, range: NSRange, new: Option<&NSString>) -> bool {
                    let text = new.map(|s| s.to_string());
                    match text.as_deref().and_then(first_line) {
                        Some(line) => {
                            // 줄바꿈이 없는 텍스트로 이 함수를 다시 지난다.
                            unsafe { t.insertText_replacementRange(&NSString::from_str(line), range) };
                            false
                        }
                        None => unsafe { msg_send![super(self), textView: t, shouldChangeTextInRange: range, replacementString: new] },
                    }
                }
            }
        );

        impl $name {
            fn new(mtm: MainThreadMarker) -> Retained<Self> {
                let this = Self::alloc(mtm).set_ivars(());
                unsafe { msg_send![super(this), init] }
            }
        }
    };
}

one_line_field!(LineField, "SignetLineField", NSTextField);
one_line_field!(SecretField, "SignetSecretField", NSSecureTextField);

fn focused(n: &Native) -> Option<EditId> {
    n.edits.iter().find(|(_, e)| e.currentEditor().is_some()).map(|(id, _)| *id)
}

/// 기다리던 칸이 화면에 놓였으면 입력을 받게 하고 내용을 모두 고른다.
fn apply_focus(h: Handle) {
    let target = native(h, |n| {
        let id = n.want_focus.get()?;
        let (_, e) = n.edits.iter().find(|(i, _)| *i == id)?;
        if e.isHidden() {
            return None;
        }
        n.want_focus.set(None);
        Some((n.window.clone(), e.clone()))
    });
    if let Some(Some((window, field))) = target {
        window.makeFirstResponder(Some(&field));
        if let Some(t) = field.currentEditor() {
            unsafe { t.selectAll(None) };
        }
    }
}

fn win_mut(app: &mut App, k: WinKind) -> Option<&mut Win> {
    app.wins[k as usize].as_mut()
}

// ───────────────────────── 이벤트 ─────────────────────────

const TAB: u16 = 0x09;
const RETURN: u16 = 0x0D;
const ESCAPE: u16 = 0x1B;
const PAGE_UP: u16 = 0x21;
const PAGE_DOWN: u16 = 0x22;
const END: u16 = 0x23;
const HOME: u16 = 0x24;
const UP: u16 = 0x26;
const DOWN: u16 = 0x28;

/// Enter·Esc·Tab 과 스크롤 키는 앱이 먼저 본다 (번호는 Windows 의 것을 같이 쓴다).
fn key(kind: WinKind, vk: u16, shift: bool) -> bool {
    let handled = with_app(|app| app.key(kind, vk, shift)).unwrap_or(false);
    run_deferred();
    handled
}

/// 입력 칸이 아닌 곳에 온 키. 처리했으면 참.
fn window_key(kind: WinKind, e: &NSEvent) -> bool {
    let shift = e.modifierFlags().contains(NSEventModifierFlags::Shift);
    // 키보드의 자리 번호: 36 Return, 76 숫자판 Enter, 48 Tab, 53 Esc,
    // 116 PgUp, 121 PgDn, 115 Home, 119 End, 126 ↑, 125 ↓.
    match e.keyCode() {
        36 | 76 => key(kind, RETURN, shift),
        48 => key(kind, TAB, shift),
        53 => key(kind, ESCAPE, shift),
        116 => key(kind, PAGE_UP, shift),
        121 => key(kind, PAGE_DOWN, shift),
        115 => key(kind, HOME, shift),
        119 => key(kind, END, shift),
        126 => key(kind, UP, shift),
        125 => key(kind, DOWN, shift),
        _ => false,
    }
}

define_class!(
    #[unsafe(super(NSWindow))]
    #[thread_kind = MainThreadOnly]
    #[name = "SignetWindow"]
    struct MainWindow;

    impl MainWindow {
        #[unsafe(method(keyDown:))]
        fn key_down(&self, e: &NSEvent) {
            if !window_key(WinKind::Main, e) {
                unsafe { msg_send![super(self), keyDown: e] }
            }
        }
    }
);

impl MainWindow {
    fn new(mtm: MainThreadMarker, frame: NSRect, style: NSWindowStyleMask) -> Retained<Self> {
        let this = Self::alloc(mtm).set_ivars(());
        unsafe { msg_send![super(this), initWithContentRect: frame, styleMask: style, backing: NSBackingStoreType::Buffered, defer: false] }
    }
}

define_class!(
    #[unsafe(super(NSPanel))]
    #[thread_kind = MainThreadOnly]
    #[name = "SignetPanel"]
    #[ivars = WinKind]
    struct Panel;

    impl Panel {
        /// 암호 창만 입력을 받는다. 경보 창은 하던 일을 끊지 않는다.
        #[unsafe(method(canBecomeKeyWindow))]
        fn can_become_key(&self) -> bool {
            *self.ivars() == WinKind::Prompt
        }

        #[unsafe(method(keyDown:))]
        fn key_down(&self, e: &NSEvent) {
            if !window_key(*self.ivars(), e) {
                unsafe { msg_send![super(self), keyDown: e] }
            }
        }

        /// Esc 로 패널을 닫는 AppKit 의 동작도 앱의 것으로 보낸다.
        #[unsafe(method(cancelOperation:))]
        fn cancel(&self, _sender: Option<&AnyObject>) {
            key(*self.ivars(), ESCAPE, false);
        }
    }
);

impl Panel {
    fn new(mtm: MainThreadMarker, kind: WinKind, frame: NSRect, style: NSWindowStyleMask) -> Retained<Self> {
        let this = Self::alloc(mtm).set_ivars(kind);
        let this: Retained<Self> = unsafe { msg_send![super(this), initWithContentRect: frame, styleMask: style, backing: NSBackingStoreType::Buffered, defer: false] };
        // 키 파일을 고르는 창이 떠 있을 때 온 서명 요청에도 답할 수 있게 한다. 주지 않으면 눌러도 반응이 없다.
        this.setWorksWhenModal(true);
        this
    }
}

struct ViewIvars {
    handle: Handle,
    kind: WinKind,
}

define_class!(
    /// 창의 내용 전체. 그리기는 앱에 맡기고 마우스를 앱에 전한다.
    #[unsafe(super(NSView))]
    #[thread_kind = MainThreadOnly]
    #[name = "SignetView"]
    #[ivars = ViewIvars]
    struct PaintView;

    impl PaintView {
        /// 좌표의 원점을 왼쪽 위에 둔다.
        #[unsafe(method(isFlipped))]
        fn is_flipped(&self) -> bool {
            true
        }

        /// 뒤에 있는 창을 누른 첫 번이 버튼에도 전달되게 한다. 큰 창은 macOS 의 관례대로 앞으로 나오기만 한다.
        #[unsafe(method(acceptsFirstMouse:))]
        fn accepts_first_mouse(&self, _e: Option<&NSEvent>) -> bool {
            self.ivars().kind != WinKind::Main
        }

        #[unsafe(method(mouseDownCanMoveWindow))]
        fn mouse_down_can_move_window(&self) -> bool {
            false
        }

        #[unsafe(method(drawRect:))]
        fn draw_rect(&self, _dirty: NSRect) {
            let (h, kind) = (self.ivars().handle, self.ivars().kind);
            PAINTING.set(true);
            let done = with_app(|app| {
                GFX.with(|g| {
                    if let Some(g) = g.borrow_mut().as_mut() {
                        app.paint(kind, g);
                    }
                })
            });
            PAINTING.set(false);
            if done.is_none() && APP.with(|a| a.try_borrow().is_err()) {
                later(move || invalidate(h));
            }
        }

        #[unsafe(method(setFrameSize:))]
        fn set_frame_size(&self, s: NSSize) {
            unsafe { msg_send![super(self), setFrameSize: s] }
            self.setNeedsDisplay(true);
        }

        #[unsafe(method(mouseMoved:))]
        fn mouse_moved(&self, e: &NSEvent) {
            self.moved(e);
        }

        #[unsafe(method(mouseDragged:))]
        fn mouse_dragged(&self, e: &NSEvent) {
            self.moved(e);
        }

        #[unsafe(method(mouseEntered:))]
        fn mouse_entered(&self, e: &NSEvent) {
            self.moved(e);
        }

        #[unsafe(method(mouseExited:))]
        fn mouse_exited(&self, _e: &NSEvent) {
            with_app(|app| {
                if let Some(w) = win_mut(app, self.ivars().kind) {
                    // 끌고 있는 동안에는 창 밖으로 나가도 놓을 때까지 따라간다.
                    if !w.down {
                        w.mouse = None;
                        w.hover = None;
                        w.pressed = None;
                    }
                }
            });
            self.cursor(false);
            self.setNeedsDisplay(true);
        }

        #[unsafe(method(mouseDown:))]
        fn mouse_down(&self, e: &NSEvent) {
            let kind = self.ivars().kind;
            let p = self.point(e);
            // 버튼 같은 것이 없는 제목 자리면 잡고 끌 수 있다 (큰 창은 두 번 누르면 화면에 맞춰 커진다).
            let caption = with_app(|app| {
                let over_control = win_mut(app, kind).is_some_and(|w| w.hit_at(p).is_some());
                !over_control && app.is_caption(kind, p)
            });
            if caption == Some(true) {
                if let Some(window) = self.window() {
                    if kind == WinKind::Main && e.clickCount() == 2 {
                        window.performZoom(None);
                    } else {
                        window.performWindowDragWithEvent(e);
                    }
                }
                return;
            }
            with_app(|app| {
                if let Some(w) = win_mut(app, kind) {
                    w.mouse = Some(p);
                    w.down = true;
                    w.pressed = w.hit_at(p).map(|h| h.action.clone());
                    if let Some(Action::ScrollBar(id)) = w.pressed {
                        app.scroll_press(id, p.1);
                    }
                }
            });
            self.setNeedsDisplay(true);
        }

        #[unsafe(method(mouseUp:))]
        fn mouse_up(&self, e: &NSEvent) {
            let kind = self.ivars().kind;
            let p = self.point(e);
            with_app(|app| {
                let Some(w) = win_mut(app, kind) else { return };
                w.down = false;
                let pressed = w.pressed.take();
                let under = w.hit_at(p).map(|h| h.action.clone());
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
            self.setNeedsDisplay(true);
            run_deferred();
        }

        #[unsafe(method(scrollWheel:))]
        fn scroll_wheel(&self, e: &NSEvent) {
            // 트랙패드는 움직인 포인트를, 마우스 휠은 줄 수를 준다.
            let dy = e.scrollingDeltaY() as f32 * if e.hasPreciseScrollingDeltas() { 1.0 } else { 19.0 };
            let p = self.point(e);
            with_app(|app| {
                let Some(w) = win_mut(app, self.ivars().kind) else { return };
                let Some((id, max)) = w.scrolls.iter().rev().find(|s| s.rect.contains(p)).map(|s| (s.id, s.max())) else { return };
                let cur = app.scroll.get(&id).copied().unwrap_or(0.0);
                app.scroll.insert(id, (cur - dy).clamp(0.0, max));
            });
            self.setNeedsDisplay(true);
        }
    }
);

impl PaintView {
    fn new(mtm: MainThreadMarker, handle: Handle, kind: WinKind, frame: NSRect) -> Retained<Self> {
        let this = Self::alloc(mtm).set_ivars(ViewIvars { handle, kind });
        let this: Retained<Self> = unsafe { msg_send![super(this), initWithFrame: frame] };
        // 창이 앞에 있지 않아도 (암호 창·경보 창) 마우스를 따라간다.
        let options = NSTrackingAreaOptions::MouseMoved | NSTrackingAreaOptions::MouseEnteredAndExited | NSTrackingAreaOptions::ActiveAlways | NSTrackingAreaOptions::InVisibleRect;
        let area = unsafe { NSTrackingArea::initWithRect_options_owner_userInfo(NSTrackingArea::alloc(), NSRect::ZERO, options, Some(&this), None) };
        this.addTrackingArea(&area);
        this
    }

    fn point(&self, e: &NSEvent) -> (f32, f32) {
        let p = self.convertPoint_fromView(e.locationInWindow(), None);
        (p.x as f32, p.y as f32)
    }

    fn moved(&self, e: &NSEvent) {
        let kind = self.ivars().kind;
        let p = self.point(e);
        let resize = with_app(|app| {
            let w = win_mut(app, kind)?;
            w.mouse = Some(p);
            let (hover, over) = match w.hit_at(p) {
                Some(h) => (Some(h.rect), h.action == Action::SidebarDrag),
                None => (None, false),
            };
            if hover != w.hover {
                w.hover = hover;
                self.setNeedsDisplay(true);
            }
            // 왼쪽 메뉴의 경계를 잡고 끄는 중이면 너비를 따라 바꾼다.
            let dragging = w.down && w.pressed == Some(Action::SidebarDrag);
            let resize = dragging || (over && !w.down);
            let bar = w.down && matches!(w.pressed, Some(Action::ScrollBar(_)));
            if dragging {
                app.drag_sidebar(p.0);
            }
            if bar {
                app.drag_scroll(p.1);
            }
            Some(resize)
        });
        if let Some(Some(r)) = resize {
            self.cursor(r);
        }
    }

    /// 왼쪽 메뉴의 경계 위에서는 좌우 크기 조절 커서를 보인다. 바뀔 때만 손대서 입력 칸의 커서를 건드리지 않는다.
    fn cursor(&self, resize: bool) {
        native(self.ivars().handle, |n| {
            if n.resize_cursor.replace(resize) != resize {
                #[allow(deprecated)] // 새 이름(columnResizeCursor)은 macOS 15 부터 있다
                if resize { NSCursor::resizeLeftRightCursor() } else { NSCursor::arrowCursor() }.set();
            }
        });
    }
}

/// 입력 칸이 받은 명령. 앱이 쓰는 키면 참: 앱이 할 일이 없어도 입력 칸의 기본 동작(입력을 마치고 빠져나감)으로 넘기지 않는다.
fn edit_command(control: &NSControl, cmd: Sel) -> bool {
    let keys = [(sel!(insertNewline:), RETURN, false), (sel!(cancelOperation:), ESCAPE, false), (sel!(insertTab:), TAB, false), (sel!(insertBacktab:), TAB, true)];
    let Some(&(_, vk, shift)) = keys.iter().find(|(s, _, _)| *s == cmd) else { return false };
    let Some(kind) = control.window().and_then(|w| kind_of(&w)) else { return false };
    key(kind, vk, shift);
    true
}

define_class!(
    /// AppKit 이 알려 오는 일을 받는 곳: 앱, 창, 입력 칸, 메뉴, 시스템 소식.
    #[unsafe(super(NSObject))]
    #[thread_kind = MainThreadOnly]
    #[name = "SignetDelegate"]
    pub struct Delegate;

    unsafe impl NSObjectProtocol for Delegate {}

    unsafe impl NSApplicationDelegate for Delegate {
        /// Dock 이나 Finder 에서 앱을 다시 열었다.
        #[unsafe(method(applicationShouldHandleReopen:hasVisibleWindows:))]
        fn reopen(&self, _app: &NSApplication, _visible: bool) -> bool {
            with_app(|app| app.show_main());
            false
        }
    }

    unsafe impl NSWindowDelegate for Delegate {
        /// 닫기 버튼. 닫지 않고 앱에 묻는다.
        #[unsafe(method(windowShouldClose:))]
        fn should_close(&self, window: &NSWindow) -> bool {
            if let Some(kind) = kind_of(window) {
                with_app(|app| app.close_requested(kind));
            }
            false
        }
    }

    unsafe impl NSControlTextEditingDelegate for Delegate {
        /// 입력 칸에서 누른 Enter·Esc·Tab. 한글을 조합하는 중에 누른 것은 입력기가 먼저 쓴다.
        #[unsafe(method(control:textView:doCommandBySelector:))]
        fn command(&self, control: &NSControl, _text: &NSTextView, cmd: Sel) -> bool {
            edit_command(control, cmd)
        }
    }

    unsafe impl NSTextFieldDelegate for Delegate {}

    impl Delegate {
        /// 길이 제한. 조합 중인 글자는 건드리지 않는다.
        #[unsafe(method(controlTextDidChange:))]
        fn text_changed(&self, n: &NSNotification) {
            let Some(field) = n.object().and_then(|o| o.downcast::<NSTextField>().ok()) else { return };
            let id = NATIVE.with(|n| n.borrow().iter().flat_map(|n| &n.edits).find(|(_, e)| std::ptr::eq(&**e, &*field)).map(|(id, _)| *id));
            let Some(id) = id else { return };
            let composing = field.currentEditor().and_then(|t| t.downcast::<NSTextView>().ok()).is_some_and(|t| NSTextInputClient::hasMarkedText(&*t));
            let s = field.stringValue();
            if !composing && s.length() > limit(id) {
                let cut: String = s.to_string().chars().take(limit(id)).collect();
                field.setStringValue(&NSString::from_str(&cut));
            }
        }

        #[unsafe(method(openMain:))]
        fn open_main(&self, _s: Option<&AnyObject>) {
            with_app(|app| app.show_main());
        }

        #[unsafe(method(openSettings:))]
        fn open_settings(&self, _s: Option<&AnyObject>) {
            with_app(|app| {
                app.show_main();
                if app.onboard.is_none() && app.stack_dlg.is_none() {
                    app.action(WinKind::Main, Action::Nav(View::Settings));
                }
            });
        }

        #[unsafe(method(toggleLock:))]
        fn toggle_lock(&self, _s: Option<&AnyObject>) {
            with_app(|app| app.action(WinKind::Main, Action::ToggleLock));
            run_deferred();
        }

        #[unsafe(method(quitApp:))]
        fn quit_app(&self, _s: Option<&AnyObject>) {
            with_app(|app| app.tray.remove());
            quit();
        }

        #[unsafe(method(trayClicked:))]
        fn tray_clicked(&self, _s: Option<&AnyObject>) {
            let menu = NSApplication::sharedApplication(self.mtm()).currentEvent().is_some_and(|e| {
                e.r#type() == NSEventType::RightMouseUp || e.modifierFlags().contains(NSEventModifierFlags::Control)
            });
            if menu {
                tray_menu(self);
            } else {
                with_app(|app| app.show_main());
            }
        }

        #[unsafe(method(screenLocked:))]
        fn screen_locked(&self, _n: &NSNotification) {
            with_app(|app| app.session_locked());
        }

        #[unsafe(method(willSleep:))]
        fn will_sleep(&self, _n: &NSNotification) {
            with_app(|app| app.suspending());
        }

        #[unsafe(method(themeChanged:))]
        fn theme_changed(&self, _n: &NSNotification) {
            // 소식이 앱의 모양새(effectiveAppearance)보다 먼저 온다.
            after(0.3, || {
                with_app(|app| {
                    let theme = theme_for(app.settings.theme);
                    if app.theme.dark != theme.dark {
                        app.set_theme(theme);
                    }
                });
            });
        }
    }
);

fn delegate() -> Retained<Delegate> {
    DELEGATE.with(|d| {
        d.borrow_mut()
            .get_or_insert_with(|| {
                let this = Delegate::alloc(mtm()).set_ivars(());
                unsafe { msg_send![super(this), init] }
            })
            .clone()
    })
}

fn kind_of(window: &NSWindow) -> Option<WinKind> {
    NATIVE.with(|n| n.borrow().iter().find(|n| std::ptr::eq(&*n.window, window)).map(|n| n.kind))
}

// ───────────────────────── 메뉴 ─────────────────────────

/// `own` 이면 앱이 직접 받는 항목이고, 아니면 지금 입력을 받는 창이나 칸이 받는다.
fn item(menu: &NSMenu, title: &str, action: Sel, key: &str, own: bool) -> Retained<NSMenuItem> {
    let mtm = mtm();
    unsafe {
        let i = NSMenuItem::initWithTitle_action_keyEquivalent(NSMenuItem::alloc(mtm), &NSString::from_str(title), Some(action), &NSString::from_str(key));
        if own {
            i.setTarget(Some(&delegate()));
        }
        menu.addItem(&i);
        i
    }
}

fn submenu(bar: &NSMenu, title: &str) -> Retained<NSMenu> {
    let mtm = mtm();
    let menu = NSMenu::initWithTitle(NSMenu::alloc(mtm), &NSString::from_str(title));
    let holder = NSMenuItem::new(mtm);
    holder.setSubmenu(Some(&menu));
    bar.addItem(&holder);
    menu
}

/// 화면 위의 메뉴. 입력 칸의 복사·붙여넣기 단축키도 여기에 있어야 동작한다.
fn main_menu() -> Retained<NSMenu> {
    let mtm = mtm();
    let bar = NSMenu::new(mtm);
    let m = submenu(&bar, "Signet");
    item(&m, "설정…", sel!(openSettings:), ",", true);
    m.addItem(&NSMenuItem::separatorItem(mtm));
    item(&m, "Signet 가리기", sel!(hide:), "h", false);
    m.addItem(&NSMenuItem::separatorItem(mtm));
    item(&m, "Signet 끝내기", sel!(quitApp:), "q", true);
    let m = submenu(&bar, "편집");
    item(&m, "실행 취소", sel!(undo:), "z", false);
    item(&m, "실행 복귀", sel!(redo:), "Z", false);
    m.addItem(&NSMenuItem::separatorItem(mtm));
    item(&m, "오려두기", sel!(cut:), "x", false);
    item(&m, "복사하기", sel!(copy:), "c", false);
    item(&m, "붙여넣기", sel!(paste:), "v", false);
    item(&m, "전체 선택", sel!(selectAll:), "a", false);
    let m = submenu(&bar, "윈도우");
    item(&m, "Signet 열기", sel!(openMain:), "0", true);
    item(&m, "최소화", sel!(performMiniaturize:), "m", false);
    item(&m, "확대/축소", sel!(performZoom:), "", false);
    item(&m, "닫기", sel!(performClose:), "w", false);
    bar
}

fn tray_menu(d: &Delegate) {
    let Some((unlocked, has_key)) = with_app(|app| (app.unlocked(), !app.settings.key_path.is_empty())) else { return };
    let Some(Some(button)) = with_app(|app| app.tray.button()) else { return };
    let mtm = d.mtm();
    let menu = NSMenu::new(mtm);
    menu.setAutoenablesItems(false);
    item(&menu, "Signet 열기", sel!(openMain:), "", true);
    menu.addItem(&NSMenuItem::separatorItem(mtm));
    item(&menu, if unlocked { "지금 잠그기" } else { "잠금 해제…" }, sel!(toggleLock:), "", true).setEnabled(has_key);
    menu.addItem(&NSMenuItem::separatorItem(mtm));
    item(&menu, "끝내기", sel!(quitApp:), "", true);
    menu.popUpMenuPositioningItem_atLocation_inView(None, NSPoint::new(0.0, button.bounds().size.height + 5.0), Some(&button));
}

/// 메뉴 막대의 아이콘을 누르면 앱에 알리게 한다.
pub fn connect_tray(button: &NSStatusBarButton) {
    unsafe {
        button.setTarget(Some(&delegate()));
        button.setAction(Some(sel!(trayClicked:)));
    }
    button.sendActionOn(NSEventMask::LeftMouseUp | NSEventMask::RightMouseUp);
}

// ───────────────────────── 앱 ─────────────────────────

/// 창을 만들기 전에 한 번 부른다.
pub fn init() {
    let app = NSApplication::sharedApplication(mtm());
    // 창이 없을 때는 Dock 에 나오지 않는다. 큰 창을 열면 보통 앱이 된다 (`show`).
    app.setActivationPolicy(NSApplicationActivationPolicy::Accessory);
    app.setDelegate(Some(ProtocolObject::from_ref(&*delegate())));
    app.setMainMenu(Some(&main_menu()));
}

/// 이벤트 고리. 끝나면 돌아오지 않는다: `terminate:` 가 프로세스를 끝낸다.
pub fn run_loop() {
    NSApplication::sharedApplication(mtm()).run();
}

/// 앱을 끝낸다.
pub fn quit() {
    later(|| NSApplication::sharedApplication(mtm()).terminate(None));
}

/// 미뤄 둔 일을 한다. 대화 상자는 자기 이벤트 고리를 돌리므로 앱 상태를 빌린 채로 열면 안 된다.
fn run_deferred() {
    if with_app(|app| app.deferred.is_empty()) != Some(false) {
        return;
    }
    later(|| {
        thread_local!(static BUSY: Cell<bool> = const { Cell::new(false) });
        if BUSY.replace(true) {
            return;
        }
        while let Some(Some(d)) = with_app(|app| app.deferred.pop()) {
            match d {
                Deferred::PickKey => {
                    let r = pick(Some(&paths::ssh_dir()));
                    with_app(|app| app.picked_key(r));
                }
                Deferred::SaveText(name, text) => {
                    let r = match pick_save(&name) {
                        Some(p) => std::fs::write(&p, text).map(|_| Some(p)).map_err(|e| e.to_string()),
                        None => Ok(None),
                    };
                    with_app(|app| app.saved_text(r));
                }
                Deferred::Open(target) => open(target),
            }
        }
        BUSY.set(false);
    });
}

/// 주소는 브라우저로, 폴더는 Finder 로 연다.
fn open(target: String) {
    std::thread::spawn(move || {
        let _ = Command::new("/usr/bin/open").arg(target).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).status();
    });
}

// ───────────────────────── 창 다루기 ─────────────────────────

/// 그릴 넓이 (포인트).
pub fn client_size(h: Handle) -> Option<(f32, f32)> {
    let s = native(h, |n| n.view.bounds().size)?;
    (s.width >= 1.0 && s.height >= 1.0).then_some((s.width as f32, s.height as f32))
}

pub fn invalidate(h: Handle) {
    if PAINTING.get() {
        later(move || invalidate(h));
        return;
    }
    native(h, |n| n.view.setNeedsDisplay(true));
}

pub fn is_visible(h: Handle) -> bool {
    native(h, |n| n.window.isVisible() || n.window.isMiniaturized()).unwrap_or(false)
}

pub fn show(h: Handle, activate: bool) {
    later(move || {
        let Some((window, kind)) = native(h, |n| (n.window.clone(), n.kind)) else { return };
        match kind {
            WinKind::Main => {
                let app = NSApplication::sharedApplication(mtm());
                app.setActivationPolicy(NSApplicationActivationPolicy::Regular);
                if window.isMiniaturized() {
                    window.deminiaturize(None);
                }
                window.makeKeyAndOrderFront(None);
                #[allow(deprecated)] // 새 방식(activate)은 macOS 14 부터 있고, 앞에 있는 앱이 양보해야만 동작한다
                app.activateIgnoringOtherApps(true);
            }
            _ => {
                window.orderFrontRegardless();
                if activate {
                    window.makeKeyAndOrderFront(None);
                    apply_focus(h);
                }
            }
        }
    });
}

pub fn hide(h: Handle) {
    later(move || {
        let Some((window, kind)) = native(h, |n| (n.window.clone(), n.kind)) else { return };
        window.orderOut(None);
        if kind == WinKind::Main {
            NSApplication::sharedApplication(mtm()).setActivationPolicy(NSApplicationActivationPolicy::Accessory);
            // 암호 창이 떠 있으면 계속 입력을 받게 한다.
            if let Some(p) = native(Handle(WinKind::Prompt as u8 + 1), |n| n.window.clone()) {
                if p.isVisible() {
                    p.makeKeyAndOrderFront(None);
                }
            }
        }
    });
}

pub fn is_zoomed(h: Handle) -> bool {
    native(h, |n| n.window.isZoomed()).unwrap_or(false)
}

/// 창 버튼의 일. macOS 에서는 창에 달린 버튼이 하므로 앱의 그림에는 나오지 않는다.
pub fn window_command(h: Handle, a: &Action) {
    let a = a.clone();
    later(move || {
        let Some(window) = native(h, |n| n.window.clone()) else { return };
        match a {
            Action::WinMinimize => window.miniaturize(None),
            Action::WinMaximize => window.performZoom(None),
            Action::WinClose => window.performClose(None),
            _ => {}
        }
    });
}

/// 메뉴 막대와 Dock 을 뺀 자리.
fn work_area() -> NSRect {
    NSScreen::mainScreen(mtm()).map(|s| s.visibleFrame()).unwrap_or(NSRect::new(NSPoint::ZERO, size(1280.0, 720.0)))
}

/// 왼쪽 위가 화면의 `(x, top)` 인 자리에 놓는다. macOS 의 화면 좌표는 아래에서 위로 간다.
fn place(h: Handle, w: f64, hh: f64, at: impl FnOnce(NSRect) -> NSPoint + 'static) {
    later(move || {
        let wa = work_area();
        let hh = hh.min(wa.size.height);
        let p = at(wa);
        native(h, |n| n.window.setFrame_display(NSRect::new(NSPoint::new(p.x.round(), (p.y - hh).round()), NSSize::new(w, hh)), true));
    });
}

/// 암호·확인 창: 화면 가운데 조금 위. 화면이 낮으면 작업 영역에 맞춰 줄인다(내용은 `dialogs::prompt` 가 좁혀 그린다).
pub fn place_prompt(h: Handle, cw: f32, ch: f32) {
    let (w, hh) = (cw as f64, ch as f64);
    place(h, w, hh, move |wa| {
        let top = wa.origin.y + wa.size.height;
        NSPoint::new(wa.origin.x + (wa.size.width - w) / 2.0, top - (wa.size.height - hh).max(0.0) * 0.4)
    });
}

/// 경보 창: macOS 의 알림처럼 화면 오른쪽 위.
pub fn place_alert(h: Handle, cw: f32, ch: f32) {
    let w = cw as f64;
    place(h, w, ch as f64, move |wa| NSPoint::new(wa.origin.x + wa.size.width - w - 16.0, wa.origin.y + wa.size.height - 16.0));
}

pub fn start_timers(_main: Handle) {
    timer(15.0, true, || {
        with_app(|app| app.tick());
    });
    let d = delegate();
    unsafe {
        // 앱이 뒤에 있어도 바로 받는다. 보통 등록으로는 앱이 앞으로 나올 때까지 미뤄진다.
        let now = NSNotificationSuspensionBehavior::DeliverImmediately;
        let center = NSDistributedNotificationCenter::defaultCenter();
        center.addObserver_selector_name_object_suspensionBehavior(&d, sel!(screenLocked:), Some(ns_string!("com.apple.screenIsLocked")), None, now);
        center.addObserver_selector_name_object_suspensionBehavior(&d, sel!(themeChanged:), Some(ns_string!("AppleInterfaceThemeChangedNotification")), None, now);
        let center = NSWorkspace::sharedWorkspace().notificationCenter();
        center.addObserver_selector_name_object(&d, sel!(willSleep:), Some(NSWorkspaceWillSleepNotification), None);
        // 다른 사용자로 바꿨다. 이 사용자의 화면이 잠긴 것과 같다.
        center.addObserver_selector_name_object(&d, sel!(screenLocked:), Some(NSWorkspaceSessionDidResignActiveNotification), None);
    }
}

pub fn start_toast_timer(_main: Handle) {
    let t = after(1.8, || {
        with_app(|app| app.clear_toast());
    });
    if let Some(old) = TOAST.replace(Some(t)) {
        old.invalidate();
    }
}

// ───────────────────────── 색 ─────────────────────────

fn ns_color(c: Color) -> Retained<NSColor> {
    NSColor::colorWithSRGBRed_green_blue_alpha(c.0 as f64, c.1 as f64, c.2 as f64, c.3 as f64)
}

/// 설정에서 고른 테마. "시스템" 이면 macOS 의 화면 모드를 따른다.
pub fn theme_for(mode: ThemeMode) -> Theme {
    match mode {
        ThemeMode::Light => Theme::light(),
        ThemeMode::Dark => Theme::dark(),
        ThemeMode::System => system_theme(),
    }
}

/// macOS 의 화면 모드(라이트/다크)를 따른다.
pub fn system_theme() -> Theme {
    let look = NSApplication::sharedApplication(mtm()).effectiveAppearance();
    let (light, dark) = unsafe { (NSAppearanceNameAqua, NSAppearanceNameDarkAqua) };
    let best = look.bestMatchFromAppearancesWithNames(&NSArray::from_slice(&[light, dark]));
    if best.is_some_and(|b| &*b == dark) {
        Theme::dark()
    } else {
        Theme::light()
    }
}

pub fn set_edit_theme(t: &Theme) {
    EDIT_COLOR.set(t.text);
    let c = ns_color(t.text);
    NATIVE.with(|n| n.borrow().iter().flat_map(|n| &n.edits).for_each(|(_, e)| e.setTextColor(Some(&c))));
}

/// 창의 버튼·커서·선택 색을 앱의 테마에 맞춘다.
pub fn apply_dark_title(h: Handle, dark: bool) {
    later(move || {
        let look = NSAppearance::appearanceNamed(unsafe { if dark { NSAppearanceNameDarkAqua } else { NSAppearanceNameAqua } });
        if let Some(window) = native(h, |n| n.window.clone()) {
            window.setAppearance(look.as_deref());
        }
    });
}

// ───────────────────────── 그 밖 ─────────────────────────

pub fn copy_to_clipboard(_owner: Handle, s: &str) {
    let p = NSPasteboard::generalPasteboard();
    p.clearContents();
    p.setString_forType(&NSString::from_str(s), unsafe { NSPasteboardTypeString });
}

/// 파일을 고르는 대화 상자.
fn pick(start: Option<&Path>) -> Option<String> {
    let panel = NSOpenPanel::openPanel(mtm());
    panel.setCanChooseFiles(true);
    panel.setCanChooseDirectories(false);
    panel.setAllowsMultipleSelection(false);
    // `.ssh` 안의 파일을 고른다.
    panel.setShowsHiddenFiles(true);
    if let Some(dir) = start.filter(|d| d.is_dir()) {
        panel.setDirectoryURL(Some(&NSURL::fileURLWithPath(&NSString::from_str(&dir.to_string_lossy()))));
    }
    if panel.runModal() != NSModalResponseOK {
        return None;
    }
    Some(panel.URL()?.path()?.to_string())
}

/// 텍스트를 저장할 자리를 고르는 대화 상자. 있는 파일을 고르면 덮어쓸지 macOS 가 묻는다.
fn pick_save(name: &str) -> Option<String> {
    let panel = NSSavePanel::savePanel(mtm());
    panel.setNameFieldStringValue(&NSString::from_str(name));
    if panel.runModal() != NSModalResponseOK {
        return None;
    }
    Some(panel.URL()?.path()?.to_string())
}

// ── 로그인할 때 실행 ──

const AGENT: &str = "local.signet.agent";

fn agent_path() -> Option<PathBuf> {
    std::env::var_os("HOME").map(|h| PathBuf::from(h).join("Library/LaunchAgents").join(format!("{AGENT}.plist")))
}

fn agent_plist(exe: &str) -> String {
    let exe = exe.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;");
    format!(
        r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>{AGENT}</string>
	<key>ProgramArguments</key>
	<array>
		<string>{exe}</string>
		<string>--background</string>
	</array>
	<key>RunAtLoad</key>
	<true/>
	<key>ProcessType</key>
	<string>Interactive</string>
</dict>
</plist>
"#
    )
}

/// 로그인할 때 실행하도록 등록돼 있는지 (지금 이 자리의 앱으로).
pub fn autostart_get() -> bool {
    agent_path().and_then(|p| std::fs::read_to_string(p).ok()).is_some_and(|s| s == agent_plist(&paths::tray_exe().to_string_lossy()))
}

/// `~/Library/LaunchAgents` 에 적거나 지운다. 다음 로그인부터 적용된다.
pub fn autostart_set(on: bool) {
    let Some(p) = agent_path() else { return };
    if on {
        if let Some(dir) = p.parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        let _ = std::fs::write(&p, agent_plist(&paths::tray_exe().to_string_lossy()));
    } else {
        let _ = std::fs::remove_file(&p);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_first_pasted_line_is_kept() {
        assert_eq!(super::first_line("abc"), None);
        assert_eq!(super::first_line("abc "), None);
        assert_eq!(super::first_line("abc\n"), Some("abc"));
        assert_eq!(super::first_line("abc\r\ndef\r\n"), Some("abc"));
        assert_eq!(super::first_line("암호\u{2028}x"), Some("암호"));
        assert_eq!(super::first_line("\nabc"), Some(""));
    }


    #[test]
    fn agent_plist_escapes_the_path() {
        let s = agent_plist("/Applications/A & <B>/signet");
        assert!(s.contains("<string>/Applications/A &amp; &lt;B&gt;/signet</string>"));
    }
}
