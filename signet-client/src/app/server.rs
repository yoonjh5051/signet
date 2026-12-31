//! 서버에서 받은 것: 읽지 않은 알림, 낯선 커밋, 경보, 새 이벤트의 처리.

use signet::api::{event_after, Event, Severity, SigStatus, Status};
use signet::util::{self, now_unix};

use crate::tray::Level;
use crate::win;

use super::{auth_issue, declined_event, shifted_row, Alert, App, AuthIssue, Conn, EnrollPhase, ScrollId, View, WinKind};

impl App {
    // ── 서버 ──

    pub fn unread(&self) -> usize {
        match &self.state.seen_event {
            Some(seen) => self.state.events.iter().filter(|e| event_after(&e.id, seen)).count(),
            None => self.state.events.len(),
        }
    }

    pub fn unread_critical(&self) -> usize {
        let seen = self.state.seen_event.as_deref().unwrap_or("");
        self.state.events.iter().filter(|e| e.severity == Severity::Critical && event_after(&e.id, seen)).count()
    }

    pub(super) fn mark_events_seen(&mut self) {
        let last = self.state.events.last().map(|e| e.id.clone());
        if last.is_some() && last != self.state.seen_event {
            self.state.seen_event = last;
            self.state.save();
            self.update_tray();
        }
    }

    /// 조회가 401 이면 그 이유.
    pub fn auth_issue(&self) -> Option<AuthIssue> {
        let awaiting = self.net.awaiting_approval.load(std::sync::atomic::Ordering::SeqCst);
        (self.conn == Conn::Unauthorized).then(|| auth_issue(self.declined, awaiting))
    }

    /// 알림·기록에 새 항목이 오기 직전에 부른다. 선택은 줄 번호라서, 그대로 두면 읽던 상세가 다른 항목으로 바뀐다.
    pub(super) fn follow_new_rows(&mut self, v: View, old_len: usize, added: usize) {
        let shown = self.view == v && self.onboard.is_none() && self.main_visible();
        match shifted_row(self.selected.get(&v).copied(), old_len, added, shown) {
            Some(i) => {
                self.selected.insert(v, i);
            }
            None => {
                self.selected.remove(&v);
                if self.view == v {
                    self.scroll.remove(&ScrollId::Detail);
                }
            }
        }
    }

    /// 새 상태를 받는다. 스택이 늘거나 빠져 순서가 바뀌어도 고른 스택은 그대로 둔다.
    pub(super) fn set_status(&mut self, s: Status) {
        if let Some(old) = self.status.as_ref().filter(|o| !o.stacks.is_empty()) {
            let i = self.selected.get(&View::Stacks).copied().unwrap_or(0).min(old.stacks.len() - 1);
            match s.stacks.iter().position(|st| st.name == old.stacks[i].name) {
                Some(n) => self.selected.insert(View::Stacks, n),
                None => self.selected.remove(&View::Stacks),
            };
        }
        self.status = Some(s);
    }

    /// 서버 정보가 오래됐는지 (`generated_at` 이 3분 넘게 지남). 지난 초를 돌려준다.
    pub fn stale_secs(&self) -> Option<i64> {
        let t = util::parse_utc(self.status.as_ref()?.generated_at.as_deref()?)?;
        let age = now_unix() - t;
        (age > 180).then_some(age)
    }

    /// 이 PC 의 키가 서버의 허용 목록에 있는지. 아직 모르면 `None`.
    pub fn key_registered(&self) -> Option<bool> {
        let fp = &self.key.as_ref()?.fingerprint;
        Some(self.signers.as_ref()?.iter().any(|s| &s.fingerprint == fp))
    }

    /// 이 스택의 마지막 커밋이 이 PC 의 서명 기록에 없는지. `Some(true)` 면 내 키로 서명됐는데도 기록에 없다.
    pub fn unknown_tip(&self, stack: &signet::api::Stack) -> Option<bool> {
        let tip = stack.github_tip.as_ref()?;
        if self.signed.contains(tip) {
            return None;
        }
        // GitHub 병합 커밋(v0.14)은 이 PC 에서 서명하지 않는다. 서명은 합친 커밋(head)의 것이므로 그것으로 본다.
        if stack.signature.is_merge()
            && stack.signature.merge.as_ref().and_then(|m| m.head.as_ref()).is_some_and(|h| self.signed.contains(h))
        {
            return None;
        }
        let mine = stack.signature.status == SigStatus::Valid
            && self.key.as_ref().is_some_and(|k| stack.signature.fingerprint.as_deref() == Some(k.fingerprint.as_str()));
        Some(mine)
    }

    /// 마지막 커밋 자체를 이 PC 에서 서명했는가.
    pub fn signed_tip(&self, stack: &signet::api::Stack) -> bool {
        stack.github_tip.as_ref().is_some_and(|t| self.signed.contains(t))
    }

    pub(super) fn check_unknown_commits(&mut self) {
        let Some(st) = &self.status else { return };
        let mut found = Vec::new();
        for s in &st.stacks {
            if self.unknown_tip(s) == Some(true) {
                let tip = s.github_tip.clone().unwrap_or_default();
                let key = format!("{}:{}", s.name, tip);
                if !self.state.unknown_notified.contains(&key) {
                    found.push((key, s.name.clone(), tip));
                }
            }
        }
        for (key, name, tip) in found {
            self.state.unknown_notified.push(key);
            let alert = Alert {
                title: format!("낯선 커밋: {name}"),
                detail: format!("{}: 내 키로 서명됐는데 이 PC의 서명 기록에 없습니다. 키가 다른 곳에서 쓰였을 수 있습니다.", util::short_hash(&tip)),
                nav: None,
                tab: None,
            };
            // 앱의 알림 창으로만 알린다 (Windows 알림과 겹치지 않게).
            self.raise_alert(alert);
        }
        if self.state.unknown_notified.len() > 200 {
            let cut = self.state.unknown_notified.len() - 200;
            self.state.unknown_notified.drain(..cut);
        }
        self.state.save();
    }

    /// 이 PC 의 키 등록 요청이 거부됐다고 알린다. 관리자가 거부했을 수도, 서버가 받지 않았을 수도 있다(0.15.7).
    pub(super) fn enroll_declined(&mut self) {
        if let Some(ob) = self.onboard.as_mut().filter(|o| matches!(o.phase, EnrollPhase::Waiting | EnrollPhase::Pending | EnrollPhase::Done { visible: false })) {
            ob.error = Some("요청이 거부되었습니다. 필요하면 다시 등록하세요.".into());
        }
        self.tray.notify("요청이 거부되었습니다", "이 PC의 서명 키 등록 요청을 관리자나 서버가 거부했습니다.", Level::Warning);
    }

    fn raise_alert(&mut self, a: Alert) {
        self.alerts.push(a);
        if let Some(h) = self.hwnd(WinKind::Alert) {
            win::place_alert(h, 392.0, 176.0);
            win::show(h, false);
            win::invalidate(h);
        }
        self.update_tray();
    }

    pub(super) fn on_events(&mut self, events: Vec<Event>, cursor: Option<String>, backlog: bool) {
        if matches!(self.conn, Conn::Connecting | Conn::Offline(_)) {
            self.conn = Conn::Online;
        }
        let reset = cursor.is_some_and(|c| self.state.set_cursor(c));
        if reset {
            self.selected.remove(&View::Events);
        }
        if events.is_empty() {
            self.state.save();
            return;
        }
        self.follow_new_rows(View::Events, self.state.events.len(), events.len());
        self.state.push_events(&events);
        self.state.save();
        // 이 PC 의 키 요청이 거부됐으면 승인 대기를 멈춘다 (서버 0.11). 키가 이미 허용돼 있으면 지난 요청의 일이다.
        let mine = declined_event(&events, self.key.as_ref().map(|k| k.fingerprint.as_str())).filter(|_| self.key_registered() != Some(true));
        if mine.is_some() {
            self.net.awaiting_approval.store(false, std::sync::atomic::Ordering::SeqCst);
            if !self.declined {
                self.declined = true;
                self.enroll_declined();
            }
        }
        if (backlog || reset) && events.len() > 3 {
            // 꺼져 있던 동안의 이벤트와, 새로 시작된 기록에서 한꺼번에 온 것은 하나씩 알리지 않고 요약한다.
            let when = if backlog { "꺼져 있는 동안" } else { "새로 시작된 서버 기록의" };
            let critical = events.iter().filter(|e| e.severity == Severity::Critical).count();
            let warning = events.iter().filter(|e| e.severity == Severity::Warning).count();
            let level = if critical > 0 { Level::Critical } else if warning > 0 { Level::Warning } else { Level::Info };
            let text = format!("긴급 {critical}건 · 주의 {warning}건 · 기타 {}건", events.len() - critical - warning);
            // 긴급이 있으면 앱의 알림 창으로만 알린다. Windows 알림까지 띄우면 같은 내용이 두 번 보인다.
            if critical > 0 {
                self.raise_alert(Alert { title: format!("{when} 긴급 알림 {critical}건"), detail: text, nav: None, tab: None });
            } else {
                self.tray.notify(&format!("{when} 알림 {}건", events.len()), &text, level);
            }
        } else {
            for (i, e) in events.iter().enumerate() {
                if mine == Some(i) {
                    continue; // 위에서 알렸다
                }
                match e.severity {
                    // 긴급은 닫을 때까지 떠 있는 앱의 알림 창으로 알린다 (Windows 알림은 띄우지 않는다: 중복).
                    // 다른 PC 의 키가 승인을 기다리면 관리 화면의 서명 키로 바로 간다.
                    Severity::Critical if e.kind == "signer_pending" => self.raise_alert(App::pending_alert(e)),
                    // 토큰 소유자가 바뀌었다: 그 소유자를 믿으려면 서명해 소유자로 더한다 (관리 화면의 GitHub).
                    Severity::Critical if e.kind == "gh_token_owner_changed" => self.raise_alert(App::owner_changed_alert(e)),
                    // 거부된 요청이 쏟아짐(requests_flood) 등 그 밖의 긴급 이벤트는 알림 목록을 연다.
                    Severity::Critical => self.raise_alert(Alert { title: e.title.clone(), detail: e.detail.clone(), nav: None, tab: None }),
                    Severity::Warning => self.tray.notify(&e.title, &e.detail, Level::Warning),
                    _ => {
                        if self.settings.notify_info {
                            self.tray.notify(&e.title, &e.detail, Level::Info);
                        }
                    }
                }
            }
        }
        self.stack_result(&events);
        self.manage_on_events(&events);
        if self.view == View::Events && self.main_visible() && self.onboard.is_none() {
            self.mark_events_seen();
        }
        self.update_tray();
        // 이벤트가 왔으면 상태도 바뀌었을 가능성이 높다.
        self.net.request_refresh();
        self.invalidate(WinKind::Main);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 읽던 항목은 새 항목이 와도 그대로다.
    #[test]
    fn selection_follows_new_rows() {
        assert_eq!(shifted_row(Some(2), 10, 3, true), Some(5));
        assert_eq!(shifted_row(None, 10, 1, true), Some(1), "고르지 않았으면 맨 위 항목을 보고 있던 것이다");
        assert_eq!(shifted_row(Some(99), 10, 1, true), Some(10), "목록보다 큰 번호는 마지막 줄로 본다");
        assert_eq!(shifted_row(None, 0, 4, true), None, "비어 있던 목록이면 가장 최근 것");
        assert_eq!(shifted_row(Some(2), 10, 1, false), None, "보고 있지 않았으면 다음에 가장 최근 것부터");
    }

    /// 거부된 뒤에 다시 요청해 승인받은 키: 지난 거부 이벤트를 뒤늦게 받아도 거부된 것으로 보지 않는다.
    #[test]
    fn old_declines_do_not_count() {
        let ev = |kind: &str, fp: &str| -> Event { serde_json::from_value(serde_json::json!({ "id": "000001", "type": kind, "fingerprint": fp })).unwrap() };
        let (no, yes) = (|fp| ev("signer_declined", fp), |fp| ev("signer_added", fp));
        assert_eq!(declined_event(&[yes("SHA256:b"), no("SHA256:a")], Some("SHA256:a")), Some(1));
        assert_eq!(declined_event(&[no("SHA256:a"), yes("SHA256:a")], Some("SHA256:a")), None);
        assert_eq!(declined_event(&[no("SHA256:a"), yes("SHA256:b")], Some("SHA256:a")), Some(0), "다른 키의 등록은 상관없다");
        assert_eq!(declined_event(&[no("SHA256:a")], Some("SHA256:b")), None);
        assert_eq!(declined_event(&[no("SHA256:a")], None), None);
    }

    #[test]
    fn auth_issue_reasons() {
        assert_eq!(auth_issue(false, true), AuthIssue::Pending);
        assert_eq!(auth_issue(true, false), AuthIssue::Declined);
        assert_eq!(auth_issue(true, true), AuthIssue::Declined);
        assert_eq!(auth_issue(false, false), AuthIssue::Revoked);
    }
}
