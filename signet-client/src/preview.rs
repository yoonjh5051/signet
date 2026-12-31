//! 개발용 미리 보기: `signet --preview <폴더>` (디버그 빌드에만 있다).
//!
//! 앱을 띄우지 않고 화면과 아이콘을 예시 데이터로 그려 그림 파일(`.raw`)로 남긴다. 상태·배포·알림은
//! `docs/examples` 의 응답 예시를 읽고, 그 시각을 지금 기준으로 옮겨서 "N분 전" 이 자연스럽게 나오게 한다.
//! README 의 앱 사진(`docs/images`)은 이것으로 찍는다(`app-*.raw`, 1180×860).
//! 이미 떠 있는 Signet 과 부딪치지 않고, 서버에 연결하지 않으며, 설정도 저장하지 않는다.

use std::path::Path;

use serde_json::Value;
use signet::api::{AccountInfo, AccountList, Deploy, DeployList, EventBatch, ManageCan, ManageMe, OtpBegin, RepoList, SignerList, Status};
use signet::signlog::{Kind, Outcome, SignRecord};
use signet::sshkey::KeyInfo;
use signet::util::{iso_utc, now_unix, parse_utc, Secret};

use crate::app::{Alert, App, Conn, DeployLogView, LogState, Prompt, StackDialog, View};
use crate::gfx::{self, rgb, Gfx, Rect, Theme, BRAND, BRAND_DARK};
use crate::tray::Tray;
use crate::views;
use crate::win::{self, Handle};

const W: i32 = 1180;
const H: i32 = 860;

fn me(admin: bool, otp_set: bool) -> ManageMe {
    ManageMe {
        account: Some(if admin { "admin" } else { "dev-kim" }.into()),
        role: Some(if admin { "admin" } else { "deployer" }.into()),
        otp: otp_set,
        otp_required: false,
        otp_set,
        repos: if admin { None } else { Some(vec!["acme/shop".into(), "acme/api".into()]) },
        can: ManageCan { redeploy: true, stacks: admin, accounts: admin },
        remote_admin: Some(true),
        rollback: Some(true),
        server_id: Some("0123456789abcdef0123456789abcdef".into()),
    }
}

fn acct(name: &str, role: &str, otp: bool, repos: Option<Vec<String>>, me: bool) -> AccountInfo {
    AccountInfo { name: name.into(), role: Some(role.into()), otp, repos, created_at: Some("2026-12-01T03:00:00Z".into()), me }
}

/// 찾는 무늬가 세 귀퉁이에 있는 25×25 예시 QR (읽히지는 않는다).
fn fake_qr() -> Vec<String> {
    let n = 25;
    let finder = |x: usize, y: usize| -> Option<bool> {
        for (ox, oy) in [(0, 0), (n - 7, 0), (0, n - 7)] {
            if (ox..ox + 7).contains(&x) && (oy..oy + 7).contains(&y) {
                let (dx, dy) = (x - ox, y - oy);
                let edge = dx == 0 || dy == 0 || dx == 6 || dy == 6;
                let core = (2..5).contains(&dx) && (2..5).contains(&dy);
                return Some(edge || core);
            }
        }
        None
    };
    (0..n)
        .map(|y| (0..n).map(|x| if finder(x, y).unwrap_or((x * 7 + y * 13 + x * y) % 5 < 2) { '1' } else { '0' }).collect())
        .collect()
}

fn shot(gfx: &mut Gfx, app: &App, theme: Theme, dir: &Path, name: &str) {
    let path = dir.join(format!("{name}.raw"));
    let draw = |ui: &mut crate::gfx::Ui| if app.onboard.is_some() { crate::dialogs::onboard(ui, app) } else { views::main(ui, app) };
    if let Err(e) = gfx::render_raw(gfx, W, H, theme, &path, draw) {
        eprintln!("{name}: {e}");
    }
}

pub fn run(dir: &str) {
    win::init();
    let Ok(mut gfx) = Gfx::new() else { return };
    let dir = Path::new(dir);
    let _ = std::fs::create_dir_all(dir);
    // 평소 쓰는 설정·상태를 읽지도 쓰지도 않는다: 빈 테스트 폴더를 쓴다. 그래서 그림에 이 PC 의 기기 이름이나
    // 서버 주소가 실리지 않고, 고정된 서버 주소를 맞추느라 settings.json 을 고쳐 쓰는 일도 없다.
    let home = dir.join("home");
    let _ = std::fs::create_dir_all(&home);
    std::env::set_var("SIGNET_HOME", &home);
    for (theme, sfx) in [(Theme::light(), "light"), (Theme::dark(), "dark")] {
        // 아이콘: 크기별로 파란 표식 (밝게·어둡게)과 잠긴 회색.
        let _ = gfx::render_raw(&mut gfx, 360, 120, theme, &dir.join(format!("icons-{sfx}.raw")), |ui| {
            let mut x = 12.0;
            for s in [16.0, 24.0, 32.0, 48.0, 64.0] {
                ui.mark(Rect::new(x, 10.0, s, s), rgb(BRAND));
                ui.mark(Rect::new(x, 10.0 + 70.0 - s / 2.0 + 10.0, s, s), rgb(BRAND_DARK));
                x += s + 14.0;
            }
            ui.mark(Rect::new(x, 10.0, 32.0, 32.0), rgb(0x6B7482));
        });

        // 실행 파일 아이콘의 재료: 크기마다 투명 바탕에 파란 표식 (assets/signet.ico 를 만들 때 쓴다).
        if sfx == "light" {
            for s in [16, 20, 24, 32, 40, 48, 64, 256] {
                let path = dir.join(format!("ico-{s}.raw"));
                let _ = gfx::render_raw_on(&mut gfx, s, s, theme, crate::gfx::Color(0.0, 0.0, 0.0, 0.0), &path, |ui| {
                    ui.mark(Rect::new(0.0, 0.0, s as f32, s as f32), rgb(BRAND));
                });
            }
            // macOS 앱 아이콘의 재료 (assets/signet.icns). macOS 의 아이콘 규격대로 1024 중 824 를 채우고 둘레를 비운다.
            for s in [16, 32, 64, 128, 256, 512, 1024] {
                let path = dir.join(format!("icns-{s}.raw"));
                let _ = gfx::render_raw_on(&mut gfx, s, s, theme, crate::gfx::Color(0.0, 0.0, 0.0, 0.0), &path, |ui| {
                    let side = s as f32 * 824.0 / 1024.0;
                    let at = (s as f32 - side) / 2.0;
                    ui.mark(Rect::new(at, at, side, side), rgb(BRAND));
                });
            }
        }

        let tray = Tray::new(Handle::default(), &mut gfx, theme);
        let mut app = App::new([None, None, None], tray, theme);
        app.onboard = None;
        app.view = View::Manage;
        if app.settings.server_url.is_empty() {
            app.settings.server_url = "https://ops.example.test".into();
        }
        shot(&mut gfx, &app, theme, dir, &format!("1-login-{sfx}"));
        app.manage.need_otp = true;
        app.manage.error = Some("코드가 틀렸거나 이미 사용한 코드입니다. 새 코드가 나오면 다시 입력하세요.".into());
        shot(&mut gfx, &app, theme, dir, &format!("2-login-otp-{sfx}"));

        app.manage.preview_login(me(true, false));
        shot(&mut gfx, &app, theme, dir, &format!("3-me-admin-{sfx}"));
        app.manage.otp_setup = Some(OtpBegin { secret: Some("JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP".into()), uri: None, qr: fake_qr() });
        shot(&mut gfx, &app, theme, dir, &format!("4-me-otp-setup-{sfx}"));
        app.manage.otp_setup = None;
        app.manage.preview_login(me(false, true));
        app.manage.notice = Some((crate::manage::NoticeKind::Ok, "비밀번호를 바꿨습니다. 다음 로그인부터 새 비밀번호를 쓰세요.".into()));
        shot(&mut gfx, &app, theme, dir, &format!("5-me-user-{sfx}"));

        // OTP 필수 서버에 OTP 없이 로그인한 관리자: 내 계정만 열리고 OTP 를 켜라고 이끈다.
        app.manage.notice = None;
        let mut setup = me(true, false);
        setup.otp_required = true;
        app.manage.preview_login(setup);
        shot(&mut gfx, &app, theme, dir, &format!("5b-me-setup-{sfx}"));

        // 계정 탭: 목록, 펼친 계정(저장소 고르기), 추가.
        app.manage.notice = None;
        app.manage.preview_login(me(true, true));
        app.manage.tab = crate::manage::Tab::Accounts;
        app.manage.accounts = Some(AccountList {
            accounts: vec![
                acct("admin", "admin", true, None, true),
                acct("dev-kim", "deployer", true, Some(vec!["acme/shop".into(), "acme/api".into()]), false),
                acct("viewer-lee", "viewer", false, Some(vec!["acme/shop".into()]), false),
                acct("ops-park", "deployer", false, None, false),
            ],
            max: Some(20),
        });
        app.manage.repo_names = Some(Ok(vec!["acme/api".into(), "acme/shop".into(), "acme/web".into(), "acme/worker".into()]));
        shot(&mut gfx, &app, theme, dir, &format!("6-accounts-{sfx}"));
        app.manage.acct = Some("dev-kim".into());
        app.manage.acct_repos = Some(vec!["acme/shop".into(), "acme/api".into()]);
        app.manage.add_role = Some("deployer");
        shot(&mut gfx, &app, theme, dir, &format!("7-accounts-open-{sfx}"));
        // 자기 계정: 비밀번호 재설정·OTP 해제·삭제를 내놓지 않는다 (서버 0.13, `400 self`).
        app.manage.acct = Some("admin".into());
        app.manage.acct_repos = None;
        shot(&mut gfx, &app, theme, dir, &format!("7b-accounts-self-{sfx}"));
        app.manage.acct = None;
        // 서버 설정: OTP 필수 하나만 (서명 키 승인은 끌 수 없어 감춘다).
        app.manage.tab = crate::manage::Tab::Server;
        app.manage.settings = Some(signet::api::ManageSettings { signer_approval: true, require_otp: true });
        shot(&mut gfx, &app, theme, dir, &format!("7c-server-{sfx}"));
        app.manage.tab = crate::manage::Tab::Me;

        // 필요한 프로그램: OpenSSH 없음 + git 옛 버전, 그리고 다 있음.
        use signet::deps::{Health, Report, Tool};
        let bad = Report {
            git: Tool { health: Health::TooOld, path: None, version: Some("2.30.1".into()) },
            ssh: Tool { health: Health::Missing, path: None, version: None },
            winget: true,
        };
        let good = Report {
            git: Tool { health: Health::Ok, path: None, version: Some("2.47.1".into()) },
            ssh: Tool { health: Health::Ok, path: Some(r"C:\Windows\System32\OpenSSH\ssh-keygen.exe".into()), version: Some("9.5p1".into()) },
            winget: true,
        };
        app.view = View::Settings;
        app.deps = Some(bad.clone());
        shot(&mut gfx, &app, theme, dir, &format!("8-settings-deps-{sfx}"));
        app.deps = Some(good);
        shot(&mut gfx, &app, theme, dir, &format!("9-settings-ok-{sfx}"));
        app.deps = Some(bad);
        app.onboard = Some(app.new_onboard(crate::app::ObStep::Key, false));
        shot(&mut gfx, &app, theme, dir, &format!("10-onboard-deps-{sfx}"));
        app.onboard = None;
        app.deps = None;

        // 서버 등록 단계: 주소가 정해져 있으면 입력 칸 대신 어디에 등록하는지만.
        app.settings.server_url = "https://example.com/ops/v1".into();
        let mut ob = app.new_onboard(crate::app::ObStep::Enroll, true);
        ob.ask_server = false;
        app.onboard = Some(ob);
        shot(&mut gfx, &app, theme, dir, &format!("11-enroll-fixed-{sfx}"));
        app.onboard = None;
        app.view = View::Manage;
    }
    app_screens(&mut gfx, dir);
}

// ───────────────────────── README 의 앱 사진 ─────────────────────────

const EXAMPLES: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../docs/examples/");

/// 값 안의 UTC 시각 문자열을 모두 `delta` 초 옮긴다.
fn shift(v: &mut Value, delta: i64) {
    match v {
        Value::String(s) => {
            if s.len() == 20 && s.ends_with('Z') {
                if let Some(t) = parse_utc(s) {
                    *s = iso_utc(t + delta);
                }
            }
        }
        Value::Array(a) => a.iter_mut().for_each(|x| shift(x, delta)),
        Value::Object(o) => o.values_mut().for_each(|x| shift(x, delta)),
        _ => {}
    }
}

fn example_value(name: &str) -> Value {
    let text = std::fs::read_to_string(format!("{EXAMPLES}{name}")).unwrap_or_default();
    serde_json::from_str(&text).unwrap_or(Value::Null)
}

fn example<T: serde::de::DeserializeOwned + Default>(name: &str, delta: i64) -> T {
    let mut v = example_value(name);
    shift(&mut v, delta);
    serde_json::from_value(v).unwrap_or_else(|e| {
        eprintln!("{name}: {e}");
        T::default()
    })
}

/// 예시 데이터를 채운 앱: 키가 풀려 있고, 서버에 붙어 있다.
fn sample_app(gfx: &mut Gfx, theme: Theme) -> App {
    let now = now_unix();
    let st = example_value("status.json");
    let delta = now - 40 - st.get("generated_at").and_then(|v| v.as_str()).and_then(parse_utc).unwrap_or(now);

    let tray = Tray::new(Handle::default(), gfx, theme);
    let mut app = App::new([None, None, None], tray, theme);
    app.onboard = None;
    app.settings.device_name = "desk-pc".into();
    app.settings.server_url = "https://example.com/ops/v1".into();
    app.conn = Conn::Online;
    app.status = Some(example::<Status>("status.json", delta));
    app.deploys = example::<DeployList>("deploys.json", delta).deploys;
    app.signers = Some(example::<SignerList>("signers.json", delta).signers);

    // 알림: 예시 파일 여럿을 모아 시각 순서로 번호를 다시 매긴다. 가장 늦은 이벤트가 몇 분 전이 되게 옮긴다.
    let mut events = Vec::new();
    for f in ["events.json", "events-signer-added.json", "events-stack.json", "events-deploy.json", "events-stack-paused.json"] {
        events.extend(example::<EventBatch>(f, 0).events);
    }
    events.sort_by_key(|e| parse_utc(&e.at).unwrap_or(0));
    let last = events.last().and_then(|e| parse_utc(&e.at)).unwrap_or(now);
    for (i, e) in events.iter_mut().enumerate() {
        e.id = format!("{:06}", i + 1);
        e.at = iso_utc(parse_utc(&e.at).unwrap_or(last) + now - 420 - last);
    }
    app.state.seen_event = events.iter().rev().nth(2).map(|e| e.id.clone());
    app.state.events = events;

    // 서명 키: 예시의 alice 키. 비밀 키 파일은 없다(그림만 그린다).
    let fp = app.signers.as_ref().and_then(|s| s.first()).map(|s| s.fingerprint.clone()).unwrap_or_default();
    app.key = Some(KeyInfo {
        fingerprint: fp.clone(),
        key_type: "ssh-ed25519".into(),
        comment: "desk-pc".into(),
        public_line: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleExampleExampleExampleExampleExample desk-pc".into(),
    });
    app.settings.key_path = r"C:\Users\alice\.ssh\id_ed25519".into();
    app.settings.auto_lock_minutes = 60;
    app.settings.lock_on_session_lock = true;
    app.settings.lock_on_sleep = true;
    app.vault.unlock(Secret::new("preview".into()), 0);
    app.last_use = now - 300;
    // git 은 이 앱의 서명 중계 프로그램을 쓰도록 등록돼 있고, 자동 서명이 켜져 있다.
    let relay = signet::paths::to_git_path(&signet::paths::relay_exe());
    app.settings.git.global = Some(signet::settings::Registration { previous: None, program: relay.clone() });
    app.git.loaded = true;
    app.git.available = true;
    app.git.global_program = Some(relay);
    app.git.format = Some("ssh".into());
    app.git.signing_key = Some(format!("{}.pub", app.settings.key_path));
    app.git.commit_sign = Some("true".into());
    app.git.tag_sign = Some("true".into());

    // 서명 기록: 스택의 마지막 커밋들(이 PC 에서 서명한 것)과 그 밖의 것 몇 개.
    let tips: Vec<(String, String, String, String)> = app
        .status
        .iter()
        .flat_map(|s| s.stacks.iter())
        .filter_map(|s| Some((s.repo.clone()?, s.branch.clone().unwrap_or_default(), s.github_tip.clone()?, s.github_tip_subject.clone().unwrap_or_default())))
        .collect();
    app.signed = tips.iter().map(|t| t.2.clone()).collect();
    let rec = |ago: i64, repo: &str, branch: &str, kind: Kind, subject: &str, object: Option<&str>, outcome: Outcome| SignRecord {
        at: iso_utc(now - ago),
        repo: repo.into(),
        branch: Some(branch.into()),
        kind,
        subject: subject.into(),
        object: object.map(str::to_string),
        fingerprint: Some(fp.clone()),
        outcome,
    };
    let mut log = vec![
        rec(86400 * 3, "octocat/shop", "dev", Kind::Tag, "v1.4.0", Some("9c2e4a6b8d0f1e3c5a7b9d1f3e5c7a9b1d3f5e7c"), Outcome::Signed),
        rec(9000, "octocat/shop", "main", Kind::Commit, "결제 화면 정리", None, Outcome::Denied),
    ];
    for (i, (repo, branch, tip, subject)) in tips.iter().enumerate().rev() {
        log.push(rec(1500 + 3600 * i as i64, repo, branch, Kind::Commit, subject, Some(tip), Outcome::Signed));
    }
    log.sort_by(|a, b| a.at.cmp(&b.at));
    app.sign_log = log;
    app
}

fn shot_with(gfx: &mut Gfx, w: i32, h: i32, theme: Theme, dir: &Path, name: &str, draw: impl FnOnce(&mut crate::gfx::Ui)) {
    if let Err(e) = gfx::render_raw(gfx, w, h, theme, &dir.join(format!("{name}.raw")), draw) {
        eprintln!("{name}: {e}");
    }
}

fn app_screens(gfx: &mut Gfx, dir: &Path) {
    for (theme, sfx) in [(Theme::light(), ""), (Theme::dark(), "-dark")] {
        let mut app = sample_app(gfx, theme);
        app.view = View::Overview;
        shot(gfx, &app, theme, dir, &format!("app-overview{sfx}"));
    }
    let theme = Theme::light();
    let mut app = sample_app(gfx, theme);

    // 배포: 스택마다 (목록과 상세).
    app.view = View::Stacks;
    let n = app.status.as_ref().map_or(0, |s| s.stacks.len());
    for i in 0..n {
        app.selected.insert(View::Stacks, i);
        shot(gfx, &app, theme, dir, &format!("app-deploy-{i}"));
    }
    app.selected.insert(View::Stacks, 0);
    // 배포 단계의 시간 막대가 보이게 상세를 아래로 내린 것: 스택마다 몇 군데.
    for i in 0..n {
        app.selected.insert(View::Stacks, i);
        for off in [1000.0, 1150.0] {
            let mut input = crate::gfx::Input::default();
            input.scroll.insert(crate::app::ScrollId::Detail, off);
            let path = dir.join(format!("app-deploy-{i}-{off}.raw"));
            let theme = app.theme;
            let _ = gfx::render_raw_input(gfx, W, H, theme, theme.bg, input, &path, |ui| views::main(ui, &app));
        }
    }
    app.selected.insert(View::Stacks, 0);

    // 배포 로그: 짧은 것, 서버가 앞을 자른 긴 것의 처음과 끝.
    let deploy = app.deploys.first().cloned().unwrap_or_default();
    for (name, n, off) in [("app-log", 12, 0.0), ("app-log-long", 1500, 0.0), ("app-log-end", 1500, 26_400.0)] {
        let log: String = (0..n).map(|i| if i % 40 == 0 { "12:00:00 ── 이미지 빌드\n".into() } else { format!("12:00:{:02} #{i} transferring context: 2.05kB done\n", i % 60) }).collect();
        let id = deploy.id.clone();
        app.deploy_log = Some(DeployLogView { id, state: LogState::Loaded(Box::new(Deploy { log: Some(log), ..deploy.clone() })) });
        let mut input = crate::gfx::Input { mouse: (off > 0.0).then_some((W as f32 - 6.0, 400.0)), ..Default::default() };
        input.scroll.insert(crate::app::ScrollId::Detail, off);
        let _ = gfx::render_raw_input(gfx, W, H, theme, theme.bg, input, &dir.join(format!("{name}.raw")), |ui| views::main(ui, &app));
    }
    app.deploy_log = None;

    // 알림: 이벤트마다.
    app.view = View::Events;
    let n = app.state.events.len();
    for i in 0..n {
        app.selected.insert(View::Events, i);
        shot(gfx, &app, theme, dir, &format!("app-alerts-{i}"));
    }

    // 서명 기록.
    app.view = View::SignLog;
    for i in 0..app.sign_log.len() {
        app.selected.insert(View::SignLog, i);
        shot(gfx, &app, theme, dir, &format!("app-signlog-{i}"));
    }

    // 서명 키, 설정.
    app.view = View::Keys;
    shot(gfx, &app, theme, dir, "app-keys");
    app.view = View::Settings;
    app.deps = Some(signet::deps::Report {
        git: signet::deps::Tool { health: signet::deps::Health::Ok, path: None, version: Some("2.47.1".into()) },
        ssh: signet::deps::Tool { health: signet::deps::Health::Ok, path: None, version: Some("9.5p1".into()) },
        winget: true,
    });
    shot(gfx, &app, theme, dir, "app-settings");

    // 서버 등록(첫 실행 안내).
    app.view = View::Overview;
    let mut ob = app.new_onboard(crate::app::ObStep::Enroll, false);
    ob.ask_server = false;
    app.onboard = Some(ob);
    shot(gfx, &app, theme, dir, "app-enroll");
    app.onboard = None;

    // 스택 등록 창: 저장소를 고르고 브랜치를 고른 상태.
    // 예시의 저장소에는 브랜치 목록이 없다. 고른 저장소에만 브랜치를 붙여 브랜치 고르기가 보이게 한다.
    let mut repos = example::<RepoList>("repos.json", 0).repos;
    let pick = repos.iter().position(|r| r.stacks.is_empty()).unwrap_or(0);
    if let Some(r) = repos.get_mut(pick) {
        r.branches = Some(vec!["main".into(), "dev".into(), "release".into()]);
    }
    app.stack_dlg = Some(StackDialog::preview_add(repos, Some(pick), "main"));
    shot_with(gfx, W, H, theme, dir, "app-stack-add", |ui| crate::dialogs::stack(ui, &app));
    app.stack_dlg = None;

    // 이력이 바뀌어 거부된 스택과 이어 받기 창, GitHub 병합 커밋으로 받은 스택 (v0.14).
    let saved = app.status.clone();
    if let Some(st) = app.status.as_mut().and_then(|s| s.stacks.first_mut()) {
        let tip = st.github_tip.clone().unwrap_or_else(|| "1".repeat(40));
        st.history_blocked = Some(signet::api::HistoryBlocked { commit: Some(tip.clone()), deployed: st.deployed_commit.clone(), accepted_by: None });
        let name = st.name.clone();
        let subject = st.github_tip_subject.clone();
        app.view = View::Stacks;
        app.selected.insert(View::Stacks, 0);
        shot(gfx, &app, theme, dir, "app-history");
        app.stack_dlg = Some(StackDialog::preview_op(crate::net::StackOp::AcceptHistory, &name, &tip, subject));
        shot_with(gfx, W, H, theme, dir, "app-history-dialog", |ui| crate::dialogs::stack(ui, &app));
        app.stack_dlg = None;
    }
    app.status = saved.clone();
    if let Some(st) = app.status.as_mut().and_then(|s| s.stacks.first_mut()) {
        st.signature.via = Some("merge".into());
        st.signature.merge = Some(signet::api::MergeParents { base: st.deployed_commit.clone(), head: Some("4".repeat(40)) });
        shot(gfx, &app, theme, dir, "app-merge");
    }
    app.status = saved;

    // 잠금 해제 창, 긴급 알림 창 (각자 크기의 작은 창).
    app.vault.lock();
    app.prompt = Some(Prompt { job: None, approve: None, error: None, busy: false, signing: false, locks: 0 });
    shot_with(gfx, 440, 336, theme, dir, "app-unlock", |ui| crate::dialogs::prompt(ui, &app));
    // 높이가 부족한 화면: 창이 줄어도 암호 칸과 버튼이 남고, 배포본이 많아도 되돌리기 버튼이 남는다.
    app.prompt = Some(Prompt {
        job: None,
        approve: Some(Box::new(crate::manage::ApproveJob {
            purpose: crate::manage::ApproveFor::Renew,
            payload: String::new(),
            issued: 0,
            what: "서명 키 승인".into(),
            target: "new-laptop".into(),
            fp: Some("SHA256:0123456789abcdefghijABCDEFGHIJ0123456789abc".into()),
            server: "ops.example.com".into(),
        })),
        error: Some("암호가 맞지 않습니다.".into()),
        busy: false,
        signing: false,
        locks: 0,
    });
    for h in [558, 460, 430] {
        shot_with(gfx, 440, h, theme, dir, &format!("app-approve-{h}"), |ui| crate::dialogs::prompt(ui, &app));
    }
    app.prompt = None;
    let mut d = StackDialog::preview_op(crate::net::StackOp::Rollback, "blog", "", None);
    d.targets = (0..20)
        .map(|i| signet::api::RollbackTarget { commit: format!("{i:040x}"), subject: Some(format!("예시 배포본 {i}")), ..Default::default() })
        .collect();
    d.target = Some(1);
    app.stack_dlg = Some(d);
    shot_with(gfx, 880, 580, theme, dir, "app-rollback-small", |ui| crate::dialogs::stack(ui, &app));
    // 제외 창: 컨테이너만 내리는 기본값과, 배포 폴더까지 지우는 선택 (서버 0.16).
    let mut d = StackDialog::preview_op(crate::net::StackOp::Remove, "blog", "", None);
    d.repo = "octocat/blog".into();
    app.stack_dlg = Some(d);
    shot_with(gfx, W, H, theme, dir, "app-remove", |ui| crate::dialogs::stack(ui, &app));
    if let Some(d) = &mut app.stack_dlg {
        d.wipe = true;
    }
    shot_with(gfx, W, H, theme, dir, "app-remove-wipe", |ui| crate::dialogs::stack(ui, &app));
    app.stack_dlg = None;
    app.alerts.push(Alert {
        title: "blog 배포 거부".into(),
        detail: "서명 없음 · c0740cf 글 목록에 태그 필터 추가".into(),
        nav: Some(View::Events),
        tab: None,
    });
    shot_with(gfx, 392, 176, theme, dir, "app-alert-window", |ui| crate::dialogs::alert(ui, &app));
}
