//! 개발용 미리 보기: `signet --preview <폴더>` (디버그 빌드에만 있다).
//!
//! 앱을 띄우지 않고 관리 화면과 아이콘을 예시 자료로 그려 그림 파일(`.raw`)로 남긴다.
//! 이미 떠 있는 Signet 과 부딪치지 않고, 서버에 연결하지 않으며, 설정도 저장하지 않는다.

use std::path::Path;

use windows::Win32::Foundation::HWND;
use windows::Win32::System::Com::{CoInitializeEx, COINIT_APARTMENTTHREADED};

use signet::api::{AccountInfo, AccountList, ManageCan, ManageMe, OtpBegin};

use crate::app::{App, View};
use crate::gfx::{self, rgb, Gfx, Rect, Theme, BRAND, BRAND_DARK};
use crate::tray::Tray;
use crate::views;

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
    unsafe {
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
    }
    let Ok(mut gfx) = Gfx::new() else { return };
    let dir = Path::new(dir);
    let _ = std::fs::create_dir_all(dir);
    // 평소 쓰는 설정·상태를 읽지도 쓰지도 않는다: 빈 시험 폴더를 쓴다. 그래서 그림에 이 PC 의 기기 이름이나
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
        }

        let tray = Tray::new(HWND::default(), &mut gfx, theme);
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
        app.manage.acct = None;
        app.manage.tab = crate::manage::Tab::Me;

        // 필요한 프로그램: OpenSSH 없음 + git 옛 판, 그리고 다 있음.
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
}
