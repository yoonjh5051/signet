//! 경고 목록: 개요에 보이고, 왼쪽 메뉴에는 개수로 뜬다.

use signet::api::{SigStatus, StackState};
use signet::deps;
use signet::util::{self, now_unix};

use crate::gfx::Tone;

use super::{Action, App, AuthIssue, Conn, Issue, RegStatus, View};

impl App {
    // ── 경고 ──

    pub fn issues(&self) -> Vec<Issue> {
        let mut v = Vec::new();
        let mut add = |tone, text: String, nav| v.push(Issue { tone, text, nav });
        if self.settings.key_path.is_empty() {
            add(Tone::Danger, "서명 키가 없습니다.".into(), Some(Action::Nav(View::Keys)));
        } else if let Some(e) = &self.key_error {
            add(Tone::Danger, format!("서명 키를 읽지 못했습니다: {e}"), Some(Action::Nav(View::Keys)));
        } else if self.key_no_passphrase {
            add(Tone::Warn, "서명 키에 암호가 없습니다. 잠가도 키가 보호되지 않습니다.".into(), Some(Action::Nav(View::Keys)));
        }
        match &self.conn {
            Conn::NoToken => add(Tone::Warn, "서버에 등록하지 않아 배포 상태와 알림을 받지 못합니다.".into(), Some(Action::Nav(View::Keys))),
            Conn::Unauthorized => {
                let (tone, text) = match self.auth_issue() {
                    Some(AuthIssue::Pending) => (Tone::Warn, "이 PC의 서명 키가 관리자 승인을 기다리고 있습니다."),
                    Some(AuthIssue::Declined) => (Tone::Danger, "이 PC의 서명 키 등록 요청이 거부되었습니다. 필요하면 다시 등록하세요."),
                    _ => (Tone::Danger, "토큰 확인 필요. 서버에 다시 등록하세요."),
                };
                add(tone, text.into(), Some(Action::Nav(View::Keys)))
            }
            Conn::Offline(m) => add(Tone::Warn, format!("서버에 연결할 수 없습니다. {m}"), None),
            _ => {}
        }
        if let Some(age) = self.stale_secs() {
            add(Tone::Warn, format!("서버 정보가 {}분 전 것입니다.", age / 60), None);
        }
        if self.key_registered() == Some(false) {
            add(Tone::Warn, "이 PC의 키가 서버에 등록돼 있지 않습니다.".into(), Some(Action::Nav(View::Keys)));
        }
        // 다른 PC 의 키가 승인을 기다린다 (admin 이 관리 화면에서 승인한다).
        let mine = self.key.as_ref().map(|k| k.fingerprint.as_str());
        let others = self.pending_signers.iter().filter(|p| Some(p.fingerprint.as_str()) != mine).count();
        if others > 0 {
            add(Tone::Warn, format!("서명 키 {others}개가 관리자 승인을 기다립니다."), Some(Action::Nav(View::Manage)));
        }
        // 관리 화면에 로그인한 계정에 OTP 가 없으면 켜라고 이끈다. 관리자 계정은 더 눈에 띄게.
        if let Some(me) = self.manage.me.as_ref().filter(|m| !m.otp_set) {
            let tone = if me.is_admin() { Tone::Danger } else { Tone::Warn };
            add(tone, "로그인한 계정에 OTP가 꺼져 있습니다. 관리 화면에서 OTP를 켜세요.".into(), Some(Action::Nav(View::Manage)));
        }
        if let Some(d) = &self.deps {
            for (dep, name) in [(deps::Dep::OpenSsh, "OpenSSH"), (deps::Dep::Git, "git")] {
                let tool = d.tool(dep);
                let min = match dep {
                    deps::Dep::Git => deps::GIT_MIN,
                    deps::Dep::OpenSsh => deps::SSH_MIN,
                };
                match tool.health {
                    deps::Health::Missing => add(Tone::Danger, format!("{name}이(가) 설치돼 있지 않아 서명할 수 없습니다. 설정에서 설치하세요."), Some(Action::Nav(View::Settings))),
                    deps::Health::TooOld => add(
                        Tone::Danger,
                        format!("{name} {}은(는) 버전이 너무 낮습니다. {}.{} 이상이 있어야 서명할 수 있습니다.", tool.version.as_deref().unwrap_or(""), min.0, min.1),
                        Some(Action::Nav(View::Settings)),
                    ),
                    deps::Health::Ok => {}
                }
            }
        }
        if self.git.loaded {
            if !self.git.available {
                if self.deps.as_ref().is_some_and(|d| d.git.ok()) {
                    add(Tone::Danger, "git을 실행하지 못했습니다. PATH를 확인하세요.".into(), Some(Action::Nav(View::Settings)));
                }
            } else {
                match self.global_reg() {
                    RegStatus::Displaced(_) => add(Tone::Warn, "gpg.ssh.program 등록이 해제됐습니다. 다른 프로그램이 값을 바꿨습니다.".into(), Some(Action::Nav(View::Settings))),
                    RegStatus::NotRegistered(_) => add(Tone::Warn, "git에 등록돼 있지 않아 서명할 때 Signet을 거치지 않습니다.".into(), Some(Action::Nav(View::Settings))),
                    _ => {}
                }
            }
        }
        if let Some(st) = &self.status {
            for s in &st.stacks {
                let open = || Some(Action::OpenStack(s.name.clone()));
                if s.signature.status == SigStatus::Untrusted {
                    // 서명은 유효하지만 이 스택에 허용되지 않은 서명자면 서버가 이유를 적어 준다 (v0.10).
                    match &s.signature.note {
                        Some(note) => add(Tone::Danger, format!("{}: {note}{}", s.name, s.signature.principal.as_deref().map(|p| format!(" ({p})")).unwrap_or_default()), open()),
                        None => add(Tone::Danger, format!("{}: 마지막 커밋이 허용되지 않은 키로 서명됐습니다.", s.name), open()),
                    }
                }
                if let Some(w) = &s.watch_error {
                    add(Tone::Danger, format!("{}: 서버가 새 커밋을 받지 못하고 있습니다. {}", s.name, w.reason.as_deref().unwrap_or("")), open());
                }
                match self.unknown_tip(s) {
                    Some(true) => add(Tone::Danger, format!("{}: 내 키로 서명됐는데 이 PC의 서명 기록에 없습니다.", s.name), open()),
                    Some(false) => add(Tone::Warn, format!("{}: 마지막 커밋이 이 PC의 서명 기록에 없습니다.", s.name), open()),
                    None => {}
                }
                // 마지막 커밋에 대한 서버의 판정 (v0.4). 사유는 서버가 준 문자열을 그대로 붙인다.
                let why = s.last_deploy.as_ref().and_then(|d| d.reason.clone().or_else(|| d.failed_step.clone())).map(|r| format!(" ({r})")).unwrap_or_default();
                match s.state {
                    StackState::Failed => add(Tone::Danger, format!("{}: 배포에 실패했습니다{why}.", s.name), open()),
                    StackState::Rejected => add(Tone::Danger, format!("{}: 배포가 거부됐습니다{why}.", s.name), open()),
                    StackState::Skipped => add(Tone::Warn, format!("{}: 배포를 건너뛰었습니다{why}.", s.name), open()),
                    StackState::WaitingRepo => add(Tone::Warn, format!("{}: 서버가 저장소를 아직 읽지 못했습니다. 배포 키를 GitHub에 등록하세요.", s.name), open()),
                    StackState::WaitingApproval => add(Tone::Warn, format!("{}: 승인 대기", s.name), open()),
                    StackState::Paused => add(Tone::Warn, format!("{}: 배포 일시정지", s.name), open()),
                    _ => {}
                }
            }
            if let Some(g) = &st.github {
                if matches!(g.token.as_deref(), Some("rejected" | "invalid")) {
                    add(Tone::Danger, "서버의 GitHub 토큰이 거부됩니다 (만료·폐기). 관리 화면에서 토큰을 바꾸세요.".into(), Some(Action::Nav(View::Manage)));
                }
                if let Some(x) = g.excess.as_ref().filter(|x| !x.is_empty()) {
                    add(Tone::Warn, format!("서버의 GitHub 토큰에 필요 없는 권한이 있습니다 ({}). 읽기 전용 토큰으로 바꾸세요.", x.join(", ")), Some(Action::Nav(View::Manage)));
                }
            }
            if let Some(c) = &st.containers {
                if !c.unhealthy.is_empty() {
                    add(Tone::Warn, format!("비정상 컨테이너: {}", c.unhealthy.join(", ")), None);
                }
            }
            if let Some(h) = &st.host {
                for d in &h.disk {
                    if let Some(p) = d.used_pct.filter(|p| *p >= 90.0) {
                        add(Tone::Warn, format!("디스크 {} 사용량이 {}%입니다.", d.mount, p.round()), None);
                    }
                }
                if h.ups.as_ref().is_some_and(|u| u.status == signet::api::UpsStatus::OnBattery) {
                    add(Tone::Danger, "정전: 서버가 UPS 배터리로 동작 중입니다.".into(), None);
                }
                if let Some(n) = h.updates.as_ref().and_then(|u| u.security).filter(|n| *n > 0) {
                    add(Tone::Warn, format!("서버에 보안 업데이트가 {n}건 있습니다."), None);
                }
                if h.reboot_required {
                    add(Tone::Neutral, "서버를 재부팅해야 업데이트가 적용됩니다.".into(), None);
                }
                if let Some(t) = h.cert_expires_at.as_deref().and_then(util::parse_utc) {
                    let left = t - now_unix();
                    if let Some(text) = cert_issue(left) {
                        add(if left <= 0 { Tone::Danger } else { Tone::Warn }, text, None);
                    }
                }
            }
            for (name, b) in &st.backups {
                if b.last_result == signet::api::BackupResult::Stale {
                    add(Tone::Warn, backup_issue(name, b.max_age_hours), None);
                }
            }
        }
        let crit = self.unread_critical();
        if crit > 0 {
            add(Tone::Danger, format!("확인하지 않은 긴급 알림이 {crit}건 있습니다."), Some(Action::Nav(View::Events)));
        }
        v
    }
}

const DAY: i64 = 86400;

/// 인증서 경고. `left` 는 만료까지 남은 초이고, 지났으면 0 이하다 (서버는 만료 뒤에도 그 시각을 계속 준다).
fn cert_issue(left: i64) -> Option<String> {
    match left {
        i64::MIN..=0 => Some("인증서가 만료됐습니다.".into()),
        1..DAY => Some("인증서가 하루 안에 만료됩니다.".into()),
        _ if left < 14 * DAY => Some(format!("인증서가 {}일 뒤 만료됩니다.", left / DAY)),
        _ => None,
    }
}

/// 개요의 "인증서 만료" 칸에 붙이는 말.
pub fn cert_left(left: i64) -> String {
    match left {
        i64::MIN..=0 => "만료됨".into(),
        1..DAY => "하루 안에 만료".into(),
        _ => format!("{}일 남음", left / DAY),
    }
}

/// 백업이 늦었다. 기한은 서버 설정(`max_age_hours`)이다. 옛 서버는 알려 주지 않는다.
fn backup_issue(name: &str, max_age_hours: Option<f64>) -> String {
    match max_age_hours {
        Some(h) => format!("백업 {name}: {h}시간 넘게 새 백업이 없습니다."),
        None => format!("백업 {name}: 정해 둔 시간 안에 새 백업이 없습니다."),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn expired_cert_is_not_a_negative_number() {
        assert_eq!(cert_issue(-3 * DAY).unwrap(), "인증서가 만료됐습니다.");
        assert_eq!(cert_issue(-60).unwrap(), "인증서가 만료됐습니다.");
        assert_eq!(cert_issue(3600).unwrap(), "인증서가 하루 안에 만료됩니다.");
        assert_eq!(cert_issue(3 * DAY + 5).unwrap(), "인증서가 3일 뒤 만료됩니다.");
        assert_eq!(cert_issue(14 * DAY), None);
        assert_eq!((cert_left(-DAY), cert_left(60), cert_left(30 * DAY)), ("만료됨".into(), "하루 안에 만료".into(), "30일 남음".into()));
    }

    #[test]
    fn backup_limit_comes_from_the_server() {
        assert_eq!(backup_issue("db", Some(50.0)), "백업 db: 50시간 넘게 새 백업이 없습니다.");
        assert_eq!(backup_issue("db", None), "백업 db: 정해 둔 시간 안에 새 백업이 없습니다.");
    }
}
