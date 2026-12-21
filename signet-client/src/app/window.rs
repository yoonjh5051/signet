//! 창: 그리기, 입력 칸, 왼쪽 메뉴의 경계, 테마.

use std::collections::HashMap;

use windows::Win32::Foundation::HWND;

use signet::settings;

use crate::gfx::{Gfx, Input, Theme};
use crate::win;
use crate::{dialogs, views};

use super::{App, EditId, WinKind};

impl App {
    // ── 창 ──

    pub fn hwnd(&self, k: WinKind) -> Option<HWND> {
        self.wins[k as usize].as_ref().map(|w| w.hwnd)
    }

    pub fn invalidate(&self, k: WinKind) {
        if let Some(h) = self.hwnd(k) {
            win::invalidate(h);
        }
    }

    pub fn paint(&mut self, k: WinKind, gfx: &mut Gfx) {
        let Some(mut w) = self.wins[k as usize].take() else { return };
        let input = Input { mouse: w.mouse, down: w.down, scroll: if k == WinKind::Main { self.scroll.clone() } else { HashMap::new() } };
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
            if k == WinKind::Main {
                views::caption_buttons(&mut ui, zoomed);
            }
            let (hits, scrolls, edits) = w.surface.end(ui);
            w.hits = hits;
            w.scrolls = scrolls;
            w.place_edits(&edits);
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

    pub fn set_theme(&mut self, theme: Theme) {
        self.theme = theme;
        win::set_edit_theme(&theme);
        self.tray.set_dark(theme.dark);
        let (small, big) = self.tray.window_icons();
        for k in [WinKind::Main, WinKind::Prompt, WinKind::Alert] {
            if let Some(h) = self.hwnd(k) {
                win::set_window_icons(h, small, big);
                win::apply_dark_title(h, theme.dark);
                win::invalidate(h);
            }
        }
    }
}
