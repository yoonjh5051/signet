//! 창: 그리기, 입력 칸, 왼쪽 메뉴의 경계, 테마.

use std::collections::HashMap;

use signet::settings;

use crate::gfx::{Gfx, Input, ScrollArea, Theme};
use crate::win;
use crate::{dialogs, views};

use super::{App, EditId, ScrollId, View, WinKind};

impl App {
    // ── 창 ──

    pub fn hwnd(&self, k: WinKind) -> Option<win::Handle> {
        self.wins[k as usize].as_ref().map(|w| w.hwnd)
    }

    pub fn invalidate(&self, k: WinKind) {
        if let Some(h) = self.hwnd(k) {
            win::invalidate(h);
        }
    }

    pub fn paint(&mut self, k: WinKind, gfx: &mut Gfx) {
        let Some(mut w) = self.wins[k as usize].take() else { return };
        let input = Input { mouse: w.mouse, down: w.down, scroll: if k == WinKind::Main { self.scroll.clone() } else { HashMap::new() }, scroll_drag: self.scroll_drag.map(|(id, _)| id) };
        let mut again = false;
        let zoomed = win::is_zoomed(w.hwnd);
        if let Some(mut ui) = w.surface.begin(gfx, self.theme, input) {
            match k {
                WinKind::Main if self.onboard.is_some() => dialogs::onboard(&mut ui, self),
                WinKind::Main if self.stack_dlg.is_some() => dialogs::stack(&mut ui, self),
                WinKind::Main => views::main(&mut ui, self),
                WinKind::Prompt => dialogs::prompt(&mut ui, self),
                WinKind::Alert => dialogs::alert(&mut ui, self),
            }
            // macOS 는 창에 단추가 달려 있다.
            if k == WinKind::Main && cfg!(windows) {
                views::caption_buttons(&mut ui, zoomed);
            }
            let frame = w.surface.end(ui);
            w.hits = frame.hits;
            w.scrolls = frame.scrolls;
            w.place_edits(&frame.edits);
            for s in &w.scrolls {
                let max = (s.content - s.rect.h).max(0.0);
                if let Some(o) = self.scroll.get_mut(&s.id) {
                    if *o > max {
                        *o = max;
                        again = true;
                    }
                }
            }
        }
        let hwnd = w.hwnd;
        self.wins[k as usize] = Some(w);
        if again {
            win::invalidate(hwnd);
        }
    }

    /// 이 자리를 잡고 끌면 창이 움직이는가 (제목 표시줄 노릇을 하는 자리). 단추 같은 것이 있는 자리는 부르는 쪽에서 먼저 걸러 낸다.
    pub fn is_caption(&self, k: WinKind, p: (f32, f32)) -> bool {
        match k {
            WinKind::Main => {
                let in_sidebar_head = self.onboard.is_none() && self.stack_dlg.is_none() && p.1 < views::SIDEBAR_HEAD_H && p.0 < settings::clamp_sidebar(self.settings.sidebar_width);
                p.1 < views::CAPTION_H || in_sidebar_head
            }
            // 암호 창은 작아서 바탕 어디든 잡을 수 있게 한다.
            WinKind::Prompt => true,
            WinKind::Alert => false,
        }
    }

    pub(crate) fn edit_text(&self, k: WinKind, id: EditId) -> String {
        self.wins[k as usize].as_ref().map(|w| w.edit_text(id)).unwrap_or_default()
    }

    pub(crate) fn set_edit(&self, k: WinKind, id: EditId, s: &str) {
        if let Some(w) = self.wins[k as usize].as_ref() {
            w.set_edit_text(id, s);
        }
    }

    pub(crate) fn focus_edit(&self, k: WinKind, id: EditId) {
        if let Some(w) = self.wins[k as usize].as_ref() {
            w.focus_edit(id);
        }
    }

    pub fn show_main(&mut self) {
        if let Some(h) = self.hwnd(WinKind::Main) {
            win::show(h, true);
        }
        self.net.set_visible(true);
        self.invalidate(WinKind::Main);
    }

    pub fn main_visible(&self) -> bool {
        self.hwnd(WinKind::Main).is_some_and(win::is_visible)
    }

    /// 왼쪽 메뉴의 경계를 끄는 중: 마우스의 x 가 새 너비다.
    pub fn drag_sidebar(&mut self, x: f32) {
        self.sidebar_drag = true;
        let w = settings::clamp_sidebar(x);
        if w != self.settings.sidebar_width {
            self.settings.sidebar_width = w;
            self.invalidate(WinKind::Main);
        }
    }

    /// 지금 경계를 끌고 있는지 (끄는 동안 경계를 강조해 그린다).
    pub fn sidebar_dragging(&self) -> bool {
        self.sidebar_drag
    }

    pub fn drag_sidebar_end(&mut self) {
        self.sidebar_drag = false;
        self.settings.save();
    }

    // ── 스크롤 막대와 키 ──

    fn scroll_area(&self, id: ScrollId) -> Option<ScrollArea> {
        self.wins[WinKind::Main as usize].as_ref()?.scrolls.iter().rev().find(|s| s.id == id).copied()
    }

    fn scroll_to(&mut self, area: &ScrollArea, off: f32) {
        self.scroll.insert(area.id, off.clamp(0.0, area.max()));
        self.invalidate(WinKind::Main);
    }

    /// 막대 자리를 눌렀다. 막대가 아닌 곳이면 막대를 그 자리로 옮기고 이어서 끌 수 있게 한다.
    pub fn scroll_press(&mut self, id: ScrollId, y: f32) {
        let Some(area) = self.scroll_area(id) else { return };
        let (ty, th) = area.thumb(self.scroll.get(&id).copied().unwrap_or(0.0));
        let grab = if (ty..=ty + th).contains(&y) { y - ty } else { th / 2.0 };
        self.scroll_drag = Some((id, grab));
        self.drag_scroll(y);
    }

    /// 막대를 끄는 중: 마우스의 y 를 따라간다.
    pub fn drag_scroll(&mut self, y: f32) {
        let Some((id, grab)) = self.scroll_drag else { return };
        if let Some(area) = self.scroll_area(id) {
            self.scroll_to(&area, area.offset_at(y - grab));
        }
    }

    pub fn drag_scroll_end(&mut self) {
        self.scroll_drag = None;
        self.invalidate(WinKind::Main);
    }

    /// PgUp·PgDn·Home·End·↑·↓. 배포 로그를 보고 있으면 로그를, 아니면 마우스가 있는 곳을 굴린다.
    pub(crate) fn scroll_key(&mut self, vk: u16) -> bool {
        let Some(w) = self.wins[WinKind::Main as usize].as_ref() else { return false };
        // 입력 칸에서는 PgUp·PgDn 만 굴린다. 나머지는 커서를 옮기는 키다.
        if w.focused_edit().is_some() && !matches!(vk, 0x21 | 0x22) {
            return false;
        }
        let log = self.deploy_log.is_some() && self.view == View::Stacks;
        let can: Vec<ScrollArea> = w.scrolls.iter().filter(|s| s.max() > 0.0).copied().collect();
        let area = can
            .iter()
            .find(|s| log && s.id == ScrollId::Detail)
            .or_else(|| can.iter().rev().find(|s| w.mouse.is_some_and(|m| s.rect.contains(m))))
            .or_else(|| can.iter().max_by(|a, b| a.rect.w.total_cmp(&b.rect.w)))
            .copied();
        let Some(area) = area else { return false };
        let cur = self.scroll.get(&area.id).copied().unwrap_or(0.0);
        match scroll_step(vk, cur, area.rect.h, area.max()) {
            Some(off) => {
                self.scroll_to(&area, off);
                true
            }
            None => false,
        }
    }

    pub fn set_theme(&mut self, theme: Theme) {
        self.theme = theme;
        win::set_edit_theme(&theme);
        self.tray.set_dark(theme.dark);
        for k in [WinKind::Main, WinKind::Prompt, WinKind::Alert] {
            if let Some(h) = self.hwnd(k) {
                self.tray.dress(h);
                win::apply_dark_title(h, theme.dark);
                win::invalidate(h);
            }
        }
    }
}

/// 키를 눌렀을 때 갈 위치 (번호는 Windows 의 가상 키). 한 쪽을 넘길 때는 읽던 줄이 조금 남게 한다.
fn scroll_step(vk: u16, cur: f32, view: f32, max: f32) -> Option<f32> {
    const LINE: f32 = 54.0;
    let page = (view - LINE).max(LINE);
    let to = match vk {
        0x21 => cur - page,
        0x22 => cur + page,
        0x23 => max,
        0x24 => 0.0,
        0x26 => cur - LINE,
        0x28 => cur + LINE,
        _ => return None,
    };
    Some(to.clamp(0.0, max))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::gfx::Rect;

    #[test]
    fn keys_scroll_and_stop_at_the_ends() {
        assert_eq!(scroll_step(0x22, 0.0, 500.0, 2000.0), Some(446.0));
        assert_eq!(scroll_step(0x21, 446.0, 500.0, 2000.0), Some(0.0));
        assert_eq!(scroll_step(0x22, 1900.0, 500.0, 2000.0), Some(2000.0));
        assert_eq!(scroll_step(0x23, 10.0, 500.0, 2000.0), Some(2000.0));
        assert_eq!(scroll_step(0x24, 700.0, 500.0, 2000.0), Some(0.0));
        assert_eq!(scroll_step(0x26, 20.0, 500.0, 2000.0), Some(0.0));
        assert_eq!(scroll_step(0x28, 0.0, 500.0, 2000.0), Some(54.0));
        assert_eq!(scroll_step(0x41, 0.0, 500.0, 2000.0), None);
    }

    #[test]
    fn thumb_and_offset_match() {
        let a = ScrollArea { id: ScrollId::Detail, rect: Rect::new(0.0, 100.0, 300.0, 400.0), content: 4000.0 };
        assert_eq!(a.max(), 3600.0);
        assert_eq!(a.thumb(0.0), (100.0, 40.0));
        assert_eq!(a.thumb(3600.0), (460.0, 40.0));
        for off in [0.0, 900.0, 1800.0, 3600.0] {
            assert!((a.offset_at(a.thumb(off).0) - off).abs() < 0.5);
        }
        // 영역 밖까지 끌어도 끝에서 멈춘다.
        assert_eq!(a.offset_at(-500.0), 0.0);
        assert_eq!(a.offset_at(9999.0), 3600.0);
        // 내용이 다 보이면 굴릴 곳이 없다.
        let b = ScrollArea { content: 200.0, ..a };
        assert_eq!((b.max(), b.offset_at(300.0)), (0.0, 0.0));
    }
}
