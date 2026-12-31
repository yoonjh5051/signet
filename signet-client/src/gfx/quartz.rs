//! macOS 의 그리기: Quartz(도형)·CoreText(글자)·SF Symbols(아이콘).
//!
//! 좌표는 Windows 쪽과 같다: 왼쪽 위가 원점이고, 단위는 포인트다. 그릴 곳은 그렇게 뒤집힌(flipped) 상태로 온다.

use std::collections::HashMap;

use objc2::rc::Retained;
use objc2::runtime::AnyObject;
use objc2::AnyThread;
use objc2_app_kit::{
    NSColor, NSCompositingOperation, NSFont, NSFontWeightBold, NSFontWeightRegular, NSFontWeightSemibold, NSGraphicsContext, NSImage, NSImageSymbolConfiguration,
};
use objc2_core_foundation::{CFAttributedString, CFRange, CFRetained, CGAffineTransform, CGPoint, CGRect, CGSize, Type};
use objc2_core_graphics::{
    CGBitmapContextCreate, CGBitmapContextCreateImage, CGColor, CGColorSpace, CGContext, CGImageAlphaInfo, CGImageByteOrderInfo, CGPath, kCGColorSpaceSRGB,
};
use objc2_core_text::{kCTFontAttributeName, kCTForegroundColorFromContextAttributeName, CTFont, CTLine, CTLineTruncationType, CTTypesetter};
use objc2_foundation::{NSArray, NSAttributedString, NSDictionary, NSNumber, NSPoint, NSRect, NSSize, NSString};

use super::{glyph, Align, Color, Family, Font, Frame, Input, Rect, Theme, Ui};
use crate::win::Handle;

fn cg(r: &Rect) -> CGRect {
    CGRect::new(CGPoint::new(r.x as f64, r.y as f64), CGSize::new(r.w as f64, r.h as f64))
}

/// Segoe 글리프와 같은 뜻의 SF Symbols 이름.
fn symbol(g: char) -> &'static str {
    match g {
        glyph::LOCK => "lock.fill",
        glyph::UNLOCK => "lock.open.fill",
        glyph::SETTINGS => "gearshape",
        glyph::KEY => "key",
        glyph::CHECK => "checkmark",
        glyph::WARNING => "exclamationmark.triangle",
        glyph::ERROR => "xmark.circle",
        glyph::INFO => "info.circle",
        glyph::HISTORY => "clock.arrow.circlepath",
        glyph::BELL => "bell",
        glyph::REFRESH => "arrow.clockwise",
        glyph::HOME => "house",
        glyph::FINGERPRINT => "touchid",
        glyph::PACKAGE => "shippingbox",
        glyph::FORWARD => "arrow.right",
        glyph::BACK => "arrow.left",
        glyph::ADD => "plus",
        glyph::WIN_MIN => "minus",
        glyph::WIN_MAX => "square",
        glyph::WIN_RESTORE => "square.on.square",
        glyph::WIN_CLOSE => "xmark",
        glyph::TAG => "tag",
        glyph::COMPLETED => "checkmark.circle",
        glyph::SIGN => "pencil",
        glyph::ADMIN => "person.badge.key",
        glyph::SHIELD => "shield",
        glyph::GLOBE => "globe",
        glyph::PEOPLE => "person.2",
        glyph::CHEVRON_DOWN => "chevron.down",
        glyph::CHEVRON_UP => "chevron.up",
        _ => "questionmark",
    }
}

// ───────────────────────── 공용 자원 ─────────────────────────

/// 한 번 만든 글꼴과 아이콘을 모아 둔다.
pub struct Gfx {
    fonts: HashMap<(u32, u16, Family), Retained<NSFont>>,
    icons: HashMap<(char, u32, [u8; 4]), Option<Retained<NSImage>>>,
}

/// 줄 높이. Windows 의 Segoe UI·맑은 고딕과 같은 비율로 두어 여러 줄 텍스트의 높이가 두 쪽에서 비슷하게 나온다.
const LINE: f32 = 1.33;

impl Gfx {
    pub fn new() -> Result<Gfx, String> {
        Ok(Gfx { fonts: HashMap::new(), icons: HashMap::new() })
    }

    fn font(&mut self, f: Font) -> Retained<NSFont> {
        self.fonts
            .entry(((f.size * 4.0) as u32, f.weight, f.family))
            .or_insert_with(|| {
                let weight = unsafe {
                    match f.weight {
                        700.. => NSFontWeightBold,
                        600..700 => NSFontWeightSemibold,
                        _ => NSFontWeightRegular,
                    }
                };
                match f.family {
                    Family::Mono => NSFont::monospacedSystemFontOfSize_weight(f.size as f64, weight),
                    _ => NSFont::systemFontOfSize_weight(f.size as f64, weight),
                }
            })
            .clone()
    }

    fn icon(&mut self, g: char, size: f32, c: Color) -> Option<Retained<NSImage>> {
        let byte = |v: f32| (v * 255.0).round() as u8;
        self.icons
            .entry((g, (size * 4.0) as u32, [byte(c.0), byte(c.1), byte(c.2), byte(c.3)]))
            .or_insert_with(|| {
                let image = NSImage::imageWithSystemSymbolName_accessibilityDescription(&NSString::from_str(symbol(g)), None)?;
                // SF Symbols 는 같은 크기의 Segoe 아이콘보다 조금 크게 그려진다.
                let shape = NSImageSymbolConfiguration::configurationWithPointSize_weight(size as f64 * 0.92, unsafe { NSFontWeightRegular });
                let color = NSColor::colorWithSRGBRed_green_blue_alpha(c.0 as f64, c.1 as f64, c.2 as f64, c.3 as f64);
                let tint = NSImageSymbolConfiguration::configurationWithPaletteColors(&NSArray::from_retained_slice(&[color]));
                image.imageWithSymbolConfiguration(&shape.configurationByApplyingConfiguration(&tint))
            })
            .clone()
    }
}

/// 그리는 면 하나. 한 프레임 동안만 산다.
pub struct Canvas<'a> {
    gfx: &'a mut Gfx,
    cg: CFRetained<CGContext>,
}

/// 글자 한 줄의 위아래 크기.
struct Metrics {
    ascent: f64,
    descent: f64,
}

fn width_of(l: &CTLine) -> f64 {
    let n = std::ptr::null_mut;
    unsafe { l.typographic_bounds(n(), n(), n()) }
}

impl<'a> Canvas<'a> {
    fn color(&self, c: Color) -> CFRetained<CGColor> {
        CGColor::new_srgb(c.0 as f64, c.1 as f64, c.2 as f64, c.3 as f64)
    }

    fn set_fill(&self, c: Color) {
        CGContext::set_fill_color_with_color(Some(&self.cg), Some(&self.color(c)));
    }

    fn round_path(&self, r: Rect, radius: f32) {
        // Quartz 는 반지름이 변의 절반을 넘으면 멈춘다.
        let radius = radius.min(r.w / 2.0).min(r.h / 2.0).max(0.0) as f64;
        let path = unsafe { CGPath::with_rounded_rect(cg(&r), radius, radius, std::ptr::null()) };
        CGContext::add_path(Some(&self.cg), Some(&path));
    }

    pub fn fill(&mut self, r: Rect, c: Color) {
        self.set_fill(c);
        CGContext::fill_rect(Some(&self.cg), cg(&r));
    }

    pub fn fill_round(&mut self, r: Rect, radius: f32, c: Color) {
        self.set_fill(c);
        self.round_path(r, radius);
        CGContext::fill_path(Some(&self.cg));
    }

    /// 선의 가운데가 `r` 의 가장자리를 지난다.
    pub fn stroke_round(&mut self, r: Rect, radius: f32, c: Color, width: f32) {
        CGContext::set_stroke_color_with_color(Some(&self.cg), Some(&self.color(c)));
        CGContext::set_line_width(Some(&self.cg), width as f64);
        self.round_path(r, radius);
        CGContext::stroke_path(Some(&self.cg));
    }

    pub fn circle(&mut self, cx: f32, cy: f32, r: f32, c: Color) {
        self.set_fill(c);
        CGContext::fill_ellipse_in_rect(Some(&self.cg), cg(&Rect::new(cx - r, cy - r, r * 2.0, r * 2.0)));
    }

    pub fn ring(&mut self, cx: f32, cy: f32, r: f32, width: f32, c: Color) {
        CGContext::set_stroke_color_with_color(Some(&self.cg), Some(&self.color(c)));
        CGContext::set_line_width(Some(&self.cg), width as f64);
        CGContext::stroke_ellipse_in_rect(Some(&self.cg), cg(&Rect::new(cx - r, cy - r, r * 2.0, r * 2.0)));
    }

    // ── 글자 ──

    fn attributed(&mut self, s: &str, f: Font) -> Retained<NSAttributedString> {
        let font = self.gfx.font(f);
        let on = NSNumber::new_bool(true);
        unsafe {
            // CFString 과 NSString 은 같은 것이다 (toll-free bridging). 색은 그릴 때 정한다.
            let name = |k: &objc2_core_foundation::CFString| &*(k as *const objc2_core_foundation::CFString).cast::<NSString>();
            let keys: [&NSString; 2] = [name(kCTFontAttributeName), name(kCTForegroundColorFromContextAttributeName)];
            let values: [&AnyObject; 2] = [&font, &on];
            NSAttributedString::new_with_attributes(&NSString::from_str(s), &NSDictionary::from_slices(&keys, &values))
        }
    }

    fn line(&mut self, s: &str, f: Font) -> CFRetained<CTLine> {
        let a = self.attributed(s, f);
        unsafe { CTLine::with_attributed_string(&*Retained::as_ptr(&a).cast::<CFAttributedString>()) }
    }

    fn metrics(&mut self, f: Font) -> Metrics {
        let font = self.gfx.font(f);
        let ct = unsafe { &*Retained::as_ptr(&font).cast::<CTFont>() };
        unsafe { Metrics { ascent: ct.ascent(), descent: ct.descent() } }
    }

    /// 줄 하나를 `top` 에서 시작하는 높이 `h` 의 칸 가운데에 그린다.
    #[allow(clippy::too_many_arguments)] // 그리기 함수: 위치·크기·내용·모양을 한 줄에 받는다
    fn draw_line(&self, l: &CTLine, m: &Metrics, x: f32, w: f32, top: f64, h: f64, align: Align) {
        let x = x as f64
            + match align {
                Align::Left => 0.0,
                Align::Center => (w as f64 - width_of(l)) / 2.0,
                Align::Right => w as f64 - width_of(l),
            };
        let baseline = top + (h + m.ascent - m.descent) / 2.0;
        // 뒤집힌 좌표에서 글자가 거꾸로 서지 않게 글자만 다시 뒤집는다.
        CGContext::set_text_matrix(Some(&self.cg), CGAffineTransform { a: 1.0, b: 0.0, c: 0.0, d: -1.0, tx: 0.0, ty: 0.0 });
        CGContext::set_text_position(Some(&self.cg), x, baseline.round());
        unsafe { l.draw(&self.cg) };
    }

    pub fn text_aligned(&mut self, r: Rect, s: &str, f: Font, c: Color, align: Align) {
        let m = self.metrics(f);
        let rows: Vec<&str> = s.split('\n').collect();
        let lh = (f.size * LINE) as f64;
        let mut top = r.y as f64 + (r.h as f64 - lh * rows.len() as f64) / 2.0;
        self.set_fill(c);
        for row in rows {
            let mut line = self.line(row, f);
            if width_of(&line) > r.w as f64 + 0.5 {
                let dots = self.line("…", f);
                match unsafe { line.truncated_line(r.w as f64, CTLineTruncationType::End, Some(&dots)) } {
                    Some(t) => line = t,
                    None => return,
                }
            }
            self.draw_line(&line, &m, r.x, r.w, top, lh, align);
            top += lh;
        }
    }

    pub fn measure(&mut self, s: &str, f: Font) -> f32 {
        s.split('\n').map(|row| width_of(&self.line(row, f)).ceil() as f32).fold(0.0, f32::max)
    }

    /// 너비에 맞춰 줄을 나눈다. 단어가 한 줄보다 길면 글자에서 자른다.
    fn wrap(&mut self, s: &str, f: Font, w: f32) -> Vec<Option<CFRetained<CTLine>>> {
        let mut out = Vec::new();
        for row in s.split('\n') {
            let row = row.trim_end_matches('\r');
            if row.is_empty() {
                out.push(None);
                continue;
            }
            let a = self.attributed(row, f);
            let len = a.length() as isize;
            unsafe {
                let setter = CTTypesetter::with_attributed_string(&*Retained::as_ptr(&a).cast::<CFAttributedString>());
                let mut at = 0;
                while at < len {
                    let n = setter.suggest_line_break(at, w.max(1.0) as f64).max(1);
                    out.push(Some(setter.line(CFRange { location: at, length: n })));
                    at += n;
                }
            }
        }
        out
    }

    pub fn wrap_height(&mut self, s: &str, f: Font, w: f32) -> f32 {
        (self.wrap(s, f, w).len() as f32 * f.size * LINE).ceil()
    }

    #[allow(clippy::too_many_arguments)] // 그리기 함수: 위치·크기·내용·모양을 한 줄에 받는다
    pub fn text_wrap_aligned(&mut self, x: f32, y: f32, w: f32, s: &str, f: Font, c: Color, align: Align) -> f32 {
        let m = self.metrics(f);
        let rows = self.wrap(s, f, w);
        let lh = (f.size * LINE) as f64;
        self.set_fill(c);
        for (i, row) in rows.iter().enumerate() {
            if let Some(l) = row {
                self.draw_line(l, &m, x, w, y as f64 + lh * i as f64, lh, align);
            }
        }
        (rows.len() as f32 * f.size * LINE).ceil()
    }

    pub fn icon(&mut self, r: Rect, g: char, size: f32, c: Color) {
        let Some(image) = self.gfx.icon(g, size, c) else { return };
        let s = image.size();
        // 반 포인트(레티나의 화소)에 맞춰 흐려지지 않게 한다.
        let snap = |v: f64| (v * 2.0).round() / 2.0;
        let at = NSPoint::new(snap(r.x as f64 + (r.w as f64 - s.width) / 2.0), snap(r.y as f64 + (r.h as f64 - s.height) / 2.0));
        unsafe {
            image.drawInRect_fromRect_operation_fraction_respectFlipped_hints(NSRect::new(at, s), NSRect::ZERO, NSCompositingOperation::SourceOver, 1.0, true, None);
        }
    }

    pub fn push_clip(&mut self, r: Rect) {
        CGContext::save_g_state(Some(&self.cg));
        CGContext::clip_to_rect(Some(&self.cg), cg(&r));
    }

    pub fn pop_clip(&mut self) {
        CGContext::restore_g_state(Some(&self.cg));
    }
}

// ───────────────────────── 창에 그리기 ─────────────────────────

/// 창 하나의 그리기 대상. 그리기는 뷰의 `drawRect:` 안에서만 한다.
pub struct Surface {
    pub hwnd: Handle,
}

impl Surface {
    pub fn new(hwnd: Handle) -> Surface {
        Surface { hwnd }
    }

    pub fn begin<'a>(&mut self, gfx: &'a mut Gfx, theme: Theme, input: Input) -> Option<Ui<'a>> {
        let (w, h) = crate::win::client_size(self.hwnd)?;
        let ctx = NSGraphicsContext::currentContext()?.CGContext();
        let mut canvas = Canvas { gfx, cg: ctx.retain() };
        canvas.fill(Rect::new(0.0, 0.0, w, h), theme.bg);
        Some(Ui::new(canvas, theme, w, h, input))
    }

    pub fn end(&mut self, ui: Ui) -> Frame {
        ui.finish().1
    }
}

/// 화면에 띄우지 않고 그린다. `w`×`h` 포인트를 `scale` 배의 화소로.
#[allow(clippy::too_many_arguments)]
fn bitmap(gfx: &mut Gfx, w: i32, h: i32, scale: i32, theme: Theme, clear: Color, input: Input, draw: impl FnOnce(&mut Ui)) -> Option<(CFRetained<CGContext>, Vec<u8>)> {
    let (pw, ph) = ((w * scale) as usize, (h * scale) as usize);
    let mut px = vec![0u8; pw * ph * 4];
    let space = CGColorSpace::with_name(Some(unsafe { kCGColorSpaceSRGB }))?;
    // 메모리의 차례가 B, G, R, A 다.
    let info = CGImageAlphaInfo::PremultipliedFirst.0 | CGImageByteOrderInfo::Order32Little.0;
    let ctx = unsafe { CGBitmapContextCreate(px.as_mut_ptr().cast(), pw, ph, 8, pw * 4, Some(&space), info) }?;
    CGContext::translate_ctm(Some(&ctx), 0.0, ph as f64);
    CGContext::scale_ctm(Some(&ctx), scale as f64, -scale as f64);
    let before = NSGraphicsContext::currentContext();
    NSGraphicsContext::setCurrentContext(Some(&NSGraphicsContext::graphicsContextWithCGContext_flipped(&ctx, true)));
    let mut canvas = Canvas { gfx, cg: ctx.clone() };
    canvas.fill(Rect::new(0.0, 0.0, w as f32, h as f32), clear);
    let mut ui = Ui::new(canvas, theme, w as f32, h as f32, input);
    draw(&mut ui);
    ui.finish();
    NSGraphicsContext::setCurrentContext(before.as_deref());
    CGContext::flush(Some(&ctx));
    Some((ctx, px))
}

/// 작은 그림을 그려 메뉴 막대에 쓸 이미지로 만든다. `size` 포인트를 레티나(2배)로 그린다.
pub fn make_image(gfx: &mut Gfx, size: i32, theme: Theme, draw: impl FnOnce(&mut Ui)) -> Option<Retained<NSImage>> {
    let (ctx, _px) = bitmap(gfx, size, size, 2, theme, Color::CLEAR, Input::default(), draw)?;
    let image = CGBitmapContextCreateImage(Some(&ctx))?;
    Some(NSImage::initWithCGImage_size(NSImage::alloc(), &image, NSSize::new(size as f64, size as f64)))
}

/// 화면에 띄우지 않고 그려 BGRA 화소(premultiplied, 위에서부터)로 돌려준다.
#[cfg(debug_assertions)]
pub fn render(gfx: &mut Gfx, w: i32, h: i32, theme: Theme, clear: Color, input: Input, draw: impl FnOnce(&mut Ui)) -> Option<Vec<u8>> {
    bitmap(gfx, w, h, 1, theme, clear, input, draw).map(|(_, px)| px)
}
