//! 화면 그리기. Direct2D·DirectWrite 위에 얹은 작은 도구 모음이다.
//!
//! 매 프레임 화면 전체를 다시 그리면서, 누를 수 있는 영역(`Hit`)과 입력 칸의 자리를 함께 모은다.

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

use crate::app::{Action, EditId, ScrollId};
use signet::util::wide;

// ───────────────────────── 기본 도형 ─────────────────────────

#[derive(Clone, Copy, PartialEq, Debug, Default)]
pub struct Rect {
    pub x: f32,
    pub y: f32,
    pub w: f32,
    pub h: f32,
}

impl Rect {
    pub const fn new(x: f32, y: f32, w: f32, h: f32) -> Rect {
        Rect { x, y, w, h }
    }
    pub fn right(&self) -> f32 {
        self.x + self.w
    }
    pub fn bottom(&self) -> f32 {
        self.y + self.h
    }
    pub fn contains(&self, p: (f32, f32)) -> bool {
        p.0 >= self.x && p.0 < self.right() && p.1 >= self.y && p.1 < self.bottom()
    }
    pub fn inset(&self, d: f32) -> Rect {
        Rect::new(self.x + d, self.y + d, (self.w - 2.0 * d).max(0.0), (self.h - 2.0 * d).max(0.0))
    }
    pub fn intersect(&self, o: &Rect) -> Rect {
        let x = self.x.max(o.x);
        let y = self.y.max(o.y);
        let r = self.right().min(o.right());
        let b = self.bottom().min(o.bottom());
        Rect::new(x, y, (r - x).max(0.0), (b - y).max(0.0))
    }
    fn d2d(&self) -> D2D_RECT_F {
        D2D_RECT_F { left: self.x, top: self.y, right: self.right(), bottom: self.bottom() }
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Color(pub f32, pub f32, pub f32, pub f32);

pub const fn rgb(hex: u32) -> Color {
    Color(((hex >> 16) & 0xFF) as f32 / 255.0, ((hex >> 8) & 0xFF) as f32 / 255.0, (hex & 0xFF) as f32 / 255.0, 1.0)
}

impl Color {
    pub const fn alpha(self, a: f32) -> Color {
        Color(self.0, self.1, self.2, a)
    }
    pub const WHITE: Color = rgb(0xFFFFFF);
    pub const CLEAR: Color = Color(0.0, 0.0, 0.0, 0.0);
    fn d2d(self) -> D2D1_COLOR_F {
        D2D1_COLOR_F { r: self.0, g: self.1, b: self.2, a: self.3 }
    }
    /// GDI 색(0x00BBGGRR). 입력 칸에 쓴다.
    pub fn colorref(self) -> u32 {
        let c = |v: f32| (v * 255.0).round() as u32;
        c(self.0) | (c(self.1) << 8) | (c(self.2) << 16)
    }
}

// ───────────────────────── 색 ─────────────────────────

/// 앱 로고의 파랑. 어두운 테마에서는 바탕에 맞게 조금 어둡게 쓴다.
pub const BRAND: u32 = 0x1668E3;
pub const BRAND_DARK: u32 = 0x1352BE;

#[derive(Clone, Copy)]
pub struct Theme {
    pub dark: bool,
    /// 오른쪽 상세 영역.
    pub bg: Color,
    /// 왼쪽 메뉴 영역.
    pub sidebar: Color,
    pub card: Color,
    pub border: Color,
    pub hover: Color,
    pub text: Color,
    pub text2: Color,
    pub text3: Color,
    pub accent: Color,
    pub accent_soft: Color,
    /// 목록에서 고른 줄의 바탕. 위에 흰 글자가 올라간다. 어두운 테마에서는 accent 보다 가라앉힌다.
    pub select: Color,
    /// 앱 로고의 바탕. 어두운 테마에서는 조금 어두운 파랑이다 (`BRAND`, `BRAND_DARK`).
    pub brand: Color,
    pub ok: Color,
    pub ok_soft: Color,
    pub warn: Color,
    pub warn_soft: Color,
    pub danger: Color,
    pub danger_soft: Color,
    pub field: Color,
    pub field_border: Color,
    pub neutral_soft: Color,
}

impl Theme {
    pub fn light() -> Theme {
        Theme {
            dark: false,
            bg: rgb(0xFFFFFF),
            sidebar: rgb(0xF3F5F8),
            card: rgb(0xFFFFFF),
            border: rgb(0xE2E6EC),
            hover: rgb(0xEBEEF3),
            text: rgb(0x1A1D23),
            text2: rgb(0x566070),
            text3: rgb(0x8A93A2),
            accent: rgb(0x1668E3),
            accent_soft: rgb(0xE6F0FE),
            select: rgb(0x1668E3),
            brand: rgb(BRAND),
            ok: rgb(0x16824A),
            ok_soft: rgb(0xE2F5EA),
            warn: rgb(0xB06200),
            warn_soft: rgb(0xFDF0D9),
            danger: rgb(0xCF342B),
            danger_soft: rgb(0xFDE8E6),
            field: rgb(0xFFFFFF),
            field_border: rgb(0xC9CFD8),
            neutral_soft: rgb(0xEDF0F4),
        }
    }
    pub fn dark() -> Theme {
        Theme {
            dark: true,
            bg: rgb(0x1C1E23),
            sidebar: rgb(0x15171B),
            card: rgb(0x23262C),
            border: rgb(0x31353D),
            hover: rgb(0x2A2E36),
            text: rgb(0xEDEFF2),
            text2: rgb(0xA9B0BC),
            text3: rgb(0x7B8391),
            accent: rgb(0x4A93FF),
            accent_soft: rgb(0x1B2D4B),
            select: rgb(0x2B4C82),
            brand: rgb(BRAND_DARK),
            ok: rgb(0x40C980),
            ok_soft: rgb(0x173224),
            warn: rgb(0xF0AA3C),
            warn_soft: rgb(0x392B12),
            danger: rgb(0xFF6F66),
            danger_soft: rgb(0x3D1D1B),
            field: rgb(0x15171B),
            field_border: rgb(0x3B404A),
            neutral_soft: rgb(0x2A2E36),
        }
    }
}

/// 상태를 나타내는 색조.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Tone {
    Neutral,
    Accent,
    Ok,
    Warn,
    Danger,
}

// ───────────────────────── 글꼴 ─────────────────────────

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub enum Family {
    Ui,
    Mono,
    Icon,
}

#[derive(Clone, Copy)]
pub struct Font {
    pub size: f32,
    pub weight: u16,
    pub family: Family,
}

pub const fn font(size: f32) -> Font {
    Font { size, weight: 400, family: Family::Ui }
}

impl Font {
    pub const fn semibold(self) -> Font {
        Font { weight: 600, ..self }
    }
    pub const fn bold(self) -> Font {
        Font { weight: 700, ..self }
    }
    pub const fn mono(self) -> Font {
        Font { family: Family::Mono, ..self }
    }
}

#[derive(Clone, Copy, PartialEq)]
pub enum Align {
    Left,
    Center,
    Right,
}

/// 아이콘 글꼴(Segoe Fluent Icons / Segoe MDL2 Assets)의 글리프.
pub mod glyph {
    pub const LOCK: char = '\u{E72E}';
    pub const UNLOCK: char = '\u{E785}';
    pub const SETTINGS: char = '\u{E713}';
    pub const KEY: char = '\u{E8D7}';
    pub const CHECK: char = '\u{E73E}';
    pub const WARNING: char = '\u{E7BA}';
    pub const ERROR: char = '\u{EA39}';
    pub const INFO: char = '\u{E946}';
    pub const HISTORY: char = '\u{E81C}';
    pub const BELL: char = '\u{EA8F}';
    pub const REFRESH: char = '\u{E72C}';
    pub const HOME: char = '\u{E80F}';
    pub const FINGERPRINT: char = '\u{E928}';
    pub const PACKAGE: char = '\u{E7B8}';
    pub const FORWARD: char = '\u{E72A}';
    pub const BACK: char = '\u{E72B}';
    pub const ADD: char = '\u{E710}';
    pub const WIN_MIN: char = '\u{E921}';
    pub const WIN_MAX: char = '\u{E922}';
    pub const WIN_RESTORE: char = '\u{E923}';
    pub const WIN_CLOSE: char = '\u{E8BB}';
    pub const TAG: char = '\u{E8EC}';
    pub const COMPLETED: char = '\u{E930}';
    pub const SIGN: char = '\u{E70F}';
    pub const ADMIN: char = '\u{E7EF}';
    pub const SHIELD: char = '\u{EA18}';
    pub const GLOBE: char = '\u{E774}';
    pub const PEOPLE: char = '\u{E716}';
    pub const CHEVRON_DOWN: char = '\u{E70D}';
    pub const CHEVRON_UP: char = '\u{E70E}';
}

// ───────────────────────── 공용 자원 ─────────────────────────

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

// ───────────────────────── 한 프레임 ─────────────────────────

/// 누를 수 있는 영역.
pub struct Hit {
    pub rect: Rect,
    pub action: Action,
}

/// 휠로 굴릴 수 있는 영역.
pub struct ScrollArea {
    pub id: ScrollId,
    pub rect: Rect,
    pub content: f32,
}

/// 프레임을 그리는 데 필요한 입력.
#[derive(Clone, Default)]
pub struct Input {
    pub mouse: Option<(f32, f32)>,
    pub down: bool,
    pub scroll: HashMap<ScrollId, f32>,
}

pub struct Ui<'a> {
    gfx: &'a mut Gfx,
    rt: ID2D1RenderTarget,
    brush: ID2D1SolidColorBrush,
    pub t: Theme,
    pub w: f32,
    pub h: f32,
    pub input: Input,
    clips: Vec<Rect>,
    pub hits: Vec<Hit>,
    pub scrolls: Vec<ScrollArea>,
    pub edits: Vec<(EditId, Rect)>,
}

#[derive(Clone, Copy, PartialEq)]
pub enum Btn {
    Primary,
    Secondary,
}

impl<'a> Ui<'a> {
    fn new(gfx: &'a mut Gfx, rt: ID2D1RenderTarget, t: Theme, w: f32, h: f32, input: Input) -> Option<Ui<'a>> {
        let brush = unsafe { rt.CreateSolidColorBrush(&Color::WHITE.d2d(), None).ok()? };
        Some(Ui { gfx, rt, brush, t, w, h, input, clips: Vec::new(), hits: Vec::new(), scrolls: Vec::new(), edits: Vec::new() })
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

    pub fn stroke_round(&mut self, r: Rect, radius: f32, c: Color, width: f32) {
        self.set(c);
        // 선이 픽셀 경계에 걸치지 않게 반 픽셀 안쪽으로 그린다.
        let rr = D2D1_ROUNDED_RECT { rect: r.inset(width / 2.0).d2d(), radiusX: radius, radiusY: radius };
        unsafe { self.rt.DrawRoundedRectangle(&rr, &self.brush, width, None) };
    }

    pub fn hline(&mut self, x: f32, y: f32, w: f32, c: Color) {
        self.fill(Rect::new(x, y, w, 1.0), c);
    }

    pub fn vline(&mut self, x: f32, y: f32, h: f32, c: Color) {
        self.fill(Rect::new(x, y, 1.0, h), c);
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

    // ── 글자 ──

    fn layout(&mut self, s: &str, f: Font, wrap: bool, w: f32, h: f32) -> Option<IDWriteTextLayout> {
        let fmt = self.gfx.format(f, wrap)?;
        let text: Vec<u16> = s.encode_utf16().collect();
        unsafe { self.gfx.dw.CreateTextLayout(&text, &fmt, w.max(0.0), h.max(0.0)).ok() }
    }

    /// 한 줄. 넘치면 말줄임표로 자르고, 세로로는 가운데에 둔다.
    pub fn text(&mut self, r: Rect, s: &str, f: Font, c: Color) {
        self.text_aligned(r, s, f, c, Align::Left);
    }

    pub fn text_aligned(&mut self, r: Rect, s: &str, f: Font, c: Color, align: Align) {
        if s.is_empty() || r.w <= 0.0 {
            return;
        }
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

    /// 한 줄로 그렸을 때의 너비.
    pub fn measure(&mut self, s: &str, f: Font) -> f32 {
        let Some(l) = self.layout(s, f, false, 4000.0, 100.0) else { return 0.0 };
        let mut m = DWRITE_TEXT_METRICS::default();
        unsafe {
            let _ = l.GetMetrics(&mut m);
        }
        m.widthIncludingTrailingWhitespace.ceil()
    }

    /// 여러 줄로 감싸 그렸을 때의 높이.
    pub fn wrap_height(&mut self, s: &str, f: Font, w: f32) -> f32 {
        let Some(l) = self.layout(s, f, true, w, 4000.0) else { return 0.0 };
        let mut m = DWRITE_TEXT_METRICS::default();
        unsafe {
            let _ = l.GetMetrics(&mut m);
        }
        m.height.ceil()
    }

    /// 여러 줄로 감싸 그린다. 그린 높이를 돌려준다.
    pub fn text_wrap(&mut self, x: f32, y: f32, w: f32, s: &str, f: Font, c: Color) -> f32 {
        self.text_wrap_aligned(x, y, w, s, f, c, Align::Left)
    }

    #[allow(clippy::too_many_arguments)] // 그리기 함수: 위치·크기·내용·모양을 한 줄에 받는다
    pub fn text_wrap_aligned(&mut self, x: f32, y: f32, w: f32, s: &str, f: Font, c: Color, align: Align) -> f32 {
        if s.is_empty() || w <= 0.0 {
            return 0.0;
        }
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

    // ── 자르기, 누르기 ──

    pub fn clip(&mut self, r: Rect) {
        let r = match self.clips.last() {
            Some(c) => r.intersect(c),
            None => r,
        };
        unsafe { self.rt.PushAxisAlignedClip(&r.d2d(), D2D1_ANTIALIAS_MODE_ALIASED) };
        self.clips.push(r);
    }

    pub fn unclip(&mut self) {
        if self.clips.pop().is_some() {
            unsafe { self.rt.PopAxisAlignedClip() };
        }
    }

    fn visible(&self, r: Rect) -> Rect {
        match self.clips.last() {
            Some(c) => r.intersect(c),
            None => r,
        }
    }

    /// 마우스가 이 영역 위에 있는지.
    pub fn hover(&self, r: Rect) -> bool {
        self.input.mouse.is_some_and(|m| self.visible(r).contains(m))
    }

    pub fn hit(&mut self, r: Rect, action: Action) {
        let v = self.visible(r);
        if v.w > 0.0 && v.h > 0.0 {
            self.hits.push(Hit { rect: v, action });
        }
    }

    /// 입력 칸을 이 자리에 둔다 (실제 컨트롤은 프레임이 끝난 뒤 옮긴다).
    /// 실제 컨트롤은 그리기 영역에 잘리지 않으므로, 굴리다가 다 보이지 않게 된 칸은 숨긴다.
    pub fn edit(&mut self, id: EditId, r: Rect) {
        let v = self.visible(r);
        if v.w + 0.5 < r.w || v.h + 0.5 < r.h {
            return;
        }
        self.edits.push((id, r));
    }

    pub fn scroll_offset(&self, id: ScrollId) -> f32 {
        self.input.scroll.get(&id).copied().unwrap_or(0.0)
    }

    /// 굴릴 수 있는 영역을 연다. 내용은 돌려받은 만큼 위로 올려 그린다.
    pub fn scroll_begin(&mut self, id: ScrollId, r: Rect) -> f32 {
        self.clip(r);
        self.scroll_offset(id)
    }

    pub fn scroll_end(&mut self, id: ScrollId, r: Rect, content: f32) {
        self.unclip();
        if content > r.h + 0.5 {
            let off = self.scroll_offset(id).clamp(0.0, content - r.h);
            let th = (r.h * r.h / content).max(28.0);
            let ty = r.y + (r.h - th) * off / (content - r.h);
            self.fill_round(Rect::new(r.right() - 7.0, ty + 2.0, 4.0, th - 4.0), 2.0, self.t.text3.alpha(0.45));
        }
        self.scrolls.push(ScrollArea { id, rect: r, content });
    }

    // ── 부품 ──

    pub fn tone(&self, tone: Tone) -> (Color, Color) {
        let t = &self.t;
        match tone {
            Tone::Neutral => (t.text2, t.neutral_soft),
            Tone::Accent => (t.accent, t.accent_soft),
            Tone::Ok => (t.ok, t.ok_soft),
            Tone::Warn => (t.warn, t.warn_soft),
            Tone::Danger => (t.danger, t.danger_soft),
        }
    }

    pub fn button(&mut self, r: Rect, label: &str, kind: Btn, action: Action, enabled: bool) {
        let hover = enabled && self.hover(r);
        let down = hover && self.input.down;
        let t = self.t;
        let (bg, fg, border) = match kind {
            Btn::Primary => (t.accent, Color::WHITE, None),
            Btn::Secondary => (t.card, t.text, Some(t.field_border)),
        };
        let filled = kind == Btn::Primary;
        self.fill_round(r, 7.0, bg);
        if let Some(b) = border {
            self.stroke_round(r, 7.0, b, 1.0);
        }
        if hover {
            let overlay = if filled { Color::WHITE.alpha(if down { 0.05 } else { 0.14 }) } else { t.text.alpha(if down { 0.10 } else { 0.055 }) };
            self.fill_round(r, 7.0, overlay);
        }
        let fg = if enabled { fg } else { fg.alpha(0.45) };
        if !enabled && filled {
            self.fill_round(r, 7.0, t.bg.alpha(0.5));
        }
        self.text_aligned(r, label, font(13.0).semibold(), fg, Align::Center);
        if enabled {
            self.hit(r, action);
        }
    }

    /// 글자 길이에 맞춘 단추. 차지한 너비를 돌려준다.
    pub fn button_auto(&mut self, x: f32, y: f32, label: &str, kind: Btn, action: Action, enabled: bool) -> f32 {
        let w = self.measure(label, font(13.0).semibold()) + 28.0;
        self.button(Rect::new(x, y, w, 32.0), label, kind, action, enabled);
        w
    }

    pub fn icon_button(&mut self, r: Rect, g: char, action: Action) {
        let hover = self.hover(r);
        if hover {
            let a = if self.input.down { 0.12 } else { 0.07 };
            self.fill_round(r, 6.0, self.t.text.alpha(a));
        }
        let c = if hover { self.t.text } else { self.t.text2 };
        self.icon(r, g, 15.0, c);
        self.hit(r, action);
    }

    /// 창 오른쪽 위의 단추 (최소화·최대화·닫기). 닫기는 올려놓으면 빨갛게 된다.
    pub fn caption_button(&mut self, r: Rect, g: char, action: Action, close: bool) {
        let hover = self.hover(r);
        let mut fg = self.t.text2;
        if hover {
            if close {
                self.fill(r, rgb(if self.input.down { 0xA3271B } else { 0xC42B1C }));
                fg = Color::WHITE;
            } else {
                self.fill(r, self.t.text.alpha(if self.input.down { 0.12 } else { 0.07 }));
                fg = self.t.text;
            }
        }
        self.icon(r, g, 10.0, fg);
        self.hit(r, action);
    }

    /// 켜고 끄는 스위치 (40×22).
    pub fn toggle(&mut self, x: f32, y: f32, on: bool, action: Action) {
        let r = Rect::new(x, y, 40.0, 22.0);
        let bg = if on { self.t.accent } else { self.t.field_border };
        self.fill_round(r, 11.0, bg);
        if self.hover(r) {
            self.fill_round(r, 11.0, Color::WHITE.alpha(0.12));
        }
        let cx = if on { r.right() - 11.0 } else { r.x + 11.0 };
        self.circle(cx, r.y + 11.0, 8.0, Color::WHITE);
        self.hit(r, action);
    }

    /// 가로 막대 그래프 한 줄. `frac` 은 0~1 이고, 0 보다 크면 작아도 점 하나는 보이게 한다.
    pub fn bar(&mut self, r: Rect, frac: f32, c: Color) {
        let track = self.t.border;
        self.fill_round(r, r.h / 2.0, track);
        let frac = if frac.is_finite() { frac.clamp(0.0, 1.0) } else { 0.0 };
        if frac > 0.0 {
            self.fill_round(Rect::new(r.x, r.y, (r.w * frac).max(r.h).min(r.w), r.h), r.h / 2.0, c);
        }
    }

    /// 상태 알약. 차지한 너비를 돌려준다.
    pub fn pill(&mut self, x: f32, y: f32, label: &str, tone: Tone) -> f32 {
        let f = font(11.5).semibold();
        let w = self.measure(label, f) + 16.0;
        let (fg, bg) = self.tone(tone);
        let r = Rect::new(x, y, w, 20.0);
        self.fill_round(r, 10.0, bg);
        self.text_aligned(r, label, f, fg, Align::Center);
        w
    }

    /// 색 바탕 위에 아이콘을 올린 둥근 사각형 (목록의 항목 아이콘).
    pub fn icon_tile(&mut self, r: Rect, g: char, tone: Tone) {
        let (fg, bg) = self.tone(tone);
        self.fill_round(r, r.w * 0.26, bg);
        self.icon(r, g, r.w * 0.48, fg);
    }

    /// 입력 칸의 테두리를 그리고, 그 안에 실제 입력 컨트롤을 둔다.
    pub fn field(&mut self, r: Rect, id: EditId, error: bool) {
        self.fill_round(r, 7.0, self.t.field);
        let border = if error { self.t.danger } else { self.t.field_border };
        self.stroke_round(r, 7.0, border, 1.0);
        self.edit(id, Rect::new(r.x + 11.0, r.y + (r.h - 20.0) / 2.0, r.w - 22.0, 20.0));
    }

    /// 앱의 표식: 둥근 사각형 안의 열쇠 (왼쪽에 고리 머리, 오른쪽 몸통 끝에 이 두 개).
    /// 트레이의 16px 아이콘에서도 알아보게 선 굵기를 1.5px 아래로 내리지 않는다.
    pub fn mark(&mut self, r: Rect, bg: Color) {
        self.fill_round(r, r.w * 0.27, bg);
        let u = r.w;
        let (x, cy) = (r.x, r.y + r.h / 2.0);
        let t = (u * 0.09).max(1.5);
        let w = Color::WHITE;
        // 머리
        self.ring(x + u * 0.33, cy, u * 0.125, t, w);
        // 몸통
        self.fill(Rect::new(x + u * 0.44, cy - t / 2.0, u * 0.36, t), w);
        // 이: 몸통 끝과 그 앞
        self.fill(Rect::new(x + u * 0.80 - t, cy, t, u * 0.14), w);
        self.fill(Rect::new(x + u * 0.80 - t * 2.0 - u * 0.04, cy, t, u * 0.10), w);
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
            Ui::new(gfx, base, theme, px.0 as f32 / s, px.1 as f32 / s, input)
        }
    }

    /// 프레임을 끝낸다. 그리기 대상이 사라졌으면(그래픽 장치 변경 등) 다음에 다시 만든다.
    pub fn end(&mut self, ui: Ui) -> (Vec<Hit>, Vec<ScrollArea>, Vec<(EditId, Rect)>) {
        let Ui { rt, hits, scrolls, edits, mut clips, .. } = ui;
        unsafe {
            while clips.pop().is_some() {
                rt.PopAxisAlignedClip();
            }
            if rt.EndDraw(None, None).is_err() {
                self.rt = None;
            }
        }
        (hits, scrolls, edits)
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
                    if let Some(mut ui) = Ui::new(gfx, base.clone(), theme, size as f32, size as f32, Input::default()) {
                        draw(&mut ui);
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

/// 개발용: 그린 것을 그림 파일로 남긴다 (`signet --preview <폴더>`, 디버그 빌드에만 있다).
/// 파일은 `너비 높이\n` 다음에 BGRA 화소가 위에서부터 이어진다. 입력 칸(실제 EDIT 컨트롤)은 빈 칸으로 나온다.
#[cfg(debug_assertions)]
pub fn render_raw(gfx: &mut Gfx, w: i32, h: i32, theme: Theme, path: &std::path::Path, draw: impl FnOnce(&mut Ui)) -> std::io::Result<()> {
    render_raw_on(gfx, w, h, theme, theme.bg, path, draw)
}

/// `render_raw` 와 같되 바탕을 `clear` 로 채운다. 투명(알파 0)이면 아이콘 파일을 만들 때 쓴다 (화소는 premultiplied).
#[cfg(debug_assertions)]
pub fn render_raw_on(gfx: &mut Gfx, w: i32, h: i32, theme: Theme, clear: Color, path: &std::path::Path, draw: impl FnOnce(&mut Ui)) -> std::io::Result<()> {
    render_raw_input(gfx, w, h, theme, clear, Input::default(), path, draw)
}

/// `render_raw_on` 과 같되 입력(스크롤 위치 등)을 정해서 그린다. 아래로 내린 화면을 찍을 때 쓴다.
#[cfg(debug_assertions)]
#[allow(clippy::too_many_arguments)]
pub fn render_raw_input(
    gfx: &mut Gfx,
    w: i32,
    h: i32,
    theme: Theme,
    clear: Color,
    input: Input,
    path: &std::path::Path,
    draw: impl FnOnce(&mut Ui),
) -> std::io::Result<()> {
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
        let dib = CreateDIBSection(None, &bmi, DIB_RGB_COLORS, &mut bits, None, 0).map_err(std::io::Error::other)?;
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
        let mut out = Err(std::io::Error::other("그리지 못했습니다"));
        if let Ok(dc) = gfx.d2d.CreateDCRenderTarget(&props) {
            let rc = RECT { left: 0, top: 0, right: w, bottom: h };
            if dc.BindDC(hdc, &rc).is_ok() {
                if let Ok(base) = dc.cast::<ID2D1RenderTarget>() {
                    base.BeginDraw();
                    base.Clear(Some(&clear.d2d()));
                    if let Some(mut ui) = Ui::new(gfx, base.clone(), theme, w as f32, h as f32, input) {
                        draw(&mut ui);
                    }
                    if base.EndDraw(None, None).is_ok() && !bits.is_null() {
                        let px = std::slice::from_raw_parts(bits as *const u8, (w * h * 4) as usize);
                        let mut data = format!("{w} {h}\n").into_bytes();
                        data.extend_from_slice(px);
                        out = std::fs::write(path, data);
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
