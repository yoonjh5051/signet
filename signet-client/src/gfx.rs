//! 화면 그리기. 운영체제의 2D 그리기(Windows 는 Direct2D·DirectWrite, macOS 는 Quartz·CoreText) 위에 얹은 작은 도구 모음이다.
//!
//! 매 프레임 화면 전체를 다시 그리면서, 누를 수 있는 영역(`Hit`)과 입력 칸의 자리를 함께 모은다.
//! 도형과 글자는 `backend` 의 `Canvas` 가 그리고, 버튼 같은 프로세스는 여기의 `Ui` 가 그것으로 만든다.

#[cfg(windows)]
#[path = "gfx/d2d.rs"]
mod backend;
#[cfg(target_os = "macos")]
#[path = "gfx/quartz.rs"]
mod backend;

use std::collections::HashMap;

pub use backend::*;

use crate::app::{Action, EditId, ScrollId};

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
    /// GDI 색(0x00BBGGRR). 입력 칸에 쓴다.
    #[cfg(windows)]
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
    #[cfg(windows)]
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

/// 아이콘 글꼴(Segoe Fluent Icons / Segoe MDL2 Assets)의 글리프. macOS 에서는 같은 뜻의 SF Symbols 로 바꿔 그린다.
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

// ───────────────────────── 한 프레임 ─────────────────────────

/// 누를 수 있는 영역.
pub struct Hit {
    pub rect: Rect,
    pub action: Action,
}

/// 굴릴 수 있는 영역.
#[derive(Clone, Copy)]
pub struct ScrollArea {
    pub id: ScrollId,
    pub rect: Rect,
    pub content: f32,
}

/// 스크롤 막대를 잡을 수 있는 폭. 막대는 가늘게 그리지만 이만큼 넓게 잡힌다.
const SCROLLBAR_W: f32 = 14.0;

impl ScrollArea {
    /// 가장 아래로 굴렸을 때의 위치. 내용이 다 보이면 0.
    pub fn max(&self) -> f32 {
        (self.content - self.rect.h).max(0.0)
    }

    /// 막대의 (위쪽 y, 높이).
    pub fn thumb(&self, off: f32) -> (f32, f32) {
        let r = self.rect;
        let th = (r.h * r.h / self.content.max(1.0)).max(28.0).min(r.h);
        let frac = if self.max() > 0.0 { off.clamp(0.0, self.max()) / self.max() } else { 0.0 };
        (r.y + (r.h - th) * frac, th)
    }

    /// 막대의 위쪽 끝이 `y` 에 오게 하는 위치.
    pub fn offset_at(&self, y: f32) -> f32 {
        let room = self.rect.h - self.thumb(0.0).1;
        if room <= 0.0 {
            return 0.0;
        }
        ((y - self.rect.y) / room).clamp(0.0, 1.0) * self.max()
    }
}

/// 프레임을 그리는 데 필요한 입력.
#[derive(Clone, Default)]
pub struct Input {
    pub mouse: Option<(f32, f32)>,
    pub down: bool,
    pub scroll: HashMap<ScrollId, f32>,
    /// 막대를 잡고 끄는 중인 영역.
    pub scroll_drag: Option<ScrollId>,
}

/// 한 프레임을 그리며 모은 것.
pub struct Frame {
    pub hits: Vec<Hit>,
    pub scrolls: Vec<ScrollArea>,
    /// 입력 칸을 둘 자리.
    pub edits: Vec<(EditId, Rect)>,
}

pub struct Ui<'a> {
    canvas: Canvas<'a>,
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
    fn new(canvas: Canvas<'a>, t: Theme, w: f32, h: f32, input: Input) -> Ui<'a> {
        Ui { canvas, t, w, h, input, clips: Vec::new(), hits: Vec::new(), scrolls: Vec::new(), edits: Vec::new() }
    }

    /// 프레임을 마친다: 남은 자르기를 풀고, 모은 것을 돌려준다.
    fn finish(self) -> (Canvas<'a>, Frame) {
        let Ui { mut canvas, clips, hits, scrolls, edits, .. } = self;
        clips.iter().for_each(|_| canvas.pop_clip());
        (canvas, Frame { hits, scrolls, edits })
    }

    pub fn fill(&mut self, r: Rect, c: Color) {
        self.canvas.fill(r, c);
    }

    pub fn fill_round(&mut self, r: Rect, radius: f32, c: Color) {
        self.canvas.fill_round(r, radius, c);
    }

    pub fn stroke_round(&mut self, r: Rect, radius: f32, c: Color, width: f32) {
        // 선이 픽셀 경계에 걸치지 않게 반 픽셀 안쪽으로 그린다.
        self.canvas.stroke_round(r.inset(width / 2.0), radius, c, width);
    }

    pub fn hline(&mut self, x: f32, y: f32, w: f32, c: Color) {
        self.fill(Rect::new(x, y, w, 1.0), c);
    }

    pub fn vline(&mut self, x: f32, y: f32, h: f32, c: Color) {
        self.fill(Rect::new(x, y, 1.0, h), c);
    }

    pub fn circle(&mut self, cx: f32, cy: f32, r: f32, c: Color) {
        self.canvas.circle(cx, cy, r, c);
    }

    pub fn ring(&mut self, cx: f32, cy: f32, r: f32, width: f32, c: Color) {
        self.canvas.ring(cx, cy, r, width, c);
    }

    // ── 글자 ──

    /// 한 줄. 넘치면 말줄임표로 자르고, 세로로는 가운데에 둔다.
    pub fn text(&mut self, r: Rect, s: &str, f: Font, c: Color) {
        self.text_aligned(r, s, f, c, Align::Left);
    }

    pub fn text_aligned(&mut self, r: Rect, s: &str, f: Font, c: Color, align: Align) {
        if !s.is_empty() && r.w > 0.0 {
            self.canvas.text_aligned(r, s, f, c, align);
        }
    }

    /// 한 줄로 그렸을 때의 너비.
    pub fn measure(&mut self, s: &str, f: Font) -> f32 {
        self.canvas.measure(s, f)
    }

    /// 여러 줄로 감싸 그렸을 때의 높이.
    pub fn wrap_height(&mut self, s: &str, f: Font, w: f32) -> f32 {
        self.canvas.wrap_height(s, f, w)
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
        self.canvas.text_wrap_aligned(x, y, w, s, f, c, align)
    }

    pub fn icon(&mut self, r: Rect, g: char, size: f32, c: Color) {
        self.canvas.icon(r, g, size, c);
    }

    // ── 자르기, 누르기 ──

    pub fn clip(&mut self, r: Rect) {
        let r = self.visible(r);
        self.canvas.push_clip(r);
        self.clips.push(r);
    }

    pub fn unclip(&mut self) {
        if self.clips.pop().is_some() {
            self.canvas.pop_clip();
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
    /// 실제 컨트롤은 그리기 영역에 잘리지 않으므로, 스크롤하다가 다 보이지 않게 된 칸은 숨긴다.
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
        let area = ScrollArea { id, rect: r, content };
        if content > r.h + 0.5 {
            let (ty, th) = area.thumb(self.scroll_offset(id));
            let bar = Rect::new(r.right() - SCROLLBAR_W, r.y, SCROLLBAR_W, r.h);
            // 마우스를 올리면 굵어져서 잡을 수 있는 것임을 알린다.
            let on = self.input.scroll_drag == Some(id) || (self.input.scroll_drag.is_none() && self.hover(bar));
            let (w, alpha) = if on { (8.0, 0.8) } else { (4.0, 0.45) };
            self.fill_round(Rect::new(r.right() - 3.0 - w, ty + 2.0, w, th - 4.0), w / 2.0, self.t.text3.alpha(alpha));
            // 내용보다 나중에 등록해서 막대가 먼저 잡히게 한다.
            self.hit(bar, Action::ScrollBar(id));
        }
        self.scrolls.push(area);
    }

    // ── 프로세스 ──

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

    /// 글자 길이에 맞춘 버튼. 차지한 너비를 돌려준다.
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

    /// 창 오른쪽 위의 버튼 (최소화·최대화·닫기). 닫기는 올려놓으면 빨갛게 된다.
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

// ───────────────────────── 미리 보기 ─────────────────────────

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
    let px = render(gfx, w, h, theme, clear, input, draw).ok_or_else(|| std::io::Error::other("그리지 못했습니다"))?;
    let mut data = format!("{w} {h}\n").into_bytes();
    data.extend_from_slice(&px);
    std::fs::write(path, data)
}
