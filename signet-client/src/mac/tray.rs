//! macOS 의 메뉴 막대 아이콘과 알림.

use std::process::{Command, Stdio};
use std::ptr::NonNull;
use std::sync::atomic::{AtomicBool, AtomicU8, Ordering};

use block2::{DynBlock, RcBlock};
use objc2::rc::Retained;
use objc2::runtime::{Bool, ProtocolObject};
use objc2::{define_class, msg_send, AnyThread, MainThreadMarker};
use objc2_app_kit::{NSImage, NSStatusBar, NSStatusBarButton, NSStatusItem, NSSquareStatusItemLength};
use objc2_foundation::{NSError, NSObject, NSObjectProtocol, NSString};
use objc2_user_notifications::*;

use crate::app::{Action, WinKind};
pub use crate::app::{Level, TrayState};
use crate::gfx::{self, rgb, Color, Gfx, Rect, Theme, BRAND, BRAND_DARK};
use crate::win::{self, Handle};

/// 메뉴 막대 아이콘의 크기 (포인트).
const SIZE: i32 = 18;

pub struct Tray {
    /// 미리 보기(창 없이 그림만 그릴 때)에는 없다.
    item: Option<Retained<NSStatusItem>>,
    locked: Option<Retained<NSImage>>,
    /// 파란 아이콘은 밝은 테마용과 어두운 테마용을 둘 다 만들어 둔다 (`[밝게, 어둡게]`).
    unlocked: [Option<Retained<NSImage>>; 2],
    alert: [Option<Retained<NSImage>>; 2],
    dark: bool,
    state: TrayState,
    tip: String,
}

fn draw(gfx: &mut Gfx, theme: Theme, bg: Color, dot: bool) -> Option<Retained<NSImage>> {
    gfx::make_image(gfx, SIZE, theme, |ui| {
        let s = SIZE as f32;
        ui.mark(Rect::new(0.0, 0.0, s, s), bg);
        if dot {
            ui.circle(s * 0.76, s * 0.24, s * 0.24, rgb(0xFFFFFF));
            ui.circle(s * 0.76, s * 0.24, s * 0.18, rgb(0xE5362D));
        }
    })
}

impl Tray {
    pub fn new(hwnd: Handle, gfx: &mut Gfx, theme: Theme) -> Tray {
        let live = hwnd != Handle::default();
        let blue = [rgb(BRAND), rgb(BRAND_DARK)];
        let tray = Tray {
            item: live.then(|| NSStatusBar::systemStatusBar().statusItemWithLength(NSSquareStatusItemLength)),
            locked: draw(gfx, theme, rgb(0x6B7482), false),
            unlocked: blue.map(|c| draw(gfx, theme, c, false)),
            alert: blue.map(|c| draw(gfx, theme, c, true)),
            dark: theme.dark,
            state: TrayState::Locked,
            tip: "Signet".into(),
        };
        if live {
            if let Some(b) = tray.button() {
                win::connect_tray(&b);
            }
            ask_permission();
        }
        tray.refresh();
        tray
    }

    pub fn button(&self) -> Option<Retained<NSStatusBarButton>> {
        self.item.as_ref()?.button(MainThreadMarker::new()?)
    }

    /// 창에는 아이콘이 없다. 앱 아이콘은 앱 묶음에 들어 있다.
    pub fn dress(&self, _h: Handle) {}

    /// 테마가 바뀌었다. 파란 아이콘도 그 테마의 것으로 바꾼다.
    pub fn set_dark(&mut self, dark: bool) {
        if dark != self.dark {
            self.dark = dark;
            self.refresh();
        }
    }

    fn refresh(&self) {
        let Some(b) = self.button() else { return };
        let i = self.dark as usize;
        let image = match self.state {
            TrayState::Locked => &self.locked,
            TrayState::Unlocked => &self.unlocked[i],
            TrayState::Alert => &self.alert[i],
        };
        b.setImage(image.as_deref());
        b.setToolTip(Some(&NSString::from_str(&self.tip)));
    }

    pub fn update(&mut self, state: TrayState, tip: &str) {
        if state == self.state && tip == self.tip {
            return;
        }
        self.state = state;
        self.tip = tip.to_string();
        self.refresh();
    }

    /// macOS 알림을 띄운다.
    pub fn notify(&self, title: &str, text: &str, level: Level) {
        if self.item.is_none() {
            return;
        }
        if PERMISSION.load(Ordering::SeqCst) == UNAVAILABLE {
            return notify_by_script(title, text);
        }
        let content = UNMutableNotificationContent::new();
        content.setTitle(&NSString::from_str(title));
        content.setBody(&NSString::from_str(text));
        if level != Level::Info {
            content.setSound(Some(&UNNotificationSound::defaultSound()));
        }
        // 이름이 같으면 앞의 알림을 덮어쓴다. 하나씩 따로 남게 매번 다른 이름을 준다.
        let id = NSString::from_str(&format!("signet-{}", signet::util::random_hex(8)));
        let request = UNNotificationRequest::requestWithIdentifier_content_trigger(&id, &content, None);
        UNUserNotificationCenter::currentNotificationCenter().addNotificationRequest_withCompletionHandler(&request, None);
    }

    pub fn remove(&self) {
        if let Some(i) = &self.item {
            NSStatusBar::systemStatusBar().removeStatusItem(i);
        }
    }
}

// ───────────────────────── 알림 ─────────────────────────

/// 앱 묶음으로 돌고 있어 알림 센터를 쓴다. 사용자가 거절했으면 macOS 가 알아서 띄우지 않는다.
const CENTER: u8 = 0;
/// 알림 센터를 쓸 수 없다 (앱 묶음이 아니거나 macOS 가 받아 주지 않았다). 스크립트로 띄운다.
const UNAVAILABLE: u8 = 1;
static PERMISSION: AtomicU8 = AtomicU8::new(UNAVAILABLE);
/// macOS 가 이 앱의 알림을 띄우지 않는다. 사용자가 거절했거나 시스템 설정에서 껐다.
static OFF: AtomicBool = AtomicBool::new(false);

/// 알림을 켜는 시스템 설정 화면.
pub const NOTIFY_SETTINGS: &str = "x-apple.systempreferences:com.apple.Notifications-Settings.extension";

pub fn notifications_off() -> bool {
    OFF.load(Ordering::SeqCst)
}

/// 알림이 켜져 있는지 macOS 에 다시 묻는다. 답은 뒤에 오고 `notifications_off` 에 적힌다.
/// 시스템 설정에서 바꿔도 앱에 알려 주지 않아, 창이 보이는 동안 가끔 부른다.
pub fn check_notifications() {
    if PERMISSION.load(Ordering::SeqCst) != CENTER {
        return;
    }
    let answered = RcBlock::new(|s: NonNull<UNNotificationSettings>| {
        let off = unsafe { s.as_ref() }.authorizationStatus() == UNAuthorizationStatus::Denied;
        if OFF.swap(off, Ordering::SeqCst) != off {
            win::on_main(|| {
                win::with_app(|app| app.invalidate(WinKind::Main));
            });
        }
    });
    UNUserNotificationCenter::currentNotificationCenter().getNotificationSettingsWithCompletionHandler(&answered);
}

define_class!(
    #[unsafe(super(NSObject))]
    #[name = "SignetNotificationDelegate"]
    struct Center;

    unsafe impl NSObjectProtocol for Center {}

    unsafe impl UNUserNotificationCenterDelegate for Center {
        /// 앱이 앞에 있어도 띄운다.
        #[unsafe(method(userNotificationCenter:willPresentNotification:withCompletionHandler:))]
        fn will_present(&self, _c: &UNUserNotificationCenter, _n: &UNNotification, done: &DynBlock<dyn Fn(UNNotificationPresentationOptions)>) {
            done.call((UNNotificationPresentationOptions::Banner | UNNotificationPresentationOptions::List | UNNotificationPresentationOptions::Sound,));
        }

        /// 알림을 눌렀다.
        #[unsafe(method(userNotificationCenter:didReceiveNotificationResponse:withCompletionHandler:))]
        fn clicked(&self, _c: &UNUserNotificationCenter, _r: &UNNotificationResponse, done: &DynBlock<dyn Fn()>) {
            win::on_main(|| {
                win::with_app(|app| app.action(WinKind::Main, Action::AlertOpen));
            });
            done.call(());
        }
    }
);

impl Center {
    fn new() -> Retained<Self> {
        let this = Self::alloc().set_ivars(());
        unsafe { msg_send![super(this), init] }
    }
}

/// 알림을 띄워도 되는지 macOS 가 사용자에게 한 번 묻게 한다.
fn ask_permission() {
    // 앱 묶음이 아닌 실행 파일이 알림 센터를 부르면 macOS 가 프로세스를 죽인다.
    if signet::paths::bundle().is_none() {
        return;
    }
    PERMISSION.store(CENTER, Ordering::SeqCst);
    let center = UNUserNotificationCenter::currentNotificationCenter();
    let delegate = Center::new();
    center.setDelegate(Some(ProtocolObject::from_ref(&*delegate)));
    // 알림 센터는 위임 객체를 붙들지 않는다. 앱이 끝날 때까지 둔다.
    std::mem::forget(delegate);
    let answered = RcBlock::new(|granted: Bool, error: *mut NSError| {
        // 사용자가 거절한 것(UNErrorCodeNotificationsNotAllowed = 1)은 따른다. 그 밖의 오류만 다른 방법으로 알린다.
        let refused = unsafe { error.as_ref() }.is_none_or(|e| e.code() == 1);
        if !granted.as_bool() && !refused {
            PERMISSION.store(UNAVAILABLE, Ordering::SeqCst);
        }
        check_notifications();
    });
    center.requestAuthorizationWithOptions_completionHandler(UNAuthorizationOptions::Alert | UNAuthorizationOptions::Sound, &answered);
}

/// 내용은 스크립트에 끼워 넣지 않고 인자로 넘긴다 (서버가 준 텍스트가 들어 있다).
fn notify_by_script(title: &str, text: &str) {
    let (title, text) = (title.to_string(), text.to_string());
    std::thread::spawn(move || {
        let _ = Command::new("/usr/bin/osascript")
            .args(["-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run", "--"])
            .args([title, text])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    });
}
