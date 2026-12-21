# signet-client 인수인계 (2026-12-19)

> 이 문서의 `example.com` · `octocat` · `alice` 는 자리 표시다. 실제 서버 주소는 저장소 최상위의 `.signet.env`(올리지 않는 파일)에 있다. 없으면 `.signet.env.example` 을 복사해 채운다.

## 0-D. 서버 0.13: 발급은 서명으로만 (2026-12-21 밤, 사용자 결정) — 앱 할 일

사용자 결정: "첫 관리 계정은 서버 명령으로 만들고, 앱에서는 첫 인증서 말고는 발급을 전부 서명으로 한다." 서버 쪽은 [../signet-server/HANDOVER.md](../signet-server/HANDOVER.md) 0-B 절, 형식은 명세(`docs/ops-api-spec.md`) 5절과 6.14. 0-C 의 `account_reset` 은 target 이 바뀌었으니 아래를 따른다.

- **계정 만들기.** `POST /manage/accounts {"op": "add", "name", "role", "pw", "approval"}`. 역할은 꼭 고르게 한다(기본값을 두지 않는다). 비밀번호는 앱이 scrypt 로 계산해 `pw` 로 보낸다(NFC UTF-8, 소금 16바이트 무작위를 소문자 16진으로, `n=32768 r=8 p=1`, 결과 32바이트를 소문자 16진으로). 10자 미만은 앱이 먼저 막는다(서버는 해시만 받아 길이를 모른다). 승인은 `account_add`, target `<이름>:<역할>:<hash 앞 16자>`.
- **admin 으로 올리기.** `{"op": "role", "name", "role": "admin", "approval"}`, 승인 `account_admin`, target 그 이름. 다른 역할로 바꾸는 것은 전처럼 서명 없이.
- **남의 재설정.** 대상이 admin 이거나 승인자면: 비밀번호는 `pw` 를 계산해 `{"op": "passwd", "name", "pw", "approval"}`, 승인 `account_reset`, target `passwd:<이름>:<hash 앞 16자>`. OTP 지우기는 target `clear_otp:<이름>`.
- **토큰 다시 받기.** 이 PC 의 키가 이미 허용돼 있으면 `POST /signers` 에 `approval` 을 붙인다: action `token_renew`, target 그 키의 지문, **이 키로** 서명. `server_id` 는 `/signers/check` 응답에 있다(로그인을 한 번 더 하면 OTP 코드를 또 써야 해서 거기에 실었다). 없으면 `400 signature_required`. 기기 이름은 그 키가 허용된 이름이어야 한다(`/signers/check` 의 `same_key` 로 안다).
- **새 키는 늘 대기.** 첫 키가 아니면 `"approval": "pending"` 이 늘 온다. "관리자의 승인을 기다립니다"를 기본 안내로 둔다. 0-C 의 "같은 이름의 키" 문구는 이 안내에 합친다.
- **설정 화면.** "서명 키 등록 시 관리자 승인" 스위치를 뺀다(`signer_approval` 은 늘 `true`, 끄면 `400 fixed`). OTP 필수만 남는다.
- **관리 계정 OTP 강제.** `admin` 은 서버 설정과 상관없이 OTP 가 필수다. OTP 가 없는 admin 의 `POST /session` 응답에 `"otp_setup_required": true` 가 오고, `/manage/me` 의 `otp_required` 가 `true` 다(계정별 값이 됐다). 앱의 기존 OTP 설정 흐름이 그대로 쓰인다. 설정 화면의 "OTP 필수" 스위치 값은 `/manage/settings` 의 `require_otp` 로 읽는다(`/manage/me` 의 `otp_required` 로 읽으면 admin 에게는 늘 켜진 것처럼 보인다).
- **새 사건 `requests_flood`**(critical, admin 만): "요청 거부가 쏟아짐". 누가 창구로 요청을 쏟고 있다는 뜻이라 사건 목록을 열어 보게 한다.
- 서명 승인을 만드는 코드는 `owner_add` 와 같은 길(`src/app/manage.rs`)을 쓴다. 이 PC 의 키가 아직 허용되지 않았으면 위 일들은 할 수 없다고 미리 알린다.

**앱 반영 (2026-12-21 밤)**: 0-C·0-D 를 앱에 넣었다.
- scrypt 는 `src/pwhash.rs`. PBKDF2 는 Windows CNG(`BCryptDeriveKeyPBKDF2`), NFC 는 `NormalizeString` 에 맡기고 Salsa20/8·BlockMix·ROMix 만 직접 했다(의존성을 늘리지 않으려고). 시험은 RFC 7914 값과, 서버의 `hashlib.scrypt` 로 만든 값(풀어 쓴 한글 자모 + `n=32768`)이다. 계산은 32MB 를 써서 다른 스레드에서 하고 `Msg::ManageHashed` 로 이어 간다. 계정 만들기·재설정은 `password` 를 보내지 않고 늘 `pw` 를 보낸다.
- 승인 표는 `manage::Op::approval(protected, pw)`. 재설정의 `protected`(admin 이거나 승인자)는 `App::account_protected` 가 계정 목록의 역할과 `/status` 의 `approvers` 로 정하고, 모르면 승인을 붙인다.
- 서명 창은 `ApproveJob.purpose`(`Manage` / `Renew`)로 관리 요청과 토큰 다시 받기를 함께 쓴다. 등록 화면은 `/signers/check` 의 `same_key` 와 `server_id` 를 보면 `NameCheckResult::Renew` 로 가서 이 키로 `token_renew` 에 서명하고(`EnrollPhase::Signing`), 그 승인을 4분까지 다시 쓴다(OTP 를 묻느라 늦어져도). 이 PC 가 아는 `/signers` 에 그 키가 다른 이름으로 있으면 먼저 알린다. `signature_required` 가 오면 이름 확인부터 다시 한다.
- 서버 설정 탭은 OTP 필수만 둔다. 자기 계정은 펼쳐도 비밀번호·OTP 해제·삭제를 내놓지 않는다.
- `gh_token_owner_changed` 알림은 관리 화면의 GitHub 탭으로 간다(`Alert.tab`). `requests_flood` 는 다른 긴급 사건처럼 알림 목록을 연다.
- 0.13 서버가 admin 이 아닌 계정에 `remote_stacks` 를 주지 않아 배포 담당에게 재배포 단추가 사라지던 것을 고쳤다(`App::can_redeploy`: 0.10 이상이면 낸다). `/repos` 의 `403` 은 빈 목록으로 본다.
- 관리 계정 OTP 강제: 앱은 고칠 것이 없었다(`ManageMe::setup_only` 가 계정별 `otp_required` 를 그대로 쓴다). "OTP 필수 서버" 라고 적던 안내 세 곳(`net::OTP_SETUP_TEXT`, 관리 화면의 `otp_setup_required`, 내 계정 탭의 경고)을 계정 기준으로 고쳤다. 명령줄 도구의 같은 문구도 고쳤다.
- 확인하지 못한 것: 실제 0.13 서버에 붙여 보지 않았다. 승인 서명이 root 부품의 `check_approval` 을 통과하는지는 서버에서 본다.

## 0-C. 서버 0.13 점검 수정에 맞출 것 (2026-12-21 밤) — 앱 할 일

서버가 과한 동작 점검(A1~C13)을 고치면서 앱이 받는 것이 조금 바뀌었다. 자세한 것은 [../signet-server/HANDOVER.md](../signet-server/HANDOVER.md) 0-A 절과 명세(`docs/ops-api-spec.md` 3.1, 3.4, 6.2, 6.14).

- **`account_reset` 승인.** 관리 화면의 계정 목록에서 다른 admin 이나 어느 스택의 `approvers` 에 든 계정의 비밀번호 바꾸기, OTP 지우기는 `approval`(action `account_reset`, target 그 계정 이름)을 붙인다. 없으면 `400 signature_required`. 승인을 만드는 길은 `owner_add` 와 같다(`src/app/manage.rs`). 누가 승인자인지는 `/status` 의 `stacks[].approval.approvers` 로 안다. 모르면 늘 붙여도 된다(서버가 필요 없는 승인은 보지 않는다).
- **자기 계정.** 계정 목록에서 자기 계정의 비밀번호 바꾸기, OTP 지우기 단추를 감춘다(`400 self`). 자기 비밀번호는 내 계정 탭(`/manage/password`)에서 바꾼다.
- **`/status` 의 빠진 키.** admin 이 아니면 `github`, `backups`, `remote_stacks`, `host.ssh_banned`, `host.updates` 가 없다. 그 칸을 감추고, 없다고 오류로 보지 않는다.
- **`/signers` 의 대기 키.** admin 이 아니면 `pending[]` 에 `ip`·`account` 가 없다.
- **`/repos`.** admin 이 아닌 계정의 토큰에는 `403 forbidden`. 스택 추가 화면은 admin 에게만 열리므로 평소에는 닿지 않는다. 받았으면 목록 칸을 비운다.
- **새 사건 `gh_token_owner_changed`**(critical, admin 만): "GitHub 토큰 주인 바뀜". 그 주인의 저장소를 쓰려면 서명해 소유자로 더하라는 안내로 소유자 화면을 연다.
- **같은 이름의 키**: 이미 허용된 이름으로 등록하면 OTP 를 확인했어도 `"approval": "pending"` 이 온다. "같은 이름의 기기가 이미 있어 관리자 승인을 기다립니다"로 안내한다.
- **첫 키**: 키를 한 번이라도 폐기한 서버에서는 첫 키도 승인을 기다린다. 승인할 키가 없으면 서버에서 `signet add-signer` 로 넣으라고 안내한다.
- **현재 비밀번호 재확인**: 틀리면 로그인 실패로 세므로 `429 rate_limited` 가 올 수 있다. 10분 뒤에 다시 하라고 안내한다.

## 0-B. 과한 동작 점검에서 고친 것 (2026-12-21 저녁, 사용자 요청)

앱과 명령줄 도구에서 필요보다 많이 하던 것을 고쳤다. 서버에서 나온 것은 [../signet-server/HANDOVER.md](../signet-server/HANDOVER.md) 0-A 절에 남겼다.

- **창 없이 한 서명 알림.** 키가 풀려 있어 묻지 않고 서명하면 Windows 알림(저장소 폴더 이름 · 커밋 제목)을 띄운다. 같은 사용자의 다른 프로그램이 파이프로 서명을 받아 가도 알아채게 하려는 것이다. 설정의 잠금 묶음에 끄는 단추(`notify_silent_sign`, 기본 켜짐). 창이 떠 있었는지는 `on_sign_done` 에서 `self.prompt` 로 가린다.
- **커밋·태그가 아닌 내용은 늘 묻는다.** `signlog::describe` 가 `Kind::Other` 로 읽은 내용은 풀려 있어도 서명 창을 띄운다(`pump_jobs`). git 이 평소에 보내는 것이 아니다.
- **잠금 기본값은 그대로 두었다.** 검토는 자동 잠금 기본 켜기를 권했지만 3절 3번(부팅 뒤 첫 사용 때 한 번)이 사용자가 정한 것이라 바꾸지 않았다. 바꾸려면 사용자에게 먼저 묻는다.
- **git 서명 설정 되돌리기.** "적용"이 처음 쓸 때 네 값(`gpg.format`, `user.signingkey`, `commit.gpgsign`, `tag.gpgsign`)의 이전 값을 `settings.git.signing_before` 에 적어 두고, "제거"가 그 값으로 되돌린다. 기록이 없으면(0.13 전에 적용) 전처럼 지운다. 다른 서명 방식(OpenPGP 등)을 쓰던 사람이 제거하면 원래 설정이 돌아온다.
- **파이프 상한.** 한 번에 붙드는 연결은 16개(`ipc::MAX_CONNECTIONS`). 넘으면 바로 오류로 답하고 닫는다. 서명할 내용은 8 MiB 까지만 읽는다(`signing::read_limited`). 승인 서명의 임시 파일도 `create_new` 로 만든다.
- **배포 기록은 창이 보일 때만.** `/deploys` 는 화면에만 쓰여 창이 숨어 있으면 받지 않는다(`net::Shared::visible`, 창을 열면 바로 새로 받는다). `/status`, `/signers` 는 트레이 경고에 쓰여 그대로 받는다.
- **서명 기록 상한.** `sign-log.jsonl` 은 읽을 때 5000건이 넘으면 최근 5000건만 남긴다.
- **남는 토큰.** 빌드에 넣은 서버 주소가 바뀌면 예전 서버의 조회 토큰을 자격 증명 관리자에서 지운다.
- **명령줄 도구.** Windows 에서 설정(토큰)을 로밍 프로필(`%APPDATA%`)이 아니라 `%LOCALAPPDATA%` 에 둔다. 예전 파일은 읽고, 다시 저장할 때 지운다. Windows 에서 "권한 600" 이라고 찍던 것을 고쳤다.
- **시험.** `signing::tests::sign_copy_signs_what_was_read`(실제 ssh-keygen, 임시 키), `settings::tests::defaults`(새 항목의 기본값), 명령줄 도구 `test_windows_config_stays_on_this_pc`.
- **지우는 순서.** 앱을 지울 때 쓸 정리 기능은 만들지 않고 README 보안 메모에 순서를 적었다(git 연동 끄기 → 서명 설정 제거 → 폴더와 자격 증명 지우기). 순서를 어기면 git 이 없는 `signet-sign.exe` 를 불러 서명이 실패한다(안전한 쪽으로 실패한다).

## 0-A. 앱에서 더한 것 (2026-12-21 오후, 사용자 요청)

0-0 절을 넣은 뒤 사용자가 차례로 요청해 넣은 것이다. 자세한 사용법은 README.

- **아이콘.** 표식 안을 고리 대신 열쇠로 그린다(`gfx::Ui::mark`). 어두운 테마에서는 조금 어두운 파랑(`gfx::BRAND_DARK` = `#1352BE`)을 쓰고, 트레이·창 아이콘도 테마가 바뀌면 따라 바꾼다(`tray.rs` 의 `[HICON; 2]`, `set_dark`). 잠긴 트레이 아이콘은 회색 그대로다.
- **실행 파일 아이콘.** `assets/signet.ico`(16~256px, 표식과 같은 그림)를 두 실행 파일에 넣는다. `build.rs` 가 rc.exe 없이 `.res` 를 직접 만들어 링커에 넘긴다(`cargo:rustc-link-arg-bins`). 표식을 바꾸면 `--preview` 가 남기는 `ico-*.raw` 로 다시 만든다.
- **C 런타임 정적 링크.** 다른 PC 에서 `VCRUNTIME140.dll` 이 없다고 뜬 일이 있어 `.cargo/config.toml` 에 `+crt-static` 을 넣었다. 재배포 패키지 없이 실행된다.
- **관리 화면 다시 그림.** 로그인은 가운데 카드(표식, 서버 주소, 입력 칸, 오류 상자, 단추). 내 계정은 프로필 카드 + OTP·비밀번호 두 칸, OTP 켜기는 QR 과 순서를 넓은 카드로(QR 은 화소 경계에 맞춰 칸 사이 틈이 없게). 계정 탭은 목록 카드에서 계정을 펼쳐 고치고, 아래에 추가 카드. 서명 키·GitHub·서버 설정 탭은 그대로다.
- **필요한 프로그램 확인(`src/deps.rs`).** git 2.34 이상, OpenSSH 8.1 이상(`ssh-keygen -Y sign`)을 켜질 때 확인한다. 빠졌거나 판이 낮으면 개요 경고, 설정의 "필요한 프로그램", 시작하기 화면에 알리고 설치 단추를 둔다: git 은 winget(새 콘솔), OpenSSH 가 없으면 관리자 권한으로 `Add-WindowsCapability`, 판이 낮으면 Win32-OpenSSH 내려받기. 창이 떠 있으면 10초마다 다시 본다. `ssh-keygen.exe` 는 `Program Files\OpenSSH` 의 것을 System32 보다 먼저 쓴다(3절 7번과 다르다. Windows 10 의 7.7 을 피하려고). 막 설치한 git 이 PATH 에 없으면 흔한 설치 위치에서 찾는다(`deps::git_exe`).
- **서버 주소 고정.** `.signet.env` 의 `SIGNET_SERVER_URL` 이 올바르면(`https://…/ops/v1`) 앱은 그 서버로 고정된다(`settings::server_locked`). 등록 화면은 주소를 묻지 않고 어디에 등록하는지만 보이며, `settings.json` 에 다른 주소가 있으면 빌드의 주소로 바꾸고 그 서버의 사건 위치를 버린다. `SIGNET_HOME` 을 쓰는 시험에서는 풀린다. 꼴이 틀린 값은 `build.rs` 가 경고한다.
- **역할별 알림(서버, PR #9).** 서버가 `/events` 를 계정의 역할로 거른다. 앱은 고친 것이 없다(오지 않는 사건이 생길 뿐이다). README 의 알림 절에 적었다.
- **미리 보기(`--preview`, 디버그 빌드만).** 앱을 띄우지 않고 화면을 그림 파일로 남긴다. `<폴더>\home` 을 `SIGNET_HOME` 으로 써서 평소 설정을 건드리지 않는다. 떠 있는 앱이 있어도 두 번째 인스턴스를 띄우지 않고 화면을 볼 수 있어 만들었다.

## 0-0. 서버 0.12: 관리는 전부 앱이 한다 (2026-12-21, 사용자 결정)

사용자가 정한 것이다. **웹 화면은 보기만 하고, 요청과 관리는 전부 앱이 한다.** 사이트가 뚫렸을 때 할 수 있는 일을 조회로 묶으려는 것이다. 서버 0.12.0 은 웹의 요청 경로를 전부 없앴다. 그래서 아래를 앱에 넣기 전에는 그 일들을 서버 명령으로만 할 수 있다. 형식은 `docs/ops-api-spec.md` 6.14 절이 기준이다.

사용자가 그린 처음 쓰는 흐름은 이렇다. 서버를 설치할 때 관리자 계정을 만든다 → 앱에서 그 계정으로 로그인한다 → 앱에서 OTP 를 켠다 → 앱에서 이 PC 의 키를 등록한다(첫 키는 승인 없이 들어간다) → 나머지 설정을 앱에서 한다.

**앱에 넣을 것**

1. **계정 화면(누구나).** 관리 세션(`POST /session`)으로 `GET /manage/me` 를 읽어 역할, OTP 를 켰는지(`otp_set`), 할 수 있는 일(`can`)을 안다.
   - 비밀번호 바꾸기: `POST /manage/password` `{"current", "new"}`.
   - OTP 켜기: `POST /manage/otp` `{"op": "begin", "current": <비밀번호>}` → `{"secret", "uri", "qr"}`. `qr` 은 0/1 문자열의 줄들이라 그대로 네모로 그리면 된다(흰 바탕, 둘레 4칸 여백). `secret` 도 글자로 같이 보인다. 이어서 `{"op": "confirm", "code"}`. 켠 뒤에는 세션을 버리고 OTP 로 다시 로그인한다.
   - 로그인한 계정에 OTP 가 없으면 켜라고 이끈다(관리자 계정은 더 눈에 띄게). 사용자는 마무리 단계에서 관리자 계정에 OTP 를 강제할 생각이다.
2. **서명한 승인.** 서명 키 승인, 저장소 소유자 추가, 설정 끄기 셋은 요청에 `approval` 을 붙여야 한다(명세 6.14 의 표와 `payload` 여섯 줄). `payload` 를 이 PC 의 서명 키로 `-n signet-approve` 네임스페이스로 서명한다. 커밋 서명에 쓰는 서명 창을 그대로 쓰되, 창에 **무엇을 승인하는지**(일, 대상, 서버 이름)를 사람이 읽는 말로 보인다. `nonce` 는 요청마다 새로 만들고 `expires` 는 5분 뒤 정도로 둔다. `server` 는 `/manage/me` 의 `server_id`.
   - `git` 네임스페이스로 서명하면 서버가 받지 않는다. 반대로 커밋 서명 요청이 `signet-approve` 네임스페이스로 오면 앱이 거절해야 한다(다른 프로그램이 승인을 꾸며내지 못하게). 그러려면 중계로 온 인자를 느슨하게 읽으면 안 된다: `ssh-keygen` 은 같은 옵션이 여러 번 오면 마지막 값을 쓰므로 `-n git … -n signet-approve` 가 앱에는 `git` 으로 보이고 서명은 `signet-approve` 로 된다. 그래서 git 이 보내는 모양(`-Y sign -n <용도> -f <키> [-U] <파일>`) 하나만 서명 요청으로 받고, `ssh-keygen` 에 넘길 인자는 읽어 낸 값으로 새로 만든다(`signlog.rs` 의 `parse_sign_args`·`SignArgs::argv`). 서명할 내용도 요청을 받을 때 읽어 둔 것을 앱의 임시 파일에 적어 서명하고 서명만 git 의 `<파일>.sig` 로 옮긴다(`signing.rs` 의 `sign_copy`). 서명 창에 보인 내용과 서명된 내용이 같아야 하기 때문이다.
   - 이 PC 의 키가 아직 허용되지 않았으면 이 셋은 할 수 없다. 단추를 끄고 까닭을 적는다.
   - 결과는 사건으로 온다. 서명이 어긋나면 `admin_rejected` 의 `detail` 에 사유가 온다.
3. **서명 키 화면(admin).** `GET /signers` 의 `pending[]` 을 보이고, 승인(`POST /manage/signers/approve` + `approval`), 거부(같은 경로, `"action": "reject"`, 서명 없음), 제거(`POST /manage/signers/remove`)를 둔다. `replaces` 가 있으면 "같은 이름의 기존 기기는 조회가 끊깁니다"를 승인 전에 보인다. 새 PC 가 키를 보내면 이미 등록된 PC 의 앱에 `signer_pending` 알림이 오니, 알림에서 바로 이 화면으로 가게 한다.
4. **계정 관리(admin).** `GET /manage/accounts`, `POST /manage/accounts`(`add`·`role`·`passwd`·`clear_otp`·`remove`·`repos`). 계정마다 보이는 저장소(`repos`)는 `/repos` 목록에서 고르게 한다.
5. **GitHub(admin).** 토큰 교체와 소유자 추가·삭제(`POST /manage/github`). 소유자 추가는 `approval` 이 필요하다. `/status` 의 `github` 으로 토큰 상태를 보인다: `token`(거부됐는지), `excess`(필요 없는 쓰기 권한의 이름들. 있으면 경고), `kind`, `expires`. 토큰을 넣는 칸 옆에 줄 권한을 적는다: fine-grained 토큰에 **Metadata, Contents, Actions 를 Read-only** 로.
6. **설정(admin).** `GET /manage/settings` 의 둘("서명 키 등록 시 관리자 승인", "OTP 필수")을 켜고 끈다. 끄는 것은 `approval` 이 필요하다.
7. **첫 키.** 허용된 키가 없는 서버에서 admin 계정으로 등록하면 응답에 `approval` 이 없고 바로 통한다. 등록 화면이 "관리자 승인 대기"를 미리 띄우지 않게 한다(응답을 보고 정한다).
8. **거부 알림.** 승인을 기다리며 하는 조회에서 `401` 의 본문이 `{"error": "signer_declined"}` 면 대기를 멈추고 거부 알림을 띄운다. `signer_pending` 이면 계속 기다린다.

**앱 반영 (2026-12-21)**: 위 1~8을 앱에 넣었다. 관리 화면은 `src/manage.rs`(상태·흐름)와 `src/manage_view.rs`(그리기)다.
- 1: 왼쪽 메뉴 "관리"에서 로그인한다. 세션은 그 화면에 있는 동안만 메모리에 두고, 화면을 떠나면 `/session/end` 로 끝낸다. OTP 켜기는 `qr` 을 흰 바탕에 4칸 여백으로 그리고 비밀값을 4글자씩 끊어 보인다. 켠 뒤에는 로그아웃하고 OTP 칸을 연 로그인 창으로 돌아간다. OTP 가 꺼진 계정은 내 계정 탭과 개요 경고에 알린다(admin 은 빨간색).
- 2: 승인은 `signing::run_approve` 가 `-n signet-approve` 로 서명한다(임시 파일에 `payload` 를 쓰고 `.sig` 를 읽은 뒤 둘 다 지운다). 서명 창은 커밋 서명 창을 그대로 쓰고 할 일·대상·서버 이름을 보인다. 잠금이 풀려 있어도 매번 암호를 묻는다. `nonce` 는 16바이트 난수(32자리 16진수), `expires` 는 5분 뒤다. 중계는 `-n git` 이 아닌 요청을 거절한다(`signing::start_pipe`). 이 PC 의 키가 `/signers` 에 없으면 승인 단추를 끄고 까닭을 적는다.
- 쓰기의 결과: admin 의 요청은 성공 사건(`signer_added`·`signer_declined`·`signer_removed`·`account_*`·`gh_token_changed`·`owners_changed`·`settings_changed`)이나 `admin_rejected` 를 60초까지 기다린다. 관리 사건은 admin 에게만 가므로 내 비밀번호·OTP 는 `202` 로 끝낸다.
- 3: `signer_pending` 긴급 알림의 "알림 보기"는 관리 화면의 서명 키 탭으로 간다(`Alert.nav`). `/signers` 의 `pending[]` 은 개요 경고와 메뉴의 숫자에도 쓴다.
- 4: 계정을 누르면 역할(세 칸), 보이는 저장소(전부/고른 것만, `/repos` 목록에서 고름), 비밀번호 재설정, OTP 해제, 삭제가 나온다. 역할 변경·OTP 해제·삭제·키 거부·키 제거·소유자 삭제·대신하는 키의 승인은 한 번 더 묻는다.
- 5·6: GitHub 탭은 `/status` 의 `github` 을 보이고(개요에도 거부·권한 과다 경고), 서버 설정 탭은 토글로 바꾼다. 끄는 쪽은 승인을 붙인다.
- 7: 등록 화면은 응답의 `approval` 로만 대기를 정한다. 바꾼 것 없음.
- 8: `http::get_json` 이 `401` 의 본문을 읽어 `ApiError::SignerPending`·`SignerDeclined` 로 가른다. pending 이면 30초마다 다시 보고(앱을 다시 켜도 이어진다), declined 면 대기를 멈추고 거부 알림을 띄운다.
- 확인하지 못한 것: 실제 0.12 서버에 붙여 본 적이 없다. 화면 배치와 승인 서명이 서버의 `check_approval` 을 통과하는지는 서버에서 확인해야 한다(형식은 시험 `approval_payload_is_six_lines` 로 본다).

**짚어 둘 것**

- **반영함(2026-12-21): OTP 필수 서버의 OTP 없는 계정.** 서버의 `POST /session` 이 거절 대신 OTP 를 켜는 세션을 내주고 `"otp_setup_required": true` 를 붙인다(명세 6.1). 그 세션은 `/manage/otp`·`/manage/password`·`GET /manage/me` 만 된다. 앱은 `ManageMe::setup_only()`(`otp_required && !otp`)이면 관리자라도 내 계정 탭만 열고 OTP 를 켜라는 경고를 위에 둔다. 스택 요청 창의 로그인(`net::login`, `manage == false`)은 그 세션을 바로 끝내고 `otp_setup_required` 로 알린다. OTP 를 켠 뒤에는 코드를 넣어 다시 로그인해야 나머지가 된다.
- 웹의 "이 브라우저에서 OTP 요구 안 함"은 웹 로그인에만 통한다. 앱의 로그인은 지금처럼 매번 코드를 묻는다.
- 스택 요청(추가·제외·재배포·일시정지·재개·승인·되돌리기)의 형식은 달라지지 않았다. 웹에서 되던 것이 없어졌을 뿐이다.

## 0-1. 계정은 signet 의 계정이다 (명세 v0.6)

앱이 키를 등록하고 로그인할 때 쓰는 아이디·비밀번호·OTP 는 **signet 계정**이다. 서버 관리자가 `signet add-account` 로, 또는 서버에 붙인 관리 화면에서 만든다. 서버의 다른 웹 로그인 계정과는 별개다. 이 문서 아래쪽에 "example.com 계정"이라고 적힌 곳은 모두 이 signet 계정으로 읽는다.

- 요청·응답 형식은 달라지지 않았다. 앱의 통신 코드는 고칠 것이 없다.
- 화면 문구만 맞춘다: 아이디 칸의 이름은 "signet 아이디", 안내는 "signet 계정으로 등록".
- ~~`SIGNET_ACCOUNT_URL` 은 "signet 계정을 관리하는 화면"의 주소다.~~ → 쓰지 않는다. 계정 관리는 앱의 관리 화면에서 한다(0-0 절).
- **새 키가 승인을 기다릴 수 있다(명세 v0.9).** `POST /signers` 의 응답에 `"approval": "pending"` 이 있으면 관리자가 승인(서버의 `signet approve-signer` 나 앱의 관리 화면. 웹 화면은 0.12 부터 보기만 한다)해야 키와 토큰이 통한다. 앱은 등록 화면과 상단 알림에서 "관리자 승인 대기"로 알리고, 승인될 때까지 30초마다 조회를 다시 해 본다(`net.rs` 의 `awaiting_approval`). ~~앱을 다시 켜면 이 상태는 잊는다~~ → 지금은 `401 signer_pending` 으로 알 수 있어 앱을 다시 켜도 이어진다(0-0 절 8).
- **반영함(2026-12-21): `otp_setup_required`.** OTP 필수인 서버는 OTP 가 없는 계정의 키 등록을 `403 otp_setup_required` 로 거절한다(로그인은 0.12 부터 OTP 를 켜는 세션을 준다, 0-0 절 "짚어 둘 것"). 앱은 "OTP를 켜야 쓸 수 있는 서버입니다. 관리 화면의 내 계정에서 OTP를 켠 뒤 OTP 코드로 다시 하세요."로 알린다(서버 0.12 부터 웹에서는 켤 수 없고 앱의 관리 화면에서 켠다)(`net.rs` 의 `OTP_SETUP_TEXT`, 등록·로그인 둘 다). 새 키는 이제 기본으로 승인 대기다(OTP 를 넣어도). 등록 화면의 "OTP 를 켠 계정이면 승인 없이 바로" 문구는 지웠다.
- **반영함: 등록 전에 이름 묻기(명세 5.1).** 등록 단추를 누르면 `POST /signers/check` 를 먼저 보낸다(`EnrollPhase::Checking`, OTP 는 보내지 않는다). `in_use` 이고 `same_key` 가 아니면 "같은 이름의 기기가 있습니다…"를 보이고 "덮어쓰고 등록"·"이름 바꾸기"를 고르게 한다(`ConfirmReplace`). 확인을 마친 이름은 `Onboard.checked_name` 에 두어 OTP 를 묻느라 다시 보낼 때는 다시 묻지 않는다. `404` 면 옛 서버이므로 그대로 등록한다.
- **반영함(서버 0.11, 명세 v0.11).** `POST /signers` 응답의 `"replaces": true` 를 등록 결과 화면에 "같은 이름의 기존 기기는 조회가 끊깁니다"로 보이고, "다른 이름으로 다시 등록" 단추를 둔다. 승인 대기 안내는 서버 명령 없이 "관리자 승인 대기"로만 적는다. 사건 `signer_declined` 의 `fingerprint` 가 이 PC 의 키면 대기를 멈추고 "요청이 거부되었습니다"로 알린다(`App.declined`). **서버가 맞춰 줌(2026-12-21, 명세 v0.11 끝 항목):** 승인 전의 PC 는 `/events` 를 받지 못하므로, 서버가 조회의 `401` 본문으로 알려 준다. 대기 중이면 `{"error": "signer_pending"}`, 거부됐으면 `{"error": "signer_declined"}`, 그 밖에는 `unauthorized`. **앱에서 할 일:** 승인을 기다리며 30초마다 하는 조회(`awaiting_approval`)에서 `401` 의 본문을 읽어, `signer_declined` 면 대기를 멈추고 지금의 거부 알림(`App.declined`)을 띄운다. `signer_pending` 이면 계속 기다린다. 상태 코드는 `401` 그대로다. 저장소 범위를 정한 계정으로 등록한 기기에는 그 저장소의 스택만 오고 범위 밖 요청은 `forbidden` 이다(앱은 고칠 것이 없다).
- **OTP 는 선택이다(명세 v0.7).** 서버는 OTP 를 켠 계정에만 `otp_required` 로 코드를 묻는다. 켜지 않은 계정도 로그인과 스택 관리가 된다. 서버 0.11 부터는 서버 주인이 "OTP 필수"를 켤 수 있고, 그런 서버는 OTP 가 없는 계정에 `otp_setup_required` 를 다시 보낸다(위의 "앱에서 할 일" 참고). 기본은 지금처럼 선택이다.
- 이미 등록한 키와 조회 토큰은 계정이 바뀌어도 그대로 쓴다. 새로 필요한 것은 다음 로그인(스택 관리)과 다음 키 등록 때의 계정뿐이다.

## 0. 서버 주소를 소스에 적지 않는다 (`.signet.env`)

이 저장소는 공개를 전제로 한다. 특정 서버의 주소·이름을 소스와 문서에 남기지 않는다.

| 키 | 쓰는 곳 |
|---|---|
| `SIGNET_SERVER_URL` | 서버 주소 (`settings.rs` 의 `DEFAULT_SERVER`). 올바른 값이면 앱은 이 서버로 고정된다(0-A 절) |
| ~~`SIGNET_ACCOUNT_URL`~~ | 쓰지 않는다. 계정 관리는 앱의 관리 화면에서 한다(0-0 절) |
| ~~`SIGNET_SERVER_NAME`~~ | 쓰지 않는다. 화면에는 서버 주소의 호스트를 보인다 |

클라이언트에서 할 일:

1. `build.rs` 가 저장소 최상위(`../.signet.env`)를 읽어 위 세 값을 `cargo:rustc-env=` 로 넘긴다. 파일이 없거나 키가 없으면 빈 문자열. `cargo:rerun-if-changed` 로 파일을 건다.
2. `settings.rs` 의 `DEFAULT_SERVER` 는 `option_env!` 로 받는다. 비어 있으면 첫 실행 안내에서 서버 주소를 먼저 묻는다(https 만, 끝이 `/ops/v1`). 값이 있으면 앱은 그 서버로 고정된다(0-A 절).
3. ~~계정 주소가 비어 있으면 "브라우저에서 열기" 버튼을 감춘다.~~ → 계정 주소와 그 단추는 없앴다.
4. 화면 문구의 서버 이름은 설정된 서버 주소의 호스트를 쓴다.
5. 시험 코드의 주소는 `example.com` 으로.
6. `signet-client/README.md` 의 서버 이름도 "서버 계정"으로.

실행 파일에는 빌드한 사람의 값이 들어간다(직접 빌드해 쓰는 프로그램이라 그것이 의도다). 저장소에는 들어가지 않는다.


이 문서는 **Windows 개발 PC 의 Claude Code** 가 읽고 `signet-client` 를 만들기 시작하기 위한 것이다.
서버 쪽은 이미 돌고 있다. 주고받는 형식은 [../docs/ops-api-spec.md](../docs/ops-api-spec.md), 실제 응답은 [../docs/examples/](../docs/examples/) 에 있다. 먼저 그 둘을 읽는다.

## 1. 무엇을 만드나

Windows 트레이에 상주하는 **git 서명 키 관리 에이전트** (Rust).

| 기능 | 내용 |
|---|---|
| 서명 중계 | git 이 커밋에 서명할 때 부르는 프로그램(`gpg.ssh.program`) 자리에 들어가, 키가 잠겨 있으면 암호 창을 띄우고 서명을 진행한다 |
| 잠금 관리 | 트레이 아이콘으로 잠금 상태 표시, 수동 잠금, 자동 잠금 |
| 서버 조회·알림 | 서버 창구에서 배포 상태와 사건을 받아 창과 Windows 알림으로 보여 준다 |

## 2. 배경 — 왜 만드나

- 사용자의 홈 서버는 push 되면 자동 배포한다(`shop` main, `shop-dev` dev, `blog` main).
- 지금은 GitHub 러너가 배포한다. GitHub 계정이 침해되면 서버가 넘어간다.
- 그래서 **허용된 키로 서명된 커밋만 배포**하는 방식으로 바꾸는 중이다. 서버는 지금 서명을 판정해 기록만 하는 관찰 모드다.
- 개발·커밋·push 는 모두 이 PC 의 Claude Code 가 한다. IDE 는 쓰지 않는다. 그래서 서명은 **명령줄 git 이 부르는 경로**만 다루면 된다.
- 사용자는 터미널 명령으로 키를 잠그고 푸는 방식이 불편하다고 했다. 이 앱이 그것을 대신한다.

## 3. 사용자가 정한 것 (바꾸지 말 것)

1. **Rust** 로 만든다.
2. 실행하면 **`gpg.ssh.program` 에 등록할지 묻고**, 나중에 **옵션에서도 등록·해제**할 수 있어야 한다.
   - 등록 전의 값을 저장해 두었다가 해제할 때 되돌린다.
   - 다른 프로그램이 값을 바꿔 놓았으면 옵션에 "등록 해제됨"으로 보인다.
   - 적용 범위(global / 저장소별)를 고를 수 있다.
3. 키 암호는 **부팅 후(또는 세션 시작 후) 첫 사용 때 한 번** 입력한다. 터미널 명령 없이 창으로.
4. 서버와는 **조회와 알림이 기본**이다. 서버에 보내는 명령은 좁게 둔다(2026-12-21 에 고쳐 정함): 공개 키 등록(5번), 스택 추가·제외·재배포, 일시정지·재개까지이고, 전부 계정의 역할 확인을 거친다. 임의 명령 실행이나 검사를 건너뛰는 배포는 만들지 않는다.
5. **공개 키 등록은 앱에서**: 계정 정보(example.com 아이디·비밀번호)를 입력받아 등록하고, 서버가 OTP 를 요구하면 그때 코드를 추가로 묻는다. ~~OTP 등록·비밀번호 변경은 앱에서 하지 않는다~~ → 서버 0.12 부터 앱의 관리 화면에서 한다(0-0 절). OTP 는 선택이다. 다만 서버 0.13 부터 관리 계정은 OTP 가 필수다(2026-12-21, 사용자 요청, 0-D 절).
6. 실행 파일은 **이 PC 에서 소스로 직접 빌드**한다. 릴리스 내려받기·자동 업데이트 기능을 만들지 않는다.
7. ~~암호화·서명 알고리즘을 직접 구현하지 않는다~~ → 2026-12-21 사용자가 이 규칙을 뺐다. 서버 0.13 에 맞춰 계정 비밀번호의 scrypt 를 앱이 직접 계산하게 되었기 때문이다(`src/pwhash.rs`, RFC 7914 시험 값과 서버가 낸 값으로 확인). 서명은 지금도 Windows 의 OpenSSH(`C:\Windows\System32\OpenSSH\`)에 맡긴다. (지금은 `C:\Program Files\OpenSSH\` 가 있으면 그것을 먼저 쓴다. 0-A 절)
8. `Cargo.lock` 을 커밋하고 의존성은 최소로 둔다. 추가할 때마다 이유를 README 에 한 줄 남긴다.
9. 개인 키·토큰·서명 기록은 저장소 밖(사용자 폴더)에 둔다.

## 4. 서버 창구 — 바로 쓸 수 있는 것

| 항목 | 값 |
|---|---|
| 기준 주소 | `https://example.com/ops/v1` |
| 인증 | `Authorization: Bearer sgt_…` |
| 토큰 | 키 등록(`POST /signers`)의 응답으로 받는다. 서버에 접속할 필요가 없다 |

```powershell
# 동작 확인 (토큰을 $t 에 넣고)
curl.exe -s -H "Authorization: Bearer $t" https://example.com/ops/v1/status
curl.exe -s -H "Authorization: Bearer $t" "https://example.com/ops/v1/events?wait=0"
```

### 키 등록 — 앱의 첫 실행 화면

```powershell
# 형식 확인용. 실제로는 앱이 한다. OTP 가 꺼져 있으면 otp 를 뺀다.
$body = @{ username="…"; password="…"; public_key=(Get-Content $env:USERPROFILE\.ssh\git_signing.pub); name="dev-pc" } | ConvertTo-Json
curl.exe -s -X POST -H "Content-Type: application/json" -d $body https://example.com/ops/v1/signers
```

```json
{"status": "accepted", "principal": "dev-pc",
 "fingerprint": "SHA256:b7Qe2RtY9uIoP4aSdF6gHjK1lZxC8vBnM3wEr5TyU0k", "token": "sgt_…"}
```

앱의 흐름:

1. 키 파일을 고르거나 새로 만든다 → 기기 이름, 아이디, 비밀번호를 입력받는다.
2. `otp` 없이 보낸다. `{"error": "otp_required"}` 가 오면 OTP 칸을 띄워 다시 보낸다.
3. 202 를 받으면 `token` 을 Windows 자격 증명 관리자에 저장하고, 비밀번호·OTP 는 메모리에서 지운다.
4. `GET /signers` 에 `fingerprint` 가 보일 때까지 2초 간격으로 확인한다(보통 몇 초).
5. 토큰을 잃어버렸으면 같은 키로 다시 등록한다 — 키는 그대로, 토큰만 새로 나온다.

오류 코드 전체와 규칙(OTP 코드는 한 번만 쓸 수 있다 등)은 인터페이스 문서 5절.

등록 직후 서버가 내는 사건:

```json
{"id": "000007", "at": "2026-12-19T06:44:57Z", "severity": "critical", "type": "signer_added",
 "title": "서명 키 등록: e2e-test",
 "detail": "SHA256:b7Qe2RtY9uIoP4aSdF6gHjK1lZxC8vBnM3wEr5TyU0k · 127.0.0.1 · OTP 없이",
 "principal": "e2e-test", "fingerprint": "SHA256:b7Qe2RtY9uIoP4aSdF6gHjK1lZxC8vBnM3wEr5TyU0k",
 "ip": "127.0.0.1"}
```

### 전달되는 정보의 원형

`GET /status` — 스택 하나와 호스트 부분 (전체는 [examples/status.json](../docs/examples/status.json))

```json
{
  "generated_at": "2026-12-19T06:23:17Z",
  "mode": "observe",
  "stacks": [{
    "name": "shop", "repo": "octocat/shop", "branch": "main", "mode": "observe",
    "deployed_commit": "61b891eb9e7ce0da28826b9c1bca5fc0fd280662", "deployed_at": null,
    "github_tip": "61b891eb9e7ce0da28826b9c1bca5fc0fd280662",
    "github_tip_subject": "README 오타 수정",
    "github_tip_seen_at": "2026-12-19T06:22:15Z",
    "signature": {"status": "none", "principal": null, "fingerprint": null, "kind": null},
    "ci": {"state": "passed", "total": 4},
    "in_sync": true, "state": "idle"
  }],
  "containers": {"running": 17, "total": 18, "unhealthy": []},
  "host": {
    "disk": [{"mount": "/", "used_pct": 41, "free_gb": 212}],
    "reboot_required": false,
    "updates": {"pending": 4, "security": 0},
    "cert_expires_at": "2027-02-20T09:00:00Z",
    "ups": {"status": "online", "low_battery": false, "charge_pct": 100, "runtime_s": 2700},
    "ssh_banned": []
  },
  "backups": {"shop-db": {"last_ok_at": "2026-12-18T19:30:09Z", "last_result": "ok"}}
}
```

`GET /events?since=000002` — 사건 묶음

```json
{
  "events": [
    {"id": "000003", "at": "2026-12-19T06:22:41Z", "severity": "warning",
     "type": "signature_rejected", "title": "blog: 서명 없음",
     "detail": "7afeb5d README 오타 수정 (관찰 모드 — 배포에는 영향 없음)",
     "stack": "blog", "commit": "7afeb5d819bf95075ad49c03c5e509343a414158",
     "signature": "none"},
    {"id": "000004", "at": "2026-12-19T06:22:54Z", "severity": "info",
     "type": "daily_summary", "title": "일일 요약 2026-12-19",
     "detail": "컨테이너 17/18 · 백업 shop-db: ok · 보안 업데이트 0건"}
  ],
  "cursor": "000004"
}
```

받는 순서, 재시도 규칙, 사건 종류 전체는 인터페이스 문서 4절에 있다. 구현할 때 지킬 것 세 가지:

- 모르는 필드는 무시, 모르는 enum 값·사건 종류는 오류로 처리하지 않는다 (serde 에서 `deny_unknown_fields` 를 쓰지 않고, enum 에는 `#[serde(other)]` 를 둔다).
- `null` 이 올 수 있는 필드가 많다. 문서의 표를 보고 `Option` 으로 받는다.
- `id`·`cursor` 는 숫자가 아니라 문자열로 다룬다.

## 5. 서명 중계 — 설계 제안 (PC 에서 확인하며 정할 것)

여기부터는 서버에서 확인할 수 없었던 부분이다. **제안이며, Windows 에서 실제 동작을 확인한 뒤 확정한다.**

### git 이 서명 프로그램을 부르는 방식

`gpg.format=ssh` 일 때 git 은 `gpg.ssh.program`(기본값 `ssh-keygen`)을 다음처럼 부른다.

| 용도 | 인자 (git 2.34 이후 기준) |
|---|---|
| 서명 | `-Y sign -n git -f <키 파일> [-U] <서명할 내용이 든 임시 파일>` → 옆에 `<임시 파일>.sig` 가 생겨야 한다 |
| 확인 | `-Y find-principals …`, `-Y verify …`, `-Y check-novalidate …` |

- 먼저 **실제 인자를 기록하는 것부터** 한다: 받은 인자를 로그에 적고 그대로 `ssh-keygen.exe` 에 넘기는 최소 프로그램을 만들어 `git commit -S` 와 `git log --show-signature` 를 돌려 본다.
- 서명 외의 호출(`find-principals`, `verify` 등)은 손대지 않고 그대로 넘긴다. 종료 코드, 표준 출력, 표준 오류도 그대로 전달한다.

### 구성 제안

| 실행 파일 | 역할 |
|---|---|
| `signet.exe` | 트레이 상주. 잠금 상태, 암호 창, 설정, 서버 조회·알림 |
| `signet-sign.exe` | `gpg.ssh.program` 에 등록되는 작은 중계 프로그램. git 이 부를 때만 뜬다 |

서명 요청 한 번의 흐름:

1. git 이 `signet-sign.exe -Y sign …` 을 부른다.
2. 중계 프로그램이 트레이 앱에 "서명 요청"을 알린다(이름 있는 파이프, 현재 사용자만 접근하도록 제한).
3. 키가 잠겨 있으면 트레이 앱이 암호 창을 띄운다. 창에는 **어느 저장소의 어떤 커밋인지** 보여 준다.
4. 풀리면 중계 프로그램이 `ssh-keygen.exe` 를 그대로 실행해 서명을 만든다.
5. 트레이 앱이 서명 기록(시각, 저장소, 브랜치)을 남긴다.

### 키를 "잠금 해제된 상태"로 두는 방법 — 두 가지 중 선택

| 방식 | 내용 | 따져 볼 점 |
|---|---|---|
| A. Windows ssh-agent | 암호를 받으면 `ssh-add` 로 에이전트에 올리고, 잠글 때 `ssh-add -d` 로 내린다. git 의 `user.signingkey` 는 공개 키 파일을 가리킨다 | Windows 의 ssh-agent 는 올린 키를 **재부팅 뒤에도 기억**한다. "부팅 후 첫 사용 때 암호"를 지키려면 앱이 시작할 때(그리고 로그아웃 때) 키를 내려야 한다. 앱이 꺼져 있는 동안 키가 올라가 있으면 암호 없이 서명된다 — 중계 프로그램이 "트레이 앱이 없으면 서명 거부"하도록 해야 한다 |
| B. 앱이 암호를 메모리에 보관 | 풀린 동안 암호를 메모리에만 두고, 서명할 때마다 `ssh-keygen` 에 `SSH_ASKPASS` 로 넘긴다 | 에이전트에 의존하지 않아 앱이 꺼지면 반드시 잠긴다. 대신 암호가 프로세스 메모리에 있다(잠글 때 지운다). `SSH_ASKPASS` 가 Windows 의 OpenSSH 에서 창 없이 동작하는지 확인 필요 |

서버에서 본 판단으로는 **B 가 사용자의 요구("부팅하면 잠겨 있어야 한다")에 더 잘 맞는다.** 다만 Windows 에서의 동작을 확인하지 못했으므로 둘 다 작은 시험으로 확인한 뒤 정한다.

### 덧붙이면 좋은 기능 (사용자에게 제안했던 것, 우선순위는 PC 에서 정함)

- 자동 잠금: 일정 시간 미사용, 화면 잠금, 절전 시
- `main` 브랜치에 서명할 때는 매번 확인 창, `dev` 는 풀려 있으면 바로
- 서명 기록 창, 그리고 **낯선 커밋 경고**: `/status` 의 `github_tip` 이 내 서명 기록에 없는 커밋이면 경고
- 내 키의 지문이 `/signers` 에 있는지 표시
- 서버 정보가 오래됐을 때(`generated_at` 이 3분 이상 전) 표시

## 6. 사용자가 해야 하는 일

1. **서명 키 만들기** (아직 없다면):
   ```powershell
   ssh-keygen -t ed25519 -C "git-signing" -f $env:USERPROFILE\.ssh\git_signing
   ```
   암호를 반드시 건다.
2. **(권장) OTP 켜기**: 앱의 관리 화면 → 내 계정 → OTP 켜기(서버 0.12 부터. 그 전에는 브라우저의 계정 관리였다). 켜면 로그인과 키 등록에 6자리 코드가 필요해진다.
3. **공개 키 등록**: 앱의 등록 화면에서 한다(4절). 앱이 생기기 전에는 4절의 `curl.exe` 예시로 할 수 있다.
4. git 서명 설정(앱이 `gpg.ssh.program` 을 등록하기 전의 기본값):
   ```powershell
   git config --global gpg.format ssh
   git config --global user.signingkey "C:/Users/<이름>/.ssh/git_signing.pub"
   git config --global commit.gpgsign true
   git config --global tag.gpgsign true
   ```

## 7. 만드는 순서 제안

| 단계 | 내용 | 끝났다는 기준 |
|---|---|---|
| 1 | `cargo init` (이 폴더 안), 인자를 기록하고 그대로 넘기는 `signet-sign` | `git commit -S` 가 이 프로그램을 거쳐 성공하고, 서버 `/status` 의 `signature.status` 가 `valid` 로 바뀜 |
| 2 | 키 등록(`POST /signers`, OTP 재요청 처리)과 조회 클라이언트: `/status`, `/events` long-poll, cursor 저장 | 명령줄에서 상태 출력, 서버가 낸 사건이 1~2초 안에 찍힘 |
| 3 | 트레이 앱 뼈대: 아이콘, 메뉴, 알림 | 사건이 Windows 알림으로 뜸 |
| 4 | 잠금·암호 창 (5절의 A/B 결정 후) | 재부팅 뒤 첫 커밋에서 암호 창이 뜨고, 그 뒤로는 안 뜸 |
| 5 | `gpg.ssh.program` 등록 묻기 + 옵션 | 등록·해제·이전 값 복원이 동작 |
| 6 | 자동 잠금, 서명 기록, 낯선 커밋 경고 | — |

1단계가 끝나면 서버 쪽에 알려 준다. 서명이 `valid` 로 찍히는 것을 서버에서 확인한 뒤에야 서버를 "서명된 것만 배포"로 바꿀 수 있다.

## 8. 서버 쪽 현재 상태 (2026-12-19 저녁 기준)

- 스택 4개(shop, shop-dev, blog, wiki)가 모두 `enforce` 다. **서명한 커밋만 배포된다.** GitHub 러너는 제거했다.
- 서명 키 `alice` 가 등록돼 있고, example.com 계정의 OTP 는 켜져 있다.
- 서명 없는 커밋을 올리면 `deploy_rejected`(critical) 가 난다. 그 위에 서명한 커밋을 올리면 함께 배포된다.
- shop·shop-dev 는 GitHub 의 `ci` 워크플로 통과를 기다린 뒤 배포한다. blog·wiki 는 CI 조건이 없다.
- 저장소의 `.github/workflows/deploy*.yml` 은 GitHub 에서 꺼 둔 상태다. 지워도 된다(서명한 커밋으로).
- 원격 스택 추가가 켜져 있다. 허용 소유자는 `octocat`, 배포 폴더는 `/srv/apps/<스택 이름>`.
- 서버의 GitHub 토큰은 저장소 목록은 읽지만 비공개 저장소의 브랜치는 못 읽는다(`branches: null`). 토큰에 Contents 읽기를 주면 채워진다.

## 9. API 전체 구조 (v0.5)

앱이 서버와 주고받는 것의 전부다. 필드 하나하나의 설명은 [../docs/ops-api-spec.md](../docs/ops-api-spec.md), 실제 응답은 [../docs/examples](../docs/examples/).

### 9.1 주소와 인증

기준 주소 `https://example.com/ops/v1`. 인증이 세 가지다.

| 종류 | 인증 | 수명 | 용도 |
|---|---|---|---|
| 조회 토큰 | `Authorization: Bearer sgt_…` — 키 등록 응답으로 받는다 | 폐기할 때까지. 자격 증명 관리자에 저장 | 상태·기록·알림·저장소 목록을 읽는다 |
| 계정 | 본문의 `username`·`password`·`otp` — example.com 계정 | 요청 한 번 | 키 등록, 로그인 |
| 관리 세션 | `Authorization: Bearer sgs_…` — 로그인 응답으로 받는다 | 10분. **메모리에만** 둔다 | 스택 추가·제외 |

조회 토큰으로는 아무것도 바꿀 수 없다. 바꾸는 일은 계정 확인(스택은 OTP 필수)을 거친 세션으로만 한다. 앱은 비밀번호·OTP·세션을 저장하지 않는다.

### 9.2 전체 목록

| 메서드 | 경로 | 인증 | 하는 일 | 명세 |
|---|---|---|---|---|
| GET | `/status` | 토큰 | 스택별 배포 상태, 컨테이너·디스크·UPS·백업·인증서, 원격 추가 설정 | 3.1 |
| GET | `/deploys?limit=20` | 토큰 | 최근 배포 기록(최신 먼저) | 3.2 |
| GET | `/deploys/{id}` | 토큰 | 기록 하나 + 단계별 시간 + 로그 | 3.3 |
| GET | `/signers` | 토큰 | 서버가 허락하는 서명 키 목록 | 3.4 |
| GET | `/events?since=&wait=25&limit=100` | 토큰 | 알림(long-poll) | 4 |
| GET | `/repos` | 토큰 | 서버 토큰 주인의 저장소·브랜치 목록, 이미 등록된 스택 표시 | 6.2 |
| POST | `/signers` | 계정(+OTP) | 서명 키 등록, 조회 토큰 발급 | 5 |
| POST | `/session` | 계정+OTP 필수 | 로그인 → 관리 세션 발급, 저장소 목록 갱신 | 6.1 |
| POST | `/session/end` | 세션 | 세션 끝내기 | 6.1 |
| POST | `/stacks` | 세션 | 스택 등록(또는 제외했던 것 복구) | 6.3 |
| POST | `/stacks/remove` | 세션 | 스택 제외(자동 배포 중지) | 6.4 |
| POST | `/stacks/redeploy` | 세션 | 실패한 끝 커밋 재시도 | 6.9 |

그 밖의 경로·메서드는 404 또는 405 다.

### 9.3 공통 오류

| 코드 | `error` | 뜻 |
|---|---|---|
| 401 | `unauthorized` | 조회 토큰이 없거나 틀림(폐기됨 포함) → 키 등록을 다시 해 새 토큰을 받는다 |
| 401 | `invalid_credentials` | 아이디·비밀번호 틀림 |
| 401 | `otp_required` | OTP 코드를 넣어 다시 보낸다(틀린 시도로 세지 않는다) |
| 401 | `otp_invalid` | 코드가 틀렸거나 이미 쓴 코드 → 다음 코드를 기다린다 |
| 401 | `session_required` | 관리 세션이 없거나 만료됨 → 다시 로그인 |
| 403 | `otp_setup_required` | OTP 필수인 서버에서 OTP 가 없는 계정 → 관리 화면의 내 계정에서 OTP 를 켜라고 안내 (0-0 절 "짚어 둘 것") |
| 400 | `bad_request`, `invalid_name`, `invalid_key`, `invalid_repo`, `invalid_branch` | 입력 확인 |
| 404 | `not_found` | 없는 경로, 없는 배포 id, 또는 서버에서 요청 창구가 꺼짐 |
| 405 | (본문 없음) | 허용되지 않은 메서드 |
| 429 | `rate_limited` | `Retry-After: 600` — 같은 주소에서 10분에 5번 틀림 |
| 500 / 503 | `unavailable` / `not_ready` | 잠시 뒤 다시 |

### 9.4 조회 응답의 뼈대

```
GET /status
{ generated_at, server_version{commit,dirty,installed_at}, mode,
  remote_stacks{enabled, owner, templates[]},
  stacks[]{ name, repo, branch, mode, managed, deploy_key,
            state, in_sync, deploying, waiting_ci,
            deployed_commit, deployed_at,
            github_tip, github_tip_subject, github_tip_seen_at,
            signature{status, principal, fingerprint, kind},
            ci{state, total},
            last_deploy{id, commit, result, failed_step, reason, finished_at} | null },
  containers{running, total, unhealthy[]} | null,
  host{ disk[]{mount, used_pct, free_gb}, reboot_required, updates{pending, security},
        cert_expires_at, ups{status, low_battery, charge_pct, runtime_s} | null, ssh_banned[] },
  backups{ <이름>{last_ok_at, last_result} } }

GET /deploys            → { deploys[] }          GET /deploys/{id} → 항목 하나 + log
  항목: { id, stack, branch, commit, subject, signer, signer_fingerprint,
          started_at, finished_at, result, failed_step, reason,
          steps[]{name, seconds, ok}, manual }

GET /signers            → { signers[]{principal, key_type, fingerprint, comment} }
GET /repos              → { fetched_at, owner, error,
                            repos[]{name, full_name, private, default_branch, pushed_at, description,
                                    branches[] | null, stacks[]{name, branch}} }
GET /events             → { events[]{id, at, severity, type, title, detail, …}, cursor }
```

값의 종류:

| 필드 | 값 |
|---|---|
| `stacks[].mode` | `observe`(판정만) / `enforce`(signet 이 배포) |
| `stacks[].state` | `idle` / `pending` / `deploying` / `failed` / `rejected` / `skipped` / `waiting_repo` |
| `signature.status` | `valid` / `untrusted` / `none` |
| `ci.state`, `waiting_ci` | `passed` / `failed` / `pending` / `none` / `unknown` |
| 배포 `result` | `succeeded` / `failed` / `rejected` / `skipped` / `observed` |
| 사건 `severity` | `info` / `warning` / `critical` |

모르는 필드는 무시하고, 모르는 값은 "알 수 없음"으로 표시한다. 분기는 `type`·`result`·`state` 로 하고, `title`·`detail`·`reason`·단계 이름은 서버가 준 문자열을 그대로 보여 준다.

### 9.5 사건 종류

| 묶음 | `type` |
|---|---|
| 커밋 판정 | `commit_seen`, `signature_rejected`, `non_fast_forward` |
| 배포 | `deploy_started`, `deploy_succeeded`, `deploy_failed`, `deploy_rejected`, `deploy_skipped`, `deploy_observed` |
| 스택 | `stack_added`, `stack_removed`, `stack_rejected` |
| 서명 키 | `signer_added`, `signer_token_renewed`, `signer_rejected` |
| 서버 | `container_unhealthy`, `container_recovered`, `ups_on_battery`, `ups_restored`, `ssh_ban`, `backup_failed`, `backup_ok`, `reboot_required`, `cert_expiring`, `daily_summary`, `test` |

`critical` 은 놓치면 안 되는 것이다: 배포 실패·거부, 키 등록, 스택 추가·제외, 정전, 강제 푸시. 내가 하지 않은 `signer_added`·`stack_added` 가 보이면 침해로 보고 대응한다.

### 9.6 흐름

**push 한 뒤** — 앱은 `/events` 만 듣고 있으면 된다.

```
commit_seen(서명 확인) → [CI 대기: state=pending, waiting_ci=pending] → deploy_started → deploy_succeeded
                                                                              └→ deploy_failed  → GET /deploys/{deploy_id} 로 단계·로그 표시
서명 없음·모르는 키     → signature_rejected → deploy_rejected
CI 실패·시간 초과       → deploy_skipped
```

배포 관련 사건에는 `deploy_id` 가 있다. push 부터 배포 시작까지 보통 1~2분(감시 1분 + 확인 30초), CI 가 있으면 그 시간이 더해진다.

**스택 추가** — 앱에 새로 만들 화면. 순서를 바꾸지 않는다: 로그인 → 저장소 → 브랜치 → 등록.

```
0. GET /status → remote_stacks.enabled 가 false 면 기능을 숨긴다
1. 로그인 창: 아이디·비밀번호 → POST /session
     otp_required 가 오면 OTP 칸을 띄워 다시 보낸다 → 200 {session, expires_in}
     otp_setup_required 면 OTP 설정 안내로 끝낸다 (계정 주소를 여는 단추는 두지 않는다)
2. GET /repos (조회 토큰) — fetched_at 이 로그인 시각 이후가 될 때까지 1초 간격, 최대 15초
     저장소 목록을 보여 준다(최근 push 순, 비공개 표시, 이미 등록된 스택 표시)
3. 저장소를 고르면 그 항목의 branches 를 보여 준다
     branches 가 null 이면 default_branch 를 채우고 직접 입력도 받는다
     고른 브랜치가 stacks[] 에 있으면 "이미 등록됨"으로 막는다
4. 스택 이름: 저장소 이름에서 만든 기본값(소문자, 허용 외 글자는 -)을 보여 주고 고칠 수 있게 한다
5. POST /stacks (세션) → 202 (접수)
6. /events 에서 stack_added 또는 stack_rejected 를 기다린다(몇 초). rejected 면 detail 을 그대로 보여 준다
7. stack_added 의 deploy_key 를 보여 주고(복사 버튼) "GitHub 에 배포 키 등록" 버튼
     → https://github.com/<repo>/settings/keys/new   (Allow write access 는 끄라고 안내)
8. /status 의 그 스택이 waiting_repo 에서 벗어나면 등록 완료. 이후는 "push 한 뒤" 흐름과 같다
9. 창을 닫을 때 POST /session/end
```

도메인·헬스체크는 입력받지 않는다. 도메인은 저장소의 `signet.config.toml` 이 정한다. 저장소의 compose 파일에 `healthcheck` 가 있으면 서버가 그것이 통과할 때까지 기다리고, 없으면 컨테이너가 떠 있는지만 본다(명세 6.7). 등록 화면에 이 한 줄을 안내로 적어 둔다.

**스택 제외** — 스택 목록의 항목에서. 세션이 없으면 먼저 로그인 창을 띄운다. 확인 창에 "자동 배포만 멈춘다. 서버의 폴더·컨테이너와 GitHub 저장소는 그대로다"를 적는다. `POST /stacks/remove` → `stack_removed`. 같은 내용으로 다시 등록하면 복구된다.

**키 등록** — 4절과 명세 5절 그대로.

### 9.7 앱에서 지킬 것 (스택 기능)

- 스택 요청은 조회 토큰이 아니라 관리 세션으로만 된다. 세션은 10분이고 저장하지 않는다. 만료되면(`session_required`) 로그인 창을 다시 띄운다.
- 202 는 성공이 아니라 접수다. 결과는 반드시 사건으로 확인한다.
- 저장소는 목록에서만 고른다. 소유자·배포 폴더·배포 절차를 입력하는 칸을 두지 않는다.
- OTP 코드는 한 번만 쓸 수 있다. 로그인이 `otp_invalid` 로 돌아오면 같은 코드로 다시 보내지 않는다.
- 도메인은 앱에서 입력받지 않는다. 주소를 여는 일은 서버의 리버스 프록시가 하고 signet 은 관여하지 않는다(0.9.0 에서 `[expose]`·`[edge]` 는 없어졌다). 서버 설정에 `url` 을 적은 스택만 `/status` 의 `stacks[].url` 로 주소가 오고, 앱은 그것을 링크로 보여 주기만 한다.
- 배포 단계도 저장소가 정한다(`signet.config.toml [deploy]`, 명세 6.7). 배포 기록의 단계 이름에 `배포 전: …`, `배포 후: …` 가 나올 수 있다. 앱은 단계 이름을 그대로 보여 주면 된다.
- `dns_missing` 사건은 0.9.0 부터 나오지 않는다. 옛 기록에 남은 것은 다른 사건처럼 글자 그대로 보여 주면 된다.
- 0.10 서버(`server_version.version`)의 스택에는 일시정지·재개 단추를, 승인을 기다리는 스택(`approval.state == "pending"`)에는 승인·거부 단추를, `remote_rollback` 이 켜져 있고 `rollback_to` 가 있으면 되돌리기 단추를 둔다(명세 6.10~6.12). 전부 재배포와 같은 창(로그인 → 확인 → 결과 사건)으로 보낸다. 승인에는 창을 열 때의 `approval.commit` 을, 되돌리기에는 `rollback_to` 에서 고른 커밋을 그대로 보낸다.
- 역할은 로그인 응답의 `can`·`role` 로 안다. 할 수 없는 일이면 보내지 않고 `권한이 없습니다.` 를 보인다. 서버의 `403 forbidden` 도 같은 문구다.
- 배포가 `failed`·`skipped` 로 끝난 스택에는 "재배포" 버튼을 둔다 → `POST /stacks/redeploy`(세션). 접수 뒤 `deploy_retry`, 이어서 `deploy_started` 가 온다. `rejected`(서명) 에는 버튼을 두지 않는다.
