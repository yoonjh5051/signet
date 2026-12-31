//! 스택 요청 창의 흐름: 로그인, 저장소·브랜치 고르기, 요청, 결과 이벤트.

use signet::api::{self, Event, RemoteStacks, RepoList};
use signet::settings;
use signet::util::{iso_utc, now_unix, random_hex, short_hash, Secret};

use crate::net;

use super::{done_event, taken_by, App, EditId, ScrollId, StackDialog, StackPhase, WinKind};

impl App {
    // ── 스택 등록·제외·재배포 ──

    /// 서버가 앱에서 스택을 관리하게 해 두었으면 그 설정.
    pub fn remote_stacks(&self) -> Option<&RemoteStacks> {
        self.status.as_ref().map(|s| &s.remote_stacks).filter(|r| r.enabled)
    }

    /// 재배포 요청을 내놓는가. 0.10 부터는 원격 스택 설정과 관계없이 받는다.
    /// (0.13 서버는 admin 이 아닌 계정에 `remote_stacks` 를 주지 않는다. 배포 담당도 재배포는 한다.)
    pub fn can_redeploy(&self) -> bool {
        self.remote_stacks().is_some() || self.has_controls()
    }

    /// 일시정지·승인·되돌리기 요청을 받는 서버인가 (0.10 부터).
    pub fn has_controls(&self) -> bool {
        self.status.as_ref().is_some_and(|s| s.has_controls())
    }

    /// 창을 연다. 세션은 창마다 새로 받으므로 언제나 로그인부터 한다.
    pub(super) fn stack_open(&mut self, op: net::StackOp, name: Option<String>) {
        use net::StackOp::*;
        let supported = match op {
            Add | Remove => self.remote_stacks().is_some(),
            Redeploy => self.can_redeploy(),
            Pause | Resume | Approve | Reject | Rollback => self.has_controls(),
            // 서버가 `history_blocked` 를 준 스택에만 연다(아래에서 본다).
            AcceptHistory => true,
        };
        if !supported || self.onboard.is_some() || self.stack_dlg.is_some() {
            return;
        }
        let m = WinKind::Main;
        let stack = name.as_ref().and_then(|n| self.status.as_ref()?.stacks.iter().find(|st| &st.name == n));
        let repo = stack.and_then(|st| st.repo.clone()).unwrap_or_default();
        // 승인·거부는 서버가 지금 기다리는 커밋 하나에 대한 것이고, 되돌리기는 서버가 준 목록에서만 고른다.
        let pending = stack.and_then(|st| st.approval.as_ref()).filter(|a| a.pending_commit().is_some());
        // 이력 이어 받기는 서버가 거부한 그 마지막 커밋 하나에 대한 것이다.
        let blocked = stack.and_then(|st| st.history_blocked.as_ref()).and_then(|h| h.commit.clone()).filter(|c| is_sha(c));
        let commit = if op == AcceptHistory { blocked.unwrap_or_default() } else { pending.and_then(|a| a.commit.clone()).unwrap_or_default() };
        let subject = stack.filter(|st| st.github_tip.as_deref() == Some(commit.as_str())).and_then(|st| st.github_tip_subject.clone());
        let approvers = pending.and_then(|a| a.approvers.clone());
        let targets = if op == Rollback && self.status.as_ref().is_some_and(|s| s.remote_rollback) { stack.map(|st| st.rollback_to.clone()).unwrap_or_default() } else { Vec::new() };
        if (matches!(op, Approve | Reject | AcceptHistory) && commit.is_empty()) || (op == Rollback && targets.is_empty()) {
            return;
        }
        for id in [EditId::StackName, EditId::StackBranch, EditId::StackReason, EditId::Password, EditId::Otp] {
            self.set_edit(m, id, "");
        }
        self.scroll.remove(&ScrollId::Repos);
        self.scroll.remove(&ScrollId::Targets);
        let signed = self.status.as_ref().is_some_and(|s| s.signed_stacks());
        self.stack_dlg = Some(StackDialog {
            op,
            name: name.unwrap_or_default(),
            repo,
            phase: StackPhase::Login,
            error: None,
            need_otp: false,
            session: None,
            session_until: 0,
            login_at: 0,
            sent_at: 0,
            repos: Vec::new(),
            repos_note: None,
            selected: None,
            branch: String::new(),
            commit,
            subject,
            approvers,
            target: if targets.len() == 1 { Some(0) } else { None },
            targets,
            approval: None,
            sign_target: None,
            signed,
            // 기본은 컨테이너까지 내리는 것이다. 배포 폴더는 고를 때만 지운다.
            down: signed,
            wipe: false,
        });
        self.focus_edit(m, EditId::User);
        self.invalidate(m);
    }

    pub(super) fn stack_close(&mut self) {
        // 요청을 보내는 중에는 닫지 않는다: 답을 받아야 어떻게 됐는지 알 수 있다.
        if self.stack_dlg.as_ref().is_none_or(|d| matches!(d.phase, StackPhase::LoggingIn | StackPhase::Sending)) {
            return;
        }
        let m = WinKind::Main;
        for id in [EditId::Password, EditId::Otp] {
            self.set_edit(m, id, "");
        }
        // 창을 닫을 때 세션을 끝낸다.
        if let Some(session) = self.stack_dlg.take().and_then(|mut d| d.session.take()) {
            net::end_session(self.net.clone(), session);
        }
        self.net.request_refresh();
        self.invalidate(m);
    }

    fn stack_error(&mut self, phase: StackPhase, e: impl Into<String>) {
        if let Some(d) = &mut self.stack_dlg {
            d.error = Some(e.into());
            d.phase = phase;
        }
        self.invalidate(WinKind::Main);
    }

    pub(super) fn stack_submit(&mut self) {
        let Some(d) = &self.stack_dlg else { return };
        match d.phase {
            StackPhase::Login => self.stack_login(),
            StackPhase::Ready => self.stack_send(),
            StackPhase::LoggingIn | StackPhase::Loading | StackPhase::Sending | StackPhase::Waiting => {}
            _ => self.stack_close(),
        }
    }

    fn stack_login(&mut self) {
        let Some(d) = &self.stack_dlg else { return };
        let need_otp = d.need_otp;
        let m = WinKind::Main;
        let user = self.edit_text(m, EditId::User).trim().to_string();
        let password = Secret::new(self.edit_text(m, EditId::Password));
        let otp = self.edit_text(m, EditId::Otp).trim().to_string();
        if user.is_empty() || password.is_empty() {
            return self.stack_error(StackPhase::Login, "아이디와 비밀번호를 입력하세요.");
        }
        if need_otp && otp.is_empty() {
            return self.stack_error(StackPhase::Login, "OTP 코드를 입력하세요.");
        }
        if let Some(d) = &mut self.stack_dlg {
            d.error = None;
            d.phase = StackPhase::LoggingIn;
            d.login_at = now_unix();
        }
        // 코드는 한 번만 쓸 수 있다. 보낸 코드는 칸에서 지워 같은 코드를 다시 보내지 않게 한다.
        self.set_edit(m, EditId::Otp, "");
        net::login(self.net.clone(), user, password, need_otp.then_some(otp), None);
        self.invalidate(m);
    }

    pub(super) fn on_session(&mut self, r: net::SessionResult) {
        let m = WinKind::Main;
        let Some(d) = &mut self.stack_dlg else {
            // 창이 이미 닫혔다. 받은 세션은 쓰지 않고 바로 끝낸다.
            if let net::SessionResult::Ok { session, .. } = r {
                net::end_session(self.net.clone(), session);
            }
            return;
        };
        match r {
            // 이 계정의 역할로 할 수 없는 일이면 보내지 않는다. 다른 계정으로 로그인할 수 있게 로그인 창에 둔다.
            net::SessionResult::Ok { session, account, role, can, .. }
                if !d.op.allowed(can)
                    || (matches!(d.op, net::StackOp::Approve | net::StackOp::Reject) && !signet::api::may_approve(d.approvers.as_deref(), account.as_deref(), role.as_deref())) =>
            {
                net::end_session(self.net.clone(), session);
                self.set_edit(m, EditId::Password, "");
                self.stack_error(StackPhase::Login, net::stack_error_text("forbidden"));
                self.focus_edit(m, EditId::User);
            }
            net::SessionResult::Ok { session, expires_in, .. } => {
                d.session = Some(session);
                d.session_until = now_unix() + expires_in as i64;
                d.error = None;
                d.need_otp = false;
                let (adding, pausing, since) = (d.op == net::StackOp::Add, d.op == net::StackOp::Pause, d.login_at - 2);
                d.phase = if adding { StackPhase::Loading } else { StackPhase::Ready };
                self.set_edit(m, EditId::Password, "");
                if adding {
                    // 로그인하면 서버가 저장소 목록을 새로 받아 온다. 그 목록이 올 때까지 기다린다.
                    net::fetch_repos(self.net.clone(), since);
                }
                if pausing {
                    self.focus_edit(m, EditId::StackReason);
                }
            }
            net::SessionResult::OtpRequired => {
                d.need_otp = true;
                d.error = None;
                d.phase = StackPhase::Login;
                self.focus_edit(m, EditId::Otp);
            }
            net::SessionResult::Rejected(code) => {
                // OTP 코드만 다시 물을 때는 비밀번호를 남긴다. 그 밖에는 칸에서 지우고 다시 입력받는다(관리 화면과 같다).
                let otp_only = code == "otp_invalid" || code == "otp_locked";
                if !otp_only {
                    self.set_edit(m, EditId::Password, "");
                }
                self.stack_error(StackPhase::Login, net::stack_error_text(&code));
                self.focus_edit(m, if otp_only { EditId::Otp } else { EditId::Password });
            }
            net::SessionResult::Failed(e) => {
                self.set_edit(m, EditId::Password, "");
                self.stack_error(StackPhase::Login, format!("로그인하지 못했습니다. {e}"));
            }
        }
        self.invalidate(m);
    }

    pub(super) fn on_repos(&mut self, r: Result<Box<RepoList>, String>) {
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Loading {
            return;
        }
        d.selected = None;
        d.phase = StackPhase::Ready;
        match r {
            Ok(list) => {
                d.repos_note = match list.error.as_deref() {
                    None => None,
                    Some("not_ready") => Some("서버가 아직 저장소 목록을 받아 오지 못했습니다. 잠시 후 다시 열어 보세요.".into()),
                    Some(_) => Some("GitHub에서 목록을 새로 받지 못했습니다. 전에 받은 목록입니다.".into()),
                };
                d.repos = list.repos;
            }
            Err(e) => {
                d.repos = Vec::new();
                d.repos_note = Some(format!("저장소 목록을 받지 못했습니다. {e}"));
            }
        }
        self.invalidate(WinKind::Main);
    }

    /// 스택 이름 칸을 지금 고른 저장소·브랜치의 기본값으로 채운다.
    fn stack_fill_name(&mut self) {
        let Some(d) = &self.stack_dlg else { return };
        let Some(repo) = d.picked() else { return };
        let branch = if repo.branches.is_some() { d.branch.clone() } else { repo.default_branch.clone().unwrap_or_else(|| "main".into()) };
        let name = settings::default_stack_name(&repo.name, &branch, !repo.stacks.is_empty());
        self.set_edit(WinKind::Main, EditId::StackName, &name);
    }

    pub(super) fn stack_pick_repo(&mut self, i: usize) {
        let m = WinKind::Main;
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Ready || d.op != net::StackOp::Add || d.selected == Some(i) {
            return;
        }
        let Some(repo) = d.repos.get(i) else { return };
        d.selected = Some(i);
        d.error = None;
        // 아직 등록되지 않은 첫 브랜치를 고른다 (기본 브랜치가 맨 앞이다).
        let known = repo.branches.clone();
        let default = repo.default_branch.clone().unwrap_or_else(|| "main".into());
        d.branch = match &known {
            Some(list) => list.iter().find(|b| taken_by(repo, b).is_none()).or(list.first()).cloned().unwrap_or_default(),
            None => String::new(),
        };
        if known.is_none() {
            // 서버가 이 저장소의 브랜치를 읽지 못한다: 기본 브랜치를 채우고 직접 입력도 받는다.
            self.set_edit(m, EditId::StackBranch, &default);
        }
        self.stack_fill_name();
        self.invalidate(m);
    }

    pub(super) fn stack_pick_target(&mut self, i: usize) {
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Ready || d.op != net::StackOp::Rollback || i >= d.targets.len() {
            return;
        }
        d.target = Some(i);
        d.error = None;
        self.invalidate(WinKind::Main);
    }

    /// 제외 창의 선택. 폴더를 지우려면 컨테이너부터 내려야 하므로 둘을 맞춘다.
    pub(super) fn stack_toggle_cleanup(&mut self, wipe: bool) {
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Ready || d.op != net::StackOp::Remove || !d.signed {
            return;
        }
        if wipe {
            d.wipe = !d.wipe;
            d.down |= d.wipe;
        } else {
            d.down = !d.down;
            d.wipe &= d.down;
        }
        d.error = None;
        self.invalidate(WinKind::Main);
    }

    pub(super) fn stack_pick_branch(&mut self, branch: String) {
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Ready || d.picked().is_none_or(|r| taken_by(r, &branch).is_some()) {
            return;
        }
        d.branch = branch;
        d.error = None;
        self.stack_fill_name();
        self.invalidate(WinKind::Main);
    }

    fn stack_send(&mut self) {
        let m = WinKind::Main;
        let Some(d) = &self.stack_dlg else { return };
        let op = d.op;
        // 세션은 10분이다. 지났으면 보내지 않고 다시 로그인하게 한다.
        let Some(session) = d.session.as_ref().filter(|_| now_unix() < d.session_until).map(|s| s.duplicate()) else {
            return self.stack_relogin();
        };
        let mut args = net::StackArgs::default();
        match op {
            net::StackOp::Pause => {
                let reason: String = self.edit_text(m, EditId::StackReason).trim().chars().filter(|c| !c.is_control()).take(200).collect();
                args.reason = Some(reason).filter(|r| !r.is_empty());
            }
            net::StackOp::Approve | net::StackOp::Reject => args.commit = Some(d.commit.clone()),
            net::StackOp::Rollback => {
                let Some(t) = d.target.and_then(|i| d.targets.get(i)) else {
                    return self.stack_error(StackPhase::Ready, "되돌릴 배포본을 고르세요.");
                };
                args.commit = Some(t.commit.clone());
            }
            net::StackOp::AcceptHistory => args.commit = Some(d.commit.clone()),
            net::StackOp::Remove if d.signed => args.cleanup = Some(d.cleanup()),
            _ => {}
        }
        let (name, repo, branch) = if op == net::StackOp::Add {
            let Some(r) = d.picked() else {
                return self.stack_error(StackPhase::Ready, "저장소를 고르세요.");
            };
            let branch = if r.branches.is_some() { d.branch.clone() } else { self.edit_text(m, EditId::StackBranch).trim().to_string() };
            let name = self.edit_text(m, EditId::StackName).trim().to_string();
            if !settings::valid_repo(&r.full_name) {
                return self.stack_error(StackPhase::Ready, net::stack_error_text("invalid_repo"));
            }
            if !settings::valid_branch(&branch) {
                return self.stack_error(StackPhase::Ready, "브랜치를 고르거나 입력하세요.");
            }
            if let Some(stack) = taken_by(r, &branch) {
                return self.stack_error(StackPhase::Ready, format!("이 브랜치는 이미 {stack} 스택으로 등록돼 있습니다."));
            }
            if !settings::valid_stack_name(&name) {
                return self.stack_error(StackPhase::Ready, net::stack_error_text("invalid_name"));
            }
            (name, Some(r.full_name.clone()), Some(branch))
        } else {
            (d.name.clone(), None, None)
        };
        // 서명한 승인이 필요한 요청: 승인을 먼저 받는다. 서명이 끝나면 `stack_signed` 가 이 함수를 다시 부른다.
        // 승인은 고른 것(이름·저장소·브랜치, 정리할 것)을 가리키므로, 서명한 뒤에 그것이 바뀌었으면 새로 서명한다.
        let sign: Option<(&str, String, &str, &'static str, String)> = match op {
            net::StackOp::AcceptHistory => Some((
                "history_accept",
                api::history_target(&name, &d.commit),
                "이력 이어 받기",
                "바뀐 이력을 이어 받습니다",
                format!("{name} · {}", short_hash(&d.commit)),
            )),
            net::StackOp::Add if d.signed => {
                let (r, b) = (repo.as_deref().unwrap_or_default(), branch.as_deref().unwrap_or_default());
                Some(("stack_add", api::stack_add_target(&name, r, b), "스택 추가", "스택을 추가합니다", format!("{name} · {r} ({b})")))
            }
            net::StackOp::Remove if d.signed => {
                let what = match d.cleanup() {
                    "all" => "컨테이너를 내리고 배포 폴더를 지움",
                    "containers" => "컨테이너를 내림",
                    _ => "자동 배포만 멈춤",
                };
                Some(("stack_remove", api::stack_remove_target(&name, d.cleanup()), "스택 제외", "스택을 제외합니다", format!("{name} · {what}")))
            }
            _ => None,
        };
        if let Some((action, target, what, title, shown)) = sign {
            match d.approval.as_ref().filter(|_| d.sign_target.as_deref() == Some(target.as_str())) {
                Some(a) => args.approval = Some(a.clone()),
                None => return self.stack_sign(name, action, target, what, title, shown),
            }
        }
        if let Some(d) = &mut self.stack_dlg {
            d.name = name.clone();
            if let Some(r) = &repo {
                d.repo = r.clone();
            }
            d.error = None;
            d.phase = StackPhase::Sending;
            // 승인은 한 번만 쓸 수 있다(nonce). 거부되면 다시 서명한다.
            d.approval = None;
            d.sign_target = None;
        }
        args.repo = repo;
        args.branch = branch;
        net::stack_request(self.net.clone(), op, session, name, args);
        self.invalidate(m);
    }

    /// 스택 요청의 승인 서명 창을 띄운다 (명세 6.3·6.4·6.15: `stack_add`·`stack_remove`·`history_accept`).
    fn stack_sign(&mut self, name: String, action: &str, target: String, what: &str, title: &'static str, shown: String) {
        let server_id = self.status.as_ref().and_then(|s| s.server_id.clone()).unwrap_or_default();
        if let Err(why) = self.approve_key_blocker(&server_id) {
            return self.stack_error(StackPhase::Ready, why);
        }
        let Some(d) = &mut self.stack_dlg else { return };
        d.approval = None;
        d.sign_target = Some(target.clone());
        d.error = None;
        let issued = now_unix();
        let payload = api::approval_payload(&server_id, action, &target, &random_hex(16), &iso_utc(issued + crate::manage::APPROVE_TTL_SECS));
        let purpose = crate::manage::ApproveFor::Stack { name, target, title };
        let server = self.server_label();
        self.open_approve(crate::manage::ApproveJob { purpose, payload, issued, what: what.into(), target: shown, fp: None, server });
    }

    /// 스택 요청의 승인 서명이 끝났다. 붙여서 보낸다. 그 승인을 청한 창에서만 쓴다.
    pub(crate) fn stack_signed(&mut self, name: &str, target: &str, approval: serde_json::Value) {
        match self.stack_dlg.as_mut().filter(|d| d.awaits_approval(target)) {
            Some(d) => {
                d.approval = Some(approval);
                self.stack_send();
            }
            // 서명하는 사이에 창을 닫았거나 로그인이 끝났다. 보내지 않은 것을 알린다.
            None => self.tell_unsent(format!("{name}: 서명하는 사이에 요청 창이 닫히거나 로그인이 끝나 요청을 보내지 않았습니다. 다시 하세요.")),
        }
    }

    pub(crate) fn stack_sign_failed(&mut self, name: &str, target: &str, why: String) {
        if self.stack_dlg.as_ref().is_some_and(|d| d.awaits_approval(target)) {
            self.stack_error(StackPhase::Ready, why);
        } else {
            self.tell_unsent(format!("{name}: {why}"));
        }
    }

    /// 창이 없어 알릴 곳이 없는 일. 주 창이 가려져 있어도 보이게 트레이로도 알린다.
    fn tell_unsent(&mut self, text: String) {
        self.toast(&text);
        self.tray.notify("요청을 보내지 않았습니다", &text, crate::tray::Level::Warning);
    }

    /// 세션이 없거나 만료됐다: 로그인 창으로 돌아간다.
    fn stack_relogin(&mut self) {
        let m = WinKind::Main;
        if let Some(d) = &mut self.stack_dlg {
            d.session = None;
            d.need_otp = false;
            // 서명한 승인은 5분만 쓸 수 있다. 로그인을 다시 하는 동안 지나므로 새로 서명한다.
            d.approval = None;
            d.sign_target = None;
        }
        self.set_edit(m, EditId::Password, "");
        self.set_edit(m, EditId::Otp, "");
        self.stack_error(StackPhase::Login, net::stack_error_text("session_required"));
        self.focus_edit(m, EditId::Password);
    }

    pub(super) fn on_stack_request(&mut self, r: net::StackResult) {
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Sending {
            return;
        }
        match r {
            net::StackResult::Accepted => {
                // 접수일 뿐이다. 등록·제외의 결과는 이벤트로 확인한다.
                d.sent_at = now_unix();
                d.phase = if d.op.has_result() { StackPhase::Waiting } else { StackPhase::Requested };
                self.net.request_refresh();
            }
            net::StackResult::Rejected(code) if code == "session_required" => self.stack_relogin(),
            net::StackResult::Rejected(code) => self.stack_error(StackPhase::Ready, net::stack_error_text(&code)),
            net::StackResult::Failed(e) => self.stack_error(StackPhase::Ready, format!("요청하지 못했습니다. {e}")),
        }
        self.invalidate(WinKind::Main);
    }

    /// 새로 온 이벤트 중에 기다리던 스택 요청의 결과가 있는지 본다.
    pub(super) fn stack_result(&mut self, events: &[Event]) {
        let Some(d) = &mut self.stack_dlg else { return };
        if d.phase != StackPhase::Waiting {
            return;
        }
        for e in events {
            let mine = e.extra_str("stack") == Some(d.name.as_str());
            match e.kind.as_str() {
                "stack_added" if mine && d.op == net::StackOp::Add => {
                    let deploy_key = e.extra_str("deploy_key").filter(|k| !k.trim().is_empty()).map(str::to_string);
                    d.phase = StackPhase::Added { title: e.title.clone(), deploy_key };
                }
                "stack_removed" if mine && d.op == net::StackOp::Remove => d.phase = StackPhase::Removed,
                kind if mine && done_event(d.op) == Some(kind) => d.phase = StackPhase::Done { title: e.title.clone() },
                // 다른 스택의 요청이 거부된 것은 넘긴다. 사유는 서버가 준 대로 보여 준다.
                "stack_rejected" | "approval_rejected" | "rollback_rejected" if e.is_about("stack", &d.name) => {
                    d.error = Some(if e.detail.is_empty() { e.title.clone() } else { e.detail.clone() });
                    d.phase = StackPhase::Ready;
                }
                _ => continue,
            }
            break;
        }
    }
}

fn is_sha(s: &str) -> bool {
    s.len() == 40 && s.bytes().all(|b| b.is_ascii_hexdigit())
}
