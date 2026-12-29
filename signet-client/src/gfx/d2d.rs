//! Windows 의 그리기: Direct2D·DirectWrite.

use std::collections::HashMap;

use windows::core::{Interface, BOOL, PCWSTR};
use windows::Foundation::Numerics::Vector2;
use windows::Win32::Foundation::{HWND, RECT};
use windows::Win32::Graphics::Direct2D::Common::*;
use windows::Win32::Graphics::Direct2D::*;
use windows::Win32::Graphics::DirectWrite::*;
use windows::Win32::Graphics::Dxgi::Common::DXGI_FORMAT_B8G8R8A8_UNORM;
use windows::Win32::Graphics::Gdi::{
    CreateBitmap, CreateCompatibleDC, CreateDIBSection, DeleteDC, DeleteObject, SelectObject, BITMAPINFO, BITMAPINFOHEADER, DIB_RGB_COLORS, HGDIOBJ,
};
use windows::Win32::UI::HiDpi::GetDpiForWindow;
use windows::Win32::UI::WindowsAndMessaging::{CreateIconIndirect, GetClientRect, HICON, ICONINFO};

use super::{Align, Color, Family, Font, Frame, Input, Rect, Theme, Ui};
use signet::util::wide;

impl Rect {
    fn d2d(&self) -> D2D_RECT_F {
        D2D_RECT_F { left: self.x, top: self.y, right: self.right(), bottom: self.bottom() }
    }
}

impl Color {
    fn d2d(self) -> D2D1_COLOR_F {
        D2D1_COLOR_F { r: self.0, g: self.1, b: self.2, a: self.3 }
    }
}

pub struct Gfx {
    pub d2d: ID2D1Factory,
    pub dw: IDWriteFactory,
    formats: HashMap<(u32, u16, Family, bool), IDWriteTextFormat>,
    icon_family: &'static str,
}

impl Gfx {
    pub fn new() -> windows::core::Result<Gfx> {
        unsafe {
            let d2d: ID2D1Factory = D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, None)?;
            let dw: IDWriteFactory = DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED)?;
            // Windows 11 에는 Fluent 아이콘 글꼴이 있고, 없으면 Windows 10 의 MDL2 를 쓴다.
            let mut icon_family = "Segoe MDL2 Assets";
            let mut coll: Option<IDWriteFontCollection> = None;
            if dw.GetSystemFontCollection(&mut coll, false).is_ok() {
                if let Some(c) = coll {
                    let name = wide("Segoe Fluent Icons");
                    let (mut idx, mut exists) = (0u32, BOOL(0));
                    if c.FindFamilyName(PCWSTR(name.as_ptr()), &mut idx, &mut exists).is_ok() && exists.as_bool() {
                        icon_family = "Segoe Fluent Icons";
                    }
                }
            }
            Ok(Gfx { d2d, dw, formats: HashMap::new(), icon_family })
        }
    }

    fn format(&mut self, f: Font, wrap: bool) -> Option<IDWriteTextFormat> {
        let key = ((f.size * 4.0) as u32, f.weight, f.family, wrap);
        if let Some(x) = self.formats.get(&key) {
            return Some(x.clone());
        }
        let family = wide(match f.family {
            Family::Ui => "Segoe UI",
            Family::Mono => "Consolas",
            Family::Icon => self.icon_family,
        });
        let locale = wide("ko-kr");
        unsafe {
            let fmt = self
                .dw
                .CreateTextFormat(
                    PCWSTR(family.as_ptr()),
                    None,
                    DWRITE_FONT_WEIGHT(f.weight as i32),
                    DWRITE_FONT_STYLE_NORMAL,
                    DWRITE_FONT_STRETCH_NORMAL,
                    f.size,
                    PCWSTR(locale.as_ptr()),
                )
                .ok()?;
            if wrap {
                let _ = fmt.SetWordWrapping(DWRITE_WORD_WRAPPING_EMERGENCY_BREAK);
            } else {
                let _ = fmt.SetWordWrapping(DWRITE_WORD_WRAPPING_NO_WRAP);
                if let Ok(sign) = self.dw.CreateEllipsisTrimmingSign(&fmt) {
                    let trim = DWRITE_TRIMMING { granularity: DWRITE_TRIMMING_GRANULARITY_CHARACTER, delimiter: 0, delimiterCount: 0 };
                    let _ = fmt.SetTrimming(&trim, &sign);
                }
            }
            self.formats.insert(key, fmt.clone());
            Some(fmt)
        }
    }
}

/// 그리는 면 하나. 한 프레임 동안만 산다.
pub struct Canvas<'a> {
    gfx: &'a mut Gfx,
    rt: ID2D1RenderTarget,
    brush: ID2D1SolidColorBrush,
}

impl<'a> Canvas<'a> {
    fn new(gfx: &'a mut Gfx, rt: ID2D1RenderTarget) -> Option<Canvas<'a>> {
        let brush = unsafe { rt.CreateSolidColorBrush(&Color::WHITE.d2d(), None).ok()? };
        Some(Canvas { gfx, rt, brush })
    }

    fn set(&self, c: Color) {
        unsafe { self.brush.SetColor(&c.d2d()) };
    }

    pub fn fill(&mut self, r: Rect, c: Color) {
        self.set(c);
        unsafe { self.rt.FillRectangle(&r.d2d(), &self.brush) };
    }

    pub fn fill_round(&mut self, r: Rect, radius: f32, c: Color) {
        self.set(c);
        let rr = D2D1_ROUNDED_RECT { rect: r.d2d(), radiusX: radius, radiusY: radius };
        unsafe { self.rt.FillRoundedRectangle(&rr, &self.brush) };
    }

    /// 선의 가운데가 `r` 의 가장자리를 지난다.
    pub fn stroke_round(&mut self, r: Rect, radius: f32, c: Color, width: f32) {
        self.set(c);
        let rr = D2D1_ROUNDED_RECT { rect: r.d2d(), radiusX: radius, radiusY: radius };
        unsafe { self.rt.DrawRoundedRectangle(&rr, &self.brush, width, None) };
    }

    pub fn circle(&mut self, cx: f32, cy: f32, r: f32, c: Color) {
        self.set(c);
        let e = D2D1_ELLIPSE { point: Vector2 { x: cx, y: cy }, radiusX: r, radiusY: r };
        unsafe { self.rt.FillEllipse(&e, &self.brush) };
    }

    pub fn ring(&mut self, cx: f32, cy: f32, r: f32, width: f32, c: Color) {
        self.set(c);
        let e = D2D1_ELLIPSE { point: Vector2 { x: cx, y: cy }, radiusX: r, radiusY: r };
        unsafe { self.rt.DrawEllipse(&e, &self.brush, width, None) };
    }

    fn layout(&mut self, s: &str, f: Font, wrap: bool, w: f32, h: f32) -> Option<IDWriteTextLayout> {
        let fmt = self.gfx.format(f, wrap)?;
        let text: Vec<u16> = s.encode_utf16().collect();
        unsafe { self.gfx.dw.CreateTextLayout(&text, &fmt, w.max(0.0), h.max(0.0)).ok() }
    }

    pub fn text_aligned(&mut self, r: Rect, s: &str, f: Font, c: Color, align: Align) {
        let Some(l) = self.layout(s, f, false, r.w, r.h) else { return };
        unsafe {
            let _ = l.SetParagraphAlignment(DWRITE_PARAGRAPH_ALIGNMENT_CENTER);
            let _ = l.SetTextAlignment(match align {
                Align::Left => DWRITE_TEXT_ALIGNMENT_LEADING,
                Align::Center => DWRITE_TEXT_ALIGNMENT_CENTER,
                Align::Right => DWRITE_TEXT_ALIGNMENT_TRAILING,
            });
            self.set(c);
            self.rt.DrawTextLayout(Vector2 { x: r.x, y: r.y }, &l, &self.brush, D2D1_DRAW_TEXT_OPTIONS_CLIP);
        }
    }

    pub fn measure(&mut self, s: &str, f: Font) -> f32 {
        let Some(l) = self.layout(s, f, false, 4000.0, 100.0) else { return 0.0 };
        let mut m = DWRITE_TEXT_METRICS::default();
        unsafe {
            let _ = l.GetMetrics(&mut m);
        }
        m.widthIncludingTrailingWhitespace.ceil()
    }

    pub fn wrap_height(&mut self, s: &str, f: Font, w: f32) -> f32 {
        let Some(l) = self.layout(s, f, true, w, 4000.0) else { return 0.0 };
        let mut m = DWRITE_TEXT_METRICS::default();
        unsafe {
            let _ = l.GetMetrics(&mut m);
        }
        m.height.ceil()
    }

    #[allow(clippy::too_many_arguments)] // 그리기 함수: 위치·크기·내용·모양을 한 줄에 받는다
    pub fn text_wrap_aligned(&mut self, x: f32, y: f32, w: f32, s: &str, f: Font, c: Color, align: Align) -> f32 {
        let Some(l) = self.layout(s, f, true, w, 4000.0) else { return 0.0 };
        let mut m = DWRITE_TEXT_METRICS::default();
        unsafe {
            let _ = l.SetTextAlignment(match align {
                Align::Left => DWRITE_TEXT_ALIGNMENT_LEADING,
                Align::Center => DWRITE_TEXT_ALIGNMENT_CENTER,
                Align::Right => DWRITE_TEXT_ALIGNMENT_TRAILING,
            });
            let _ = l.GetMetrics(&mut m);
            self.set(c);
            self.rt.DrawTextLayout(Vector2 { x, y }, &l, &self.brush, D2D1_DRAW_TEXT_OPTIONS_NONE);
        }
        m.height.ceil()
    }

    pub fn icon(&mut self, r: Rect, g: char, size: f32, c: Color) {
        let mut buf = [0u8; 4];
        let s: &str = g.encode_utf8(&mut buf);
        self.text_aligned(r, s, Font { size, weight: 400, family: Family::Icon }, c, Align::Center);
    }

    pub fn push_clip(&mut self, r: Rect) {
        unsafe { self.rt.PushAxisAlignedClip(&r.d2d(), D2D1_ANTIALIAS_MODE_ALIASED) };
    }

    pub fn pop_clip(&mut self) {
        unsafe { self.rt.PopAxisAlignedClip() };
    }
}

// ───────────────────────── 창에 그리기 ─────────────────────────

/// 창 하나의 그리기 대상.
pub struct Surface {
    pub hwnd: HWND,
    rt: Option<ID2D1HwndRenderTarget>,
    px: (u32, u32),
    dpi: f32,
}

impl Surface {
    pub fn new(hwnd: HWND) -> Surface {
        Surface { hwnd, rt: None, px: (0, 0), dpi: 96.0 }
    }

    /// 화면 배율 (1.0 = 96 DPI).
    pub fn scale(&self) -> f32 {
        (unsafe { GetDpiForWindow(self.hwnd) } as f32 / 96.0).max(0.5)
    }

    pub fn begin<'a>(&mut self, gfx: &'a mut Gfx, theme: Theme, input: Input) -> Option<Ui<'a>> {
        let mut rc = RECT::default();
        unsafe { GetClientRect(self.hwnd, &mut rc).ok()? };
        let px = ((rc.right - rc.left).max(1) as u32, (rc.bottom - rc.top).max(1) as u32);
        let dpi = self.scale() * 96.0;
        unsafe {
            if self.rt.is_none() {
                let props = D2D1_RENDER_TARGET_PROPERTIES {
                    r#type: D2D1_RENDER_TARGET_TYPE_DEFAULT,
                    pixelFormat: D2D1_PIXEL_FORMAT { format: DXGI_FORMAT_B8G8R8A8_UNORM, alphaMode: D2D1_ALPHA_MODE_IGNORE },
                    dpiX: dpi,
                    dpiY: dpi,
                    usage: D2D1_RENDER_TARGET_USAGE_NONE,
                    minLevel: D2D1_FEATURE_LEVEL_DEFAULT,
                };
                let hprops = D2D1_HWND_RENDER_TARGET_PROPERTIES {
                    hwnd: self.hwnd,
                    pixelSize: D2D_SIZE_U { width: px.0, height: px.1 },
                    presentOptions: D2D1_PRESENT_OPTIONS_NONE,
                };
                self.rt = gfx.d2d.CreateHwndRenderTarget(&props, &hprops).ok();
                self.px = px;
                self.dpi = dpi;
            }
            let rt = self.rt.as_ref()?;
            if self.px != px {
                let _ = rt.Resize(&D2D_SIZE_U { width: px.0, height: px.1 });
                self.px = px;
            }
            if self.dpi != dpi {
                rt.SetDpi(dpi, dpi);
                self.dpi = dpi;
            }
            let base: ID2D1RenderTarget = rt.cast().ok()?;
            base.BeginDraw();
            base.Clear(Some(&theme.bg.d2d()));
            let s = dpi / 96.0;
            Some(Ui::new(Canvas::new(gfx, base)?, theme, px.0 as f32 / s, px.1 as f32 / s, input))
        }
    }

    /// 프레임을 끝낸다. 그리기 대상이 사라졌으면(그래픽 장치 변경 등) 다음에 다시 만든다.
    pub fn end(&mut self, ui: Ui) -> Frame {
        let (canvas, frame) = ui.finish();
        if unsafe { canvas.rt.EndDraw(None, None) }.is_err() {
            self.rt = None;
        }
        frame
    }
}

/// 작은 그림을 그려 아이콘으로 만든다 (트레이 아이콘, 창 아이콘).
pub fn make_icon(gfx: &mut Gfx, size: i32, theme: Theme, draw: impl FnOnce(&mut Ui)) -> Option<HICON> {
    unsafe {
        let bmi = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: size,
                biHeight: -size,
                biPlanes: 1,
                biBitCount: 32,
                ..Default::default()
            },
            ..Default::default()
        };
        let mut bits: *mut std::ffi::c_void = std::ptr::null_mut();
        let dib = CreateDIBSection(None, &bmi, DIB_RGB_COLORS, &mut bits, None, 0).ok()?;
        let hdc = CreateCompatibleDC(None);
        let old = SelectObject(hdc, HGDIOBJ(dib.0));

        let props = D2D1_RENDER_TARGET_PROPERTIES {
            r#type: D2D1_RENDER_TARGET_TYPE_SOFTWARE,
            pixelFormat: D2D1_PIXEL_FORMAT { format: DXGI_FORMAT_B8G8R8A8_UNORM, alphaMode: D2D1_ALPHA_MODE_PREMULTIPLIED },
            dpiX: 96.0,
            dpiY: 96.0,
            usage: D2D1_RENDER_TARGET_USAGE_NONE,
            minLevel: D2D1_FEATURE_LEVEL_DEFAULT,
        };
        let mut icon = None;
        if let Ok(dc) = gfx.d2d.CreateDCRenderTarget(&props) {
            let rc = RECT { left: 0, top: 0, right: size, bottom: size };
            if dc.BindDC(hdc, &rc).is_ok() {
                if let Ok(base) = dc.cast::<ID2D1RenderTarget>() {
                    base.BeginDraw();
                    base.Clear(Some(&Color::CLEAR.d2d()));
                    if let Some(c) = Canvas::new(gfx, base.clone()) {
                        draw(&mut Ui::new(c, theme, size as f32, size as f32, Input::default()));
                    }
                    let drawn = base.EndDraw(None, None).is_ok();
                    if drawn && !bits.is_null() {
                        // Direct2D 는 알파를 미리 곱해 쓰고, 아이콘은 곱하지 않은 값을 받는다.
                        let px = std::slice::from_raw_parts_mut(bits as *mut u8, (size * size * 4) as usize);
                        for p in px.as_chunks_mut::<4>().0 {
                            let a = p[3] as u32;
                            if a > 0 && a < 255 {
                                for c in &mut p[..3] {
                                    *c = ((*c as u32 * 255 + a / 2) / a).min(255) as u8;
                                }
                            }
                        }
                        let mask = CreateBitmap(size, size, 1, 1, None);
                        let info = ICONINFO { fIcon: true.into(), xHotspot: 0, yHotspot: 0, hbmMask: mask, hbmColor: dib };
                        SelectObject(hdc, old);
                        icon = CreateIconIndirect(&info).ok();
                        let _ = DeleteObject(HGDIOBJ(mask.0));
                    }
                }
            }
        }
        SelectObject(hdc, old);
        let _ = DeleteDC(hdc);
        let _ = DeleteObject(HGDIOBJ(dib.0));
        icon
    }
}

/// 화면에 띄우지 않고 그려 BGRA 화소(premultiplied, 위에서부터)로 돌려준다.
#[cfg(debug_assertions)]
pub fn render(gfx: &mut Gfx, w: i32, h: i32, theme: Theme, clear: Color, input: Input, draw: impl FnOnce(&mut Ui)) -> Option<Vec<u8>> {
    unsafe {
        let bmi = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: w,
                biHeight: -h,
                biPlanes: 1,
                biBitCount: 32,
                ..Default::default()
            },
            ..Default::default()
        };
        let mut bits: *mut std::ffi::c_void = std::ptr::null_mut();
        let dib = CreateDIBSection(None, &bmi, DIB_RGB_COLORS, &mut bits, None, 0).ok()?;
        let hdc = CreateCompatibleDC(None);
        let old = SelectObject(hdc, HGDIOBJ(dib.0));
        let props = D2D1_RENDER_TARGET_PROPERTIES {
            r#type: D2D1_RENDER_TARGET_TYPE_SOFTWARE,
            pixelFormat: D2D1_PIXEL_FORMAT { format: DXGI_FORMAT_B8G8R8A8_UNORM, alphaMode: D2D1_ALPHA_MODE_PREMULTIPLIED },
            dpiX: 96.0,
            dpiY: 96.0,
            usage: D2D1_RENDER_TARGET_USAGE_NONE,
            minLevel: D2D1_FEATURE_LEVEL_DEFAULT,
        };
        let mut out = None;
        if let Ok(dc) = gfx.d2d.CreateDCRenderTarget(&props) {
            let rc = RECT { left: 0, top: 0, right: w, bottom: h };
            if dc.BindDC(hdc, &rc).is_ok() {
                if let Ok(base) = dc.cast::<ID2D1RenderTarget>() {
                    base.BeginDraw();
                    base.Clear(Some(&clear.d2d()));
                    if let Some(c) = Canvas::new(gfx, base.clone()) {
                        draw(&mut Ui::new(c, theme, w as f32, h as f32, input));
                    }
                    if base.EndDraw(None, None).is_ok() && !bits.is_null() {
                        out = Some(std::slice::from_raw_parts(bits as *const u8, (w * h * 4) as usize).to_vec());
                    }
                }
            }
        }
        SelectObject(hdc, old);
        let _ = DeleteDC(hdc);
        let _ = DeleteObject(HGDIOBJ(dib.0));
        out
    }
}
