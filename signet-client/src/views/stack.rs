//! 스택 하나의 상세: 서명, 배포, 요청 버튼, 최근 배포 기록.

use signet::api::{Deploy, DeployResult, Mode, SigKind, SigStatus, Stack, StackState};
use signet::settings;
use signet::util::{fmt_local_str, fmt_relative_str, parse_utc, short_hash};

use crate::app::{Action, App};
use crate::gfx::{glyph, Btn, Tone, Ui};
use crate::net::StackOp;

use super::{banner, ci_label, deploy_result_label, f, fmt_secs, group, header, meters, mode_label, pills, sig_label, state_label, when, Meter, F};

pub(super) fn stack_detail(ui: &mut Ui, app: &App, s: &Stack, x: f32, mut y: f32, w: f32) -> f32 {
    let (mut sig_text, sig_tone) = sig_label(s.signature.status);
    // 키는 등록돼 있지만 이 스택에 허용되지 않은 서명자다 (v0.10). "허용되지 않은 키"와는 다른 일이다.
    if s.signature.status == SigStatus::Untrusted && s.signature.note.is_some() {
        sig_text = "허용되지 않은 서명자";
    }
    y = header(ui, x, y, w, glyph::PACKAGE, sig_tone, &s.name, &format!("{} · {}", s.repo_label(), s.branch.as_deref().unwrap_or("?")));
    let (st_text, st_tone) = if s.deploying {
        ("배포 중", Tone::Accent)
    } else if matches!(s.state, StackState::Paused | StackState::WaitingApproval) {
        state_label(s.state)
    } else if s.waiting_ci.is_some() {
        ("CI 대기", Tone::Accent)
    } else {
        state_label(s.state)
    };
    let sync = if s.in_sync { ("마지막 커밋과 같음", Tone::Ok) } else { ("마지막 커밋과 다름", Tone::Warn) };
    // 서버가 저장소를 아직 읽지 못했으면 비교할 커밋이 없다.
    let waiting_repo = s.state == StackState::WaitingRepo && !s.deploying;
    let mut tags: Vec<(&str, Tone)> = Vec::new();
    if let Some(mode) = mode_label(s.mode) {
        tags.push((mode, Tone::Neutral));
    }
    tags.push((st_text, st_tone));
    if !waiting_repo {
        tags.push(sync);
    }
    y = pills(ui, x, y, &tags);
    // 서버가 저장소를 읽으려면 사용자가 배포 키를 GitHub 에 등록해야 한다 (v0.5). 원격 추가 스택만 해당하고,
    // 그런 스택은 항상 GitHub 저장소다(host 는 서버 설정에서만 정한다).
    if let Some(key) = s.deploy_key.as_deref().filter(|k| !k.trim().is_empty() && s.on_github()) {
        y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, "서버가 아직 이 저장소를 읽지 못했습니다. 아래 배포 키를 GitHub에 등록하세요. 'Allow write access'는 체크하지 않습니다.");
        y = group(ui, x, y, w, Some("배포 키 (읽기 전용)"), &[f("공개 키", key.to_string()).mono().copy()]);
        if let Some(repo) = &s.repo {
            ui.button_auto(x, y - 6.0, "GitHub에 배포 키 등록", Btn::Primary, Action::OpenDeployKeys(repo.clone()), true);
            y += 26.0 + 24.0;
        }
    }
    let controls = app.has_controls();
    let open = |op: StackOp| Action::StackOpOpen(op, s.name.clone());
    // 관리자의 승인을 기다리는 배포 (v0.10). 승인은 서버가 기다리는 그 커밋 하나에 대한 것이다.
    if let Some(ap) = s.approval.as_ref().filter(|a| a.pending_commit().is_some()) {
        let who = match ap.approvers.as_deref().filter(|a| !a.is_empty()) {
            Some(list) => list.join(", "),
            None => "admin 계정".to_string(),
        };
        let since = ap.since.as_deref().map(|t| format!(" · {}", fmt_relative_str(t))).unwrap_or_default();
        y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, &format!("승인 대기 · {}{since} · 승인자 {who}", short_hash(ap.commit.as_deref().unwrap_or(""))));
        if controls {
            let bw = ui.button_auto(x, y - 6.0, "승인…", Btn::Primary, open(StackOp::Approve), true);
            ui.button_auto(x + bw + 8.0, y - 6.0, "거부…", Btn::Secondary, open(StackOp::Reject), true);
            y += 26.0 + 24.0;
        }
    }
    if let Some(p) = &s.paused {
        let mut text = "배포 일시정지".to_string();
        for part in [p.reason.as_deref(), p.by.as_deref()].into_iter().flatten().filter(|v| !v.trim().is_empty()) {
            text.push_str(&format!(" · {part}"));
        }
        if let Some(at) = &p.at {
            text.push_str(&format!(" · {}", fmt_relative_str(at)));
        }
        y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, &text);
    }
    // 서버가 저장소를 읽지 못하는 동안 아래의 마지막 커밋과 상태는 옛것이다 (0.15.6).
    if let Some(e) = &s.watch_error {
        let since = e.since.as_deref().map(|t| format!("{}부터 ", fmt_relative_str(t))).unwrap_or_default();
        y = banner(ui, x, y, w, Tone::Danger, glyph::ERROR, &format!("서버가 {since}새 커밋을 받지 못하고 있습니다. 그동안 올린 커밋은 배포되지 않습니다. {}", e.reason.as_deref().unwrap_or("")));
    }
    // 이력을 다시 써서 거부된 마지막 커밋 (v0.14). 서명한 승인으로 그 커밋을 새 기준으로 받는다.
    if let Some(h) = &s.history_blocked {
        let deployed = short_hash(h.deployed.as_deref().unwrap_or(""));
        match h.accepted_by.as_deref().filter(|b| !b.is_empty()) {
            Some(by) => {
                y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, &format!("{by} 키로 이력 이어 받기를 승인했습니다. 다음 배포 주기에 배포합니다."));
            }
            None => {
                y = banner(ui, x, y, w, Tone::Danger, glyph::ERROR, &format!("이력이 바뀌었습니다. 마지막 커밋이 배포본 {deployed}에서 이어지지 않아 배포하지 않았습니다. 직접 이력을 바꾼 것이 아니면 저장소부터 살펴보세요."));
            }
        }
    }
    // 스택에 보내는 요청. 실패했거나 건너뛴 마지막 커밋은 한 번 더 시도하게 할 수 있다(서명 때문에 거부된 것은 아니다).
    // 일시정지·재개·되돌리기는 0.10 서버부터 받는다. 배포하는 스택(enforce)에만 뜻이 있다.
    // 이력 이어 받기는 아직 승인하지 않은 동안만, 일시정지 버튼과 같은 줄 맨 왼쪽에 둔다.
    let mut bx = x;
    if s.history_blocked.as_ref().is_some_and(|h| h.accepted_by.as_deref().is_none_or(str::is_empty)) {
        bx += ui.button_auto(bx, y - 6.0, "이력 이어 받기…", Btn::Primary, open(StackOp::AcceptHistory), true) + 8.0;
    }
    if app.can_redeploy() && !s.deploying && s.last_deploy.as_ref().is_some_and(|d| matches!(d.result, DeployResult::Failed | DeployResult::Skipped)) {
        bx += ui.button_auto(bx, y - 6.0, "재배포…", Btn::Secondary, Action::StackRedeployOpen(s.name.clone()), true) + 8.0;
    }
    if controls && s.mode == Mode::Enforce {
        if s.paused.is_some() {
            bx += ui.button_auto(bx, y - 6.0, "재개…", Btn::Secondary, open(StackOp::Resume), true) + 8.0;
        } else {
            bx += ui.button_auto(bx, y - 6.0, "일시정지…", Btn::Secondary, open(StackOp::Pause), true) + 8.0;
        }
        if app.status.as_ref().is_some_and(|st| st.remote_rollback) && !s.rollback_to.is_empty() && !s.deploying {
            bx += ui.button_auto(bx, y - 6.0, "되돌리기…", Btn::Secondary, open(StackOp::Rollback), true) + 8.0;
        }
    }
    if bx > x {
        y += 26.0 + 24.0;
    }
    // 저장소의 signet.config.toml 로 연 주소. 서버가 준 값이라 https 주소로 쓸 수 있는 것만 링크로 보여 준다.
    let mut urls: Vec<String> = Vec::new();
    for u in s.url.iter().cloned().chain(s.hosts.iter().filter(|h| settings::valid_host(h)).map(|h| format!("https://{h}"))) {
        if settings::valid_https_url(&u) && !urls.iter().any(|v| v.trim_end_matches('/') == u.trim_end_matches('/')) {
            urls.push(u);
        }
    }
    if !urls.is_empty() {
        let links: Vec<F> = urls.iter().enumerate().map(|(i, u)| f(if i == 0 { "주소" } else { "다른 주소" }, u.trim_start_matches("https://")).link(u)).collect();
        y = group(ui, x, y, w, None, &links);
    }
    match app.unknown_tip(s) {
        Some(true) => {
            y = banner(ui, x, y, w, Tone::Danger, glyph::ERROR, "낯선 커밋입니다. 내 키로 서명됐는데 이 PC의 서명 기록에 없습니다. 키가 다른 곳에서 쓰였을 수 있습니다.");
        }
        Some(false) => {
            y = banner(ui, x, y, w, Tone::Warn, glyph::WARNING, "마지막 커밋은 이 PC에서 서명한 커밋이 아닙니다.");
        }
        None => {
            if s.github_tip.is_some() && s.signature.is_merge() && !app.signed_tip(s) {
                y = banner(ui, x, y, w, Tone::Ok, glyph::COMPLETED, "GitHub에서 병합한 커밋입니다. 합친 커밋은 이 PC에서 서명했습니다.");
            } else if s.github_tip.is_some() {
                y = banner(ui, x, y, w, Tone::Ok, glyph::COMPLETED, "마지막 커밋은 이 PC에서 서명했습니다.");
            }
        }
    }
    let mut tip = vec![f("제목", s.github_tip_subject.clone().unwrap_or_else(|| "알 수 없음".into())).wrap()];
    if let Some(c) = &s.github_tip {
        tip.push(f("커밋", c.clone()).mono().copy());
    }
    tip.push(f("서버 확인 시각", when(&s.github_tip_seen_at)));
    let tip_title = if s.on_github() { "GitHub 마지막 커밋".to_string() } else { format!("{} 마지막 커밋", s.host.as_deref().unwrap_or("저장소")) };
    y = group(ui, x, y, w, Some(&tip_title), &tip);

    let mut sig = vec![f("상태", sig_text).pill(sig_tone)];
    if let Some(p) = &s.signature.principal {
        sig.push(f("등록 이름", p.clone()));
    }
    // GitHub 병합 커밋 (v0.14). 서명은 합친 커밋(head)의 것이다.
    if s.signature.is_merge() {
        sig.push(f("확인 방식", "GitHub 병합 커밋입니다. 서버가 다시 계산한 병합과 같습니다.".to_string()).wrap());
        if let Some(head) = s.signature.merge.as_ref().and_then(|m| m.head.clone()) {
            sig.push(f("합친 커밋", head).mono().copy());
        }
    }
    if let Some(fp) = &s.signature.fingerprint {
        let mine = app.key.as_ref().is_some_and(|k| &k.fingerprint == fp);
        sig.push(f(if mine { "지문 (이 PC의 키)" } else { "지문" }, fp.clone()).mono().copy());
    }
    if let Some(k) = s.signature.kind {
        sig.push(f("종류", match k {
            SigKind::Ssh => "SSH",
            SigKind::Pgp => "PGP (GitHub 웹에서 만든 커밋 등)",
            SigKind::Unknown => "알 수 없음",
        }));
    }
    // 서명은 유효하지만 이 스택에 허용되지 않은 서명자일 때 서버가 적어 주는 이유 (v0.10).
    if let Some(note) = &s.signature.note {
        sig.push(f("판정", note.clone()).wrap());
    }
    if let Some(list) = s.signers.as_deref().filter(|l| !l.is_empty()) {
        sig.push(f("허용된 서명자", list.join(", ")).wrap());
    }
    y = group(ui, x, y, w, Some("서명"), &sig);

    let mut dep = vec![match &s.deployed_commit {
        Some(c) => f("배포된 커밋", c.clone()).mono().copy(),
        None => f("배포된 커밋", "알 수 없음"),
    }];
    dep.push(f("배포 시각", match &s.deployed_at {
        Some(_) => when(&s.deployed_at),
        None if s.deployed_commit.is_none() => "배포한 적 없음".into(),
        None => "기록 없음 (Signet 설치 전 배포)".into(),
    }));
    let ci = match s.ci.total {
        Some(n) => format!("{} · 검사 {n}개", ci_label(s.ci.state)),
        None => ci_label(s.ci.state).to_string(),
    };
    dep.push(f("CI (참고용)", ci));
    if let Some(wait) = &s.waiting_ci {
        dep.push(f("CI 대기", match wait.as_str() {
            "pending" => "검사가 끝나기를 기다리는 중".to_string(),
            "none" => "검사가 아직 시작되지 않음".to_string(),
            "unknown" => "검사 상태를 알 수 없음".to_string(),
            other => other.to_string(),
        }));
    }
    if s.managed {
        dep.push(f("등록", "앱에서 추가한 스택"));
    }
    if let Some(g) = &s.group {
        dep.push(f("묶음", g.clone()));
    }
    if let Some(ap) = &s.approval {
        let scope = if ap.merges_only() { "병합만 받음" } else { "받음" };
        dep.push(f("승인", match ap.approvers.as_deref().filter(|a| !a.is_empty()) {
            Some(list) => format!("{scope} · 승인자 {}", list.join(", ")),
            None => format!("{scope} · 승인자 admin 계정"),
        }));
    }
    y = group(ui, x, y, w, Some("배포"), &dep);

    let mine: Vec<&Deploy> = app.deploys.iter().filter(|d| d.stack.as_deref() == Some(s.name.as_str())).collect();

    // signet 이 내린 마지막 판정 (v0.4). 기록 목록에 같은 번호가 있으면 거기서 더 가져온다.
    if let Some(ld) = &s.last_deploy {
        let (label, tone) = deploy_result_label(ld.result);
        let rec = mine.iter().find(|d| d.id == ld.id);
        let mut last = vec![f("결과", label).pill(tone)];
        if let Some(r) = &ld.reason {
            last.push(f("사유", r.clone()).wrap());
        }
        if let Some(step) = &ld.failed_step {
            last.push(f("멈춘 단계", step.clone()));
        }
        if let Some(c) = &ld.commit {
            last.push(f("커밋", c.clone()).mono().copy());
        }
        last.push(f("끝난 시각", when(&ld.finished_at)));
        if let Some(d) = rec {
            let took = match (d.started_at.as_deref().and_then(parse_utc), d.finished_at.as_deref().and_then(parse_utc)) {
                (Some(a), Some(b)) if b >= a => Some(fmt_secs((b - a) as f64)),
                _ => None,
            };
            if let Some(took) = took {
                last.push(f("걸린 시간", took));
            }
            if let Some(who) = &d.signer {
                last.push(f("서명한 키", who.clone()));
            }
            if d.manual {
                last.push(f("실행", "서버에서 직접 실행한 배포"));
            }
            if let Some(by) = &d.approved_by {
                let via = match d.approved_via.as_deref() {
                    Some("session") => " · 앱",
                    Some("web") => " · 웹",
                    Some("server") => " · 서버 명령",
                    _ => "",
                };
                last.push(f("승인", format!("{by}{via}")));
            }
            if d.rollback {
                last.push(f("되돌리기", d.rollback_by.clone().unwrap_or_else(|| "이전 배포본으로 되돌림".into())).wrap());
            }
        }
        y = group(ui, x, y, w, Some("마지막 배포"), &last);
        if let Some(d) = rec.filter(|d| !d.steps.is_empty()) {
            let longest = d.steps.iter().filter_map(|st| st.seconds).fold(0.0, f64::max);
            let rows: Vec<Meter> = d
                .steps
                .iter()
                .map(|st| Meter {
                    label: st.name.clone(),
                    value: st.seconds.map(fmt_secs).unwrap_or_default(),
                    frac: if longest > 0.0 { (st.seconds.unwrap_or(0.0) / longest) as f32 } else { 0.0 },
                    tone: match st.ok {
                        Some(true) => Tone::Ok,
                        Some(false) => Tone::Danger,
                        None => Tone::Neutral,
                    },
                    mono: false,
                })
                .collect();
            y = meters(ui, x, y, w, Some("배포 단계"), &rows);
        }
        ui.button_auto(x, y - 6.0, "배포 로그 보기", Btn::Secondary, Action::OpenDeployLog(ld.id.clone()), true);
        y += 26.0 + 24.0;
    }

    let recent: Vec<F> = mine
        .iter()
        .take(5)
        .map(|d| {
            let (result, _) = deploy_result_label(d.result);
            let label = d.finished_at.as_deref().map(fmt_local_str).unwrap_or_else(|| "시각 없음".into());
            let why = d.reason.as_deref().map(|r| format!(" ({r})")).unwrap_or_default();
            f(&label, format!("{}  {} · {result}{why}", short_hash(d.commit.as_deref().unwrap_or("")), d.subject.as_deref().unwrap_or(""))).log(&d.id)
        })
        .collect();
    y = group(ui, x, y, w, Some("최근 배포 기록"), &recent);
    if app.remote_stacks().is_some() {
        ui.button_auto(x, y - 6.0, "스택 제외…", Btn::Secondary, Action::StackRemoveOpen(s.name.clone()), true);
        y += 26.0 + 24.0;
    }
    y
}
