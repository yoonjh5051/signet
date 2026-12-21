# signet-server 인수인계: 0.10부터 0.13까지 (2026-12-20)

> 이 문서의 `example.com`, `octocat`, `alice`는 자리 표시다. 특정 서버의 주소나 이름은 이 저장소 어디에도 적지 않는다.

## 0. 이 문서

Windows 개발 PC에서 저장소를 읽고 쓴 계획이다. 받는 쪽은 **Linux에서 서버 시험을 돌릴 수 있는 Claude Code**다. 이 PC에서는 서버 시험(`signet-server/tests`)이 돌지 않아서 서버 쪽 일을 넘긴다.

- 아직 아무것도 구현하지 않았다. 코드는 0.9.0 그대로다.
- 계획은 코드를 읽고 세운 것이고 실행해서 확인한 것이 아니다. 아래에서 함수 이름으로 가리킨 곳은 읽은 그대로지만, 설계가 실제로 맞물리는지는 만들면서 확인해야 한다. 어긋나는 곳이 나오면 이 문서보다 코드와 2절의 원칙을 따른다.
- 서버(`signet-server`), 명세(`docs/ops-api-spec.md`), 응답 예시(`docs/examples/`)가 넘기는 범위다. 앱(`signet-client`)은 Windows에서만 빌드되므로 이 PC에서 이어서 만든다. 앱이 무엇을 기대하는지는 10절에 적었다.
- 먼저 읽을 것: [README.md](README.md)의 "보안 설정"과 "보안 설계", [../docs/ops-api-spec.md](../docs/ops-api-spec.md), [../signet-client/HANDOVER.md](../signet-client/HANDOVER.md) 3절.
- 3절의 "정해야 할 것"은 사용자가 아직 답하지 않았다. 적어 둔 기본값으로 진행하되, 그 항목에 닿는 일을 시작하기 전에 사용자에게 한 번 확인한다.
- 커밋과 push는 사용자가 시킬 때 한다.

만들려는 것은 두 갈래다.

| 갈래 | 내용 | 원칙 |
|---|---|---|
| 누구에게나 필요한 것 | 사건에 계정 이름, 앱 밖 알림, 일시정지, 기본 웹 페이지 | 기본 기능으로 넣는다 |
| 여럿이 쓸 때 필요한 것 | 계정 역할, 스택별 서명자, 관리자 승인 뒤 배포, 서버 묶음 | **설정으로 켠다. 기본은 꺼져 있다** |

혼자 쓰는 서버가 설정을 건드리지 않고 올렸을 때 0.9.0과 똑같이 동작해야 한다. 이것이 모든 단계의 통과 기준이다.

## 0-A. 과한 동작 점검 (2026-12-21, 0.13.0 뒤) — 고친 것

사용자가 "모든 동작에서 과한 부분이 있나" 확인을 요청해서, 원격 요청, 서버 부품의 권한, 앱·명령줄 도구를 나눠 읽었다. 앱과 명령줄 도구에서 나온 것은 같은 날 PC 에서 고쳤다([../signet-client/HANDOVER.md](../signet-client/HANDOVER.md) 0-B 절). 서버 것은 같은 날 `v0.13-followups` 브랜치에서 아래처럼 고쳤다(0.13.0 에 들어간다, `UPGRADING.md` 0.13.0 절). 처음 찾은 내용은 커밋 `d0e811b` 의 이 절에 있다.

### 심각 (README 의 "창구가 뚫리거나 관리자 계정이 새도 서명 없이는 안 된다"를 깨던 것)

| # | 무엇이었나 | 어떻게 고쳤나 |
|---|---|---|
| A1 | 정책 검사와 `up` 사이에 배포 폴더의 compose·`.env` 가 바뀌면 검사받지 않은 설정이 root 로 올라갔다 | `deploy.policy_check` 가 검사한 `docker compose config --format json` 출력 원문을 `deploy-home/<스택>.compose.json`(600, O_NOFOLLOW, tmp+replace)에 둔다. 검사 시작 때 지우고 통과했을 때만 쓴다. `compose.sh` 는 `SIGNET_COMPOSE_FILE` 이 없으면 시작하지 않고, `docker()` 래퍼가 `COMPOSE_FILE` 로 그 파일만 읽게 한다(build, run, up, exec, ps 모두). 실패 뒤 되돌리기(`deploy.docker("compose", …)`)도 같다. 서버에서 실제 compose 로 확인함: 출력을 다시 `config` 하면 한 글자도 다르지 않고(프로젝트 이름, 프로필, `$$`, 절대 경로 유지), 이 파일로 `up` 해도 컨테이너를 다시 만들지 않으며, `.env` 를 바꿔도 검사한 값이 쓰인다. **남은 것**: 배포 폴더·compose·`.env` 를 덮는 rw 바인드를 기본으로 막는 것은 하지 않았다(이제 그것으로 다음 배포의 설정을 바꿀 수는 없다. 다음 배포의 정책 검사가 다시 본다) |
| A2 | 토큰 교체(`/manage/github op=token`, 서명 없음)가 서명 없는 소유자 추가였다 | root 의 enroll 은 네트워크가 없어(PrivateNetwork) 바꾸기 전에 주인을 조회할 수 없다. 그래서 "믿는 주인"을 따로 둔다: `gh-owner` 에 `trusted <이름>` 줄. 처음 조회한 주인을 믿고, 다른 주인이 되면 `common.trusted_gh_owner()` 가 None 을 돌려 `owners()`·`repos` 에서 빠지며 `gh_token_owner_changed`(critical) 사건. 믿으려면 서명한 `owner_add` 나 서버에서 `gh-owner` 삭제. 예전 한 줄 파일은 그 주인을 믿는다 |
| A3 | 키를 모두 지우면 첫 키 길(승인 없음)이 다시 열렸다 | `enroll.apply` 의 `first` 가 폐기 목록(`REVOKED`)도 비어 있어야 참. 창구의 `any_signer()` 도 같이 본다. 키를 모두 지운 서버는 `signet add-signer` 로 넣는다 |

### 중간

| # | 무엇이었나 | 어떻게 고쳤나 |
|---|---|---|
| B1 | admin 이 `/manage/accounts` 로 자기/남의 `passwd`·`clear_otp` | 창구: 자기 계정의 `passwd`·`clear_otp` 는 `400 self`. 대상이 admin 이거나 `status.json` 의 어느 스택 `approval.approvers` 에 있으면 `approval`(action `account_reset`, target 계정 이름) 없으면 `400 signature_required`. root: 자기 `clear_otp` 거절(자기 `passwd` 는 현재 비밀번호를 확인한 `/manage/password` 의 것이라 둔다), 남의 것은 대상이 admin 이거나 설정의 `approvers` 에 있으면 `check_approval` |
| B2 | `signet-notify` 가 `signet-ops` 그룹으로 계정 파일 등을 읽었다 | 유닛에 `TemporaryFileSystem=/etc/signet:ro /var/lib/signet:ro` 로 덮고 `projects.toml`·`notify-url`·`events.jsonl` 만 `BindReadOnlyPaths`, `notify` 폴더만 `BindPaths`. 같은 설정의 `systemd-run` 으로 서버에서 확인함(계정 파일·토큰·배포 기록 못 읽음, 필요한 셋은 읽음) |
| B3 | 원격 키 등록이 이름 중복을 막지 않았다 | 0-B 에서 더 좁혔다: 첫 키 말고는 새 키가 전부 승인을 기다린다(이름이 겹치든 아니든) |

### 작은 것

| # | 어떻게 고쳤나 |
|---|---|
| C1 | `GET /signers` 의 `pending[].ip`·`account` 는 admin(또는 계정 없는 옛 토큰)에게만. 계정을 지우면(`enroll.manage op=remove`) `drop_account_tokens` 가 그 계정의 조회 토큰을 없앤다 |
| C2 | admin 이 아니면 `/status` 에서 `github`, `backups`, `remote_stacks`, `host.ssh_banned`, `host.updates` 를 뺀다 |
| C3 | 앱 관리 세션은 계정마다 `max(2, sessions // 4)` 개. 같은 계정의 오래된 것부터 밀어낸다. `repos_refresh` 는 admin 로그인에서만, 60초에 한 번 |
| C4 | `enroll.authorize` 가 `require_otp` 서버에서 요청의 `otp` 가 참인지 본다. 창구는 관리 요청에도 `otp` 를 싣는다 |
| C5 | `/repos` 는 admin 만(웹 세션은 전처럼 401, 앱 토큰은 403) |
| C6 | `/manage/password`, `/manage/otp begin` 의 현재 비밀번호 확인을 `recheck` 로 바꿔 로그인과 같은 `_fails` 표에 센다(429) |
| C7 | `signet-verify` 의 `ReadWritePaths` 를 `intake state pub pending` 으로 |
| C8 | `signet-verify`·`signet-repos`·`signet-enroll` 에 `CapabilityBoundingSet=CAP_CHOWN CAP_DAC_OVERRIDE CAP_DAC_READ_SEARCH CAP_FOWNER`, `RestrictAddressFamilies`(verify·enroll `AF_UNIX`, repos 는 `AF_INET AF_INET6 AF_NETLINK` 도), `RestrictNamespaces`, `LockPersonality`. 설치본을 같은 설정의 `systemd-run` 으로 돌려 확인함 |
| C9 | `mirror`·`pending` 750, 묶음과 표시 파일 0640. `accounts/list.json` 은 0-B 에서 바깥 계정 화면 길과 함께 없앴다 |
| C10 | `common.read_untrusted`(O_NOFOLLOW·O_NONBLOCK·보통 파일·크기 한도)로 `notify/health.json`(collect, doctor)과 `read_git_head` 를 읽는다 |
| C11 | 정해진 절차는 `--filter label=com.docker.compose.project=<검사한 설정의 name>`, 나중 정리는 `--filter label=com.docker.compose.project`. `[deploy] prune_images = false` 로 끈다 |
| C12 | 주소가 없거나 `0.0.0.0`·`::` 인 `ports` 는 `allow.ports`(호스트 포트, `"*"` 는 전부)로 허락해야 한다. 기존 서버에는 바꿔야 할 수 있는 동작이라 `UPGRADING.md` 맨 앞에 적었다. 이 서버의 스택은 모두 주소를 정해 열고 있어 걸리지 않는다 |
| C13 | `signet-ops` 의 `Wants=docker.service` 를 뺐다(`After=` 는 둔다) |

문서 어긋남(실패 표 4096)은 README 를 코드에 맞췄다(가득 차면 오래된 주소부터 비운다).

### 과하지 않았던 곳

스택 작업의 역할 확인(양쪽, root 가 저장소 범위와 `can_approve` 도 다시 본다), 서명 승인 검증(서버 id, 동작·대상, 10분, 1회용 nonce, 폐기 키), `.env`·compose 허용 목록·`OWNER_KEYS` 는 원격으로 닿을 길이 없음, 웹의 CSRF 확인, 요청 크기 4096, ops 유닛 격리, docker 그룹·sudoers 없음, `setpriv --clear-groups`, root 가 미러에서 git 을 돌리지 않음, 함께 배포의 상한과 잠금, 기록 보관 기간.

### 서버에 올린 뒤 확인할 것

- compose 스택 하나를 재배포해 기록의 단계가 전과 같고 `deploy-home/<스택>.compose.json` 이 600 으로 남는지.
- `signet doctor` 문제 없음, `systemctl status signet-notify` 가 성공하는지(알림 주소가 있는 서버), 저장소 목록이 앱에서 보이는지(admin).
- 앱의 할 일: `account_reset` 승인 붙이기, `/status`·`/signers` 의 빠진 키 다루기, `/repos` 403 처리([../signet-client/HANDOVER.md](../signet-client/HANDOVER.md)).

## 0-B. 재점검 뒤 고친 것 (2026-12-21, 0.13.0 에 들어간다)

0-A 를 고친 뒤 서브에이전트 셋(원격 요청, 부품 권한, 배포 정책)으로 다시 읽고, 나온 것을 직접 확인한 다음 사용자 결정에 따라 한 번에 고쳤다.

### 사용자 결정: 바깥 계정 화면 길(web_requests)을 없앤다

"첫 관리 계정은 서버 명령으로 만들고, 앱에서는 첫 인증서 말고는 발급을 전부 서명으로 한다." 그래서:

- `[accounts] web_requests`·`default_role`·`web_roles`, `/var/lib/signet/accounts/`(requests, list.json), `signet confirm-account`, 계정의 `unconfirmed` 를 없앴다(`admin.apply_request`, `enroll.account_requests`, `signet-enroll.path` 의 그 줄). 그 길로는 기본 역할 `admin` 계정이 생겼고, 이 서버에서는 컨테이너(uid 10001)가 그 폴더를 물고 있었다.
- `[accounts] signer_requires`(설정 파일과 웹 설정의 `signer_approval`)도 없앴다. 첫 키 뒤의 새 키는 늘 승인을 기다린다. `/manage/settings` 의 `signer_approval` 은 `true` 로만 보이고, 끄려 하면 `400 fixed`.
- 앱에서 하는 "발급"에는 이미 허용된 키의 서명 승인이 붙어야 한다(`enroll.check_approval`, root 가 판단).

| 동작 | action | target | 비고 |
|---|---|---|---|
| 계정 만들기 | `account_add` | `<이름>:<역할>:<pw.hash 앞 16자>` | 창구는 앱이 계산한 scrypt 기록(`pw`)을 그대로 싣는다. 창구가 비밀번호나 역할을 바꿔치면 맞지 않는다 |
| admin 으로 올리기 | `account_admin` | `<이름>` | 다른 역할로 바꾸는 것은 전처럼 서명 없이 |
| 남의 비밀번호 재설정 | `account_reset` | `passwd:<이름>:<pw.hash 앞 16자>` | 대상이 admin 이거나 어느 스택의 승인자일 때(0-A B1) |
| 남의 OTP 끄기 | `account_reset` | `clear_otp:<이름>` | 같은 조건 |
| 이미 허용된 키의 토큰 다시 받기 | `token_renew` | 그 키의 지문 | **그 키로** 서명(`only_key`). 이름도 그 키가 허용된 이름이어야 한다. 공개 키만 아는 사람이 토큰을 받던 길을 막는다 |

서버 명령(`signet add-account` 등)은 그대로 서명 없이 된다. root 로 돌면 `enroll` 과 같은 잠금(`c.Lock("enroll")`) 안에서 계정·키·토큰 파일을 고친다(`admin.LOCKED`).

### 그 밖에 고친 것

| 무엇이었나 | 어떻게 고쳤나 |
|---|---|
| 아무 기기의 `sgt_` 토큰으로 로그인 실패 잠금을 건너뛰었다 | 그 토큰의 계정이 로그인하려는 계정일 때만 면제(`serve.login`, `token_account`) |
| `/events?wait=` 가 새 사건이 오면 `TypeError`(0.12 부터, 클로저 변수 `seen` 겹침) | 변수 이름을 `stamp` 로. 회귀 시험 `test_events_long_wait_returns_new_event` |
| 웹 세션 상한이 계정을 가리지 않았다 | 계정마다 `max(2, web_sessions // 4)`, 같은 계정의 오래된 것부터 |
| `/signers/check`·`recheck` 의 틀린 비밀번호가 알림으로 안 갔다 | `count_fail` 로 로그인 실패와 같이 세고 `auth_report` |
| 창구가 연결 수 상한 없이 스레드를 만들었다 | `serve.Bounded`(동시 64, 넘으면 바로 닫음) |
| 거부 사건이 쏟아지면 기록·알림이 밀렸다 | `enroll.noisy`: 10분에 30건까지 사건으로, 넘으면 그 창에 `requests_flood`(critical, admin) 한 번. 상태 파일 `state/.enroll-noise.json`(600) |
| 기록을 자를 때 긴급 사건도 같이 사라졌다 | `common.emit` 이 잘리는 부분의 critical 을 200개까지 남긴다. `notify` 는 커서 뒤 번호가 비면 `events_lost` 를 먼저 보낸다 |
| 사람이 읽는 알림에 요청 주소·키 지문이 나갔다 | `notify.build` 가 discord·slack·ntfy 에서 뺀다(json 은 그대로). Slack 은 `&<>` 이스케이프 |
| `collect` 가 `notify/health.json` 값을 그대로 사건·상태에 실었다 | 출력 가능한 글자 160자, 시각은 `TS_RE` 만 |
| `signet doctor` 가 대기 키 수를 늘 0 으로 셌다 | `pending_signers.json` 의 `{"pending": [...]}` 를 읽는다 |
| compose 설정을 두 번 읽었다(검사한 것과 남기는 것이 다를 수 있었다) | `--no-env-resolution` 한 번. 그 출력이 검사 대상이자 `deploy-home/<스택>.compose.json`. 옛 compose 는 풀린 결과 + `ENV_FILE_UNSEEN` |
| compose `name` 으로 다른 스택·signet 밖의 프로젝트를 덮을 수 있었다 | `deploy.project_conflict`: 다른 스택의 검사 파일 이름, `docker ps -a` 의 같은 프로젝트 라벨(내 검사 파일이나 배포 폴더에서 올린 것만 통과). docker ps 가 실패하면 거부 |
| 포트 `::0`, `0:0:0:0:0:0:0:0`, `::ffff:0.0.0.0`, 공인 주소가 "주소를 정한 것"으로 통과 | `policy._private_ip`: 루프백·사설 주소만 허락 없이 |
| 정책이 보지 않던 것 | `oom_score_adj` 음수·`oom_kill_disable` → `allow.privileged`, `scale`·`deploy.replicas` 20 초과는 거부, 로그 드라이버(json-file·local·journald·none 밖)나 주소 옵션 → `allow.host`, 바깥(external) 네트워크 → `allow.networks` |
| 쓰기로 물린 배포 폴더 아래 경로를 다른 서비스·빌드가 다시 읽었다(심볼릭 링크 바꿔치기) | `policy.violations` 끝에서 거부(같은 경로 자체는 괜찮다: 마운트 지점은 컨테이너가 못 바꾼다) |
| 배포 기록 크기 상한이 없었다 | `deploy.Log.LIMIT` 16 MiB |
| watch 가 저장소의 모든 브랜치를 받았다 | 그 저장소를 쓰는 스택들의 브랜치만 |
| collect·deploy 유닛이 덜 좁혀져 있었다 | collect: `PrivateDevices`, `ProtectHome=read-only`, `ProtectKernel*`, `ProtectControlGroups`, `RestrictNamespaces`, `LockPersonality`, `RestrictAddressFamilies`, `CapabilityBoundingSet`(설치본을 같은 설정의 `systemd-run` 으로 돌려 상태가 같게 나옴을 확인). deploy: `NoNewPrivileges`, `LockPersonality` 만(서버 스크립트가 있어서 더 줄이지 않았다) |
| `install.sh` 가 root 로 남의 저장소에서 git 을 돌렸고, 서버 키가 없으면 저장소에 든 키로 자기 서명을 확인했다 | `.git` 주인이 root 가 아니면 중단. git 은 시스템·전역 설정 없이, `core.fsmonitor`·`core.hooksPath`·`gpg.ssh.program` 을 고정해 돌린다. `--require-signed` 인데 `/etc/signet/allowed_signers` 가 없으면 중단 |

### 관리 계정 OTP 강제 (같은 날, 사용자 요청)

`accounts.ADMIN_OTP`(기본 `True`)와 `accounts.otp_due(role, site_required)`. 창구는 `serve.otp_due(role)` 로 `require_otp()` 를 쓰던 자리(세션, `/manage/*`, `/stacks`, `/signers`, 웹)를 바꿨고, root 는 `enroll.authorize` 에서 admin 요청에 `otp` 표시가 없으면 거부한다. `/manage/me`·`/web/me` 의 `otp_required` 는 계정별, `/manage/settings` 의 `require_otp` 는 서버 설정 그대로. `signet doctor` 는 OTP 가 꺼진 admin 을 문제로 센다. 시험 픽스처는 `ADMIN_OTP = False` 로 두고 규칙은 `test_admin_needs_otp` 가 본다.

### 남은 위험(고치지 않은 것)

- 창구(`signet-ops`)가 뚫리면 서명 없이 되는 관리 요청은 여전히 된다: admin·승인자가 아닌 계정의 비밀번호 재설정, deployer 이하 역할 바꾸기, 스택 재배포 요청 등. 서명 승인을 모든 관리 동작으로 넓힐지는 앱의 사용감과 같이 정한다.
- `require_otp` 를 켜는 것은 서명 없이 된다(조이는 쪽이라 두었다).

### 앱이 맞춰야 할 것

[../signet-client/HANDOVER.md](../signet-client/HANDOVER.md) 0-D 절. 요약: 계정 만들기·admin 올리기·재설정에 서명과 scrypt 기록, 토큰 다시 받기에 `token_renew`, 새 키는 늘 대기로 보여 주기, 설정 화면의 "키 등록 승인" 스위치 빼기.

### 이 서버에 올릴 때

- 리버스 프록시와 같이 쓰는 바깥 네트워크를 붙인 스택이 여럿 있다. 올리기 전에 그 스택마다 `allow.networks = ["<그 네트워크>"]` 를 적어야 배포가 멈추지 않는다(새 정책으로 미리 대 봤다: 그 밖에 새로 걸리는 것은 없다). `sudo signet check` 가 스택마다 적을 줄을 알려 준다.
- `projects.toml` 의 `web_requests = true` 줄은 지워도 되고 두어도 읽지 않는다. `/var/lib/signet/accounts` 를 물고 있는 바깥 화면 컨테이너는 마운트를 빼고, 그 폴더를 지운다.

## 1. 지금 코드에서 확인한 한계

| 한계 | 확인한 곳 |
|---|---|
| 계정에 역할이 없다. 로그인한 세션이면 누구나 스택을 추가·제외·재배포한다 | `accounts.py`의 기록 형식, `serve.py` `do_POST`의 `/stacks` 분기 |
| 지운 계정의 세션이 만료(10분)까지 통한다. 세션을 쓸 때 계정이 아직 있는지 다시 보지 않는다 | `serve.py` `session()` |
| 서명 키가 서버 전체에 통한다. 스택별로 서명자를 좁힐 수 없다 | `verify.py` `check_signature`, `deploy.py` `tick` |
| 배포 전에 사람이 승인하는 단계가 없다. 서명, 이력, CI, 실행이 전부다 | `deploy.py` `tick` |
| 스택 추가·제외·재배포 사건에 계정 이름이 없다. 요청에는 `account`가 있는데 사건에는 IP만 남긴다 | `stacks.py` `add`, `remove`, `redeploy` |
| 대기 중인 서명 키의 승인은 서버 명령으로만 된다 | `enroll.py` `approve` |
| 알림 통로가 Windows 앱 하나다. PC가 꺼져 있으면 긴급 사건을 받지 못한다 | 명세 8절 "미정" |
| 웹 화면이 없다. Windows가 아닌 기기에서는 상태를 `curl`로만 본다 | README "signet에는 웹 화면이 없습니다" |
| 앱에서 배포를 멈추거나 되돌릴 수 없다. 서버에서 되돌려도 `enforce` 스택은 다음 주기에 끝 커밋을 다시 올린다 | README "되돌리기" |
| 원격 스택은 토큰 주인 개인 계정의 저장소만 받는다 | `stacks.py` `add`, `repos.py` `fetch` |
| 한도가 코드에 박혀 있다. 서명 키 8, 대기 키 8, 계정 16, 원격 스택 16, 세션 8 | `enroll.py`, `accounts.py`, `stacks.py`, `serve.py`의 상수 |
| 스택을 차례로 하나씩 배포한다. 한 스택이 길어지면(한도 40분) 나머지가 기다린다 → `[deploy] parallel` 로 고를 수 있다(3절 "평가 뒤에 더한 것") | `deploy.py` `main`, `dispatch` |
| 이 저장소에 CI가 없다 | `.github` 없음 |

문서가 코드와 어긋난 곳도 있다. 단계 0에서 같이 고친다.

- `signet/admin.py` 맨 위 설명의 "스택 관리는 OTP 를 켠 계정만 할 수 있다"는 v0.7에서 바뀐 내용이다.
- 명세 1절은 서버가 관찰 모드라고 적혀 있고, 7절은 "서버에 명령하는 기능은 만들지 않는다. 예외는 자기 공개 키 등록 하나다"라고 적혀 있다. 스택 관리가 이미 들어가 있다.
- 명세 5절의 "OTP 등록·비밀번호 변경은 브라우저에서: `https://example.com/account`"와 `../signet-client/HANDOVER.md` 9.7절의 `[expose]`·`[edge]`·`dns_missing`은 없어진 기능이다.

## 2. 지킬 것

새 기능이 아래 가운데 하나라도 깨면 그 기능을 고친다.

1. **믿는 것은 서명 키다.** 역할과 승인은 서명 위에 더하는 조건이고 서명을 대신하지 못한다. 어떤 계정, 어떤 역할, 어떤 승인도 서명 없는 커밋을 배포시키지 못한다.
2. **창구(`serve`, `signet-ops` 계정)는 읽고, 요청 파일을 내려놓는 데까지만 한다.** 새로 생기는 쓰기는 전부 root 부품(`enroll`)이 값을 다시 검사해서 반영한다. 창구가 역할을 확인했더라도 `enroll`이 `accounts.json`을 직접 읽어 다시 확인한다.
3. **(0.12 에서 바뀜: 웹 화면은 보기만 하고 관리는 앱이 한다. 믿는 범위를 넓히는 일은 PC 의 서명 키로 서명한 승인이 있어야 한다. 아래는 0.11 까지의 결정으로 남겨 둔다.)** ~~웹 화면은 관리하는 자리다(2026-12-21 에 사용자가 고쳐 정함).~~ `admin` 계정은 웹에서 계정·역할·GitHub 토큰·스택·서명 키 제거를 한다. 예전의 "창구가 뚫려도 계정을 만들 수 없다"는 여기서 풀렸다. 대신 지키는 것: 요청은 `enroll` 이 `admin` 인지 다시 확인하고, 마지막 `admin` 은 지우거나 내릴 수 없으며, **서명 키 승인은 웹에 두되(2026-12-21 사용자 결정) OTP 를 켠 `admin` 이 OTP 로 로그인한 세션에서만 받는다. OTP 켜기도 웹에 둔다(같은 날 사용자 결정: 관리자가 OTP 를 쓰게 이끄는 것이 목적이고, 마무리 단계에서 `admin` 계정에는 OTP 를 강제할 예정이다). 그래서 OTP 가 없는 `admin` 의 비밀번호가 새면 웹에서 OTP 를 켜고 키를 승인하는 데까지 갈 수 있다. 강제가 들어가면 이 길이 닫힌다. 키 등록은 웹에 두지 않는다.** 그래야 1번이 남는다. 끄려면 `[ops] web_admin = false`. 이 설정과 `[ops] web` 은 `enroll` 도 다시 본다(창구가 뚫려도 꺼 둔 서버에서는 관리 요청이 반영되지 않는다).
4. **표준 라이브러리만 쓴다.** 웹 페이지도 빌드 도구, 외부 스크립트, 외부 글꼴 없이 정적 파일 몇 개로 만든다.
5. **서버는 밖에서 들어오는 연결을 늘리지 않는다.** 웹훅을 받지 않는다. 서버끼리 서로 알지 못한다. 서버 여러 대를 묶는 일은 앱이 한다(10절).
6. **`.env`는 서버에서 직접 쓴다.** 서버마다 다른 값과 비밀을 두는 자리다. 원격으로 `.env`나 허락 목록(`allow`)을 쓰는 길은 만들지 않는다. 한계로 보지 않고 의도한 동작으로 둔다.
7. **`--force`와 이력을 다시 잇는 일은 서버의 root만 한다.** 강제 푸시 뒤에 원격으로 다시 잇는 기능은 만들지 않는다.
8. **프록시를 다루지 않는다.** 웹 페이지가 생겨도 프록시 설정은 서버 주인이 적는다.
9. **응답 형식은 더하기만 한다.** 있던 필드의 뜻을 바꾸지 않는다. 앱은 모르는 필드를 무시하고 모르는 enum 값을 "알 수 없음"으로 읽는다.
10. **공개 저장소다.** 특정 서버의 주소, 이름, 계정을 소스·문서·시험·커밋 메시지에 적지 않는다.

문서의 말투는 지금 것을 따른다. `README.md`와 `UPGRADING.md`는 합니다체로, 읽는 사람에게 설명하듯 쓴다. 명세와 이 문서는 한다체다. 조사는 붙여 쓴다(`GitHub에`).

## 3. 정해야 할 것

사용자의 답이 필요한 것과 그때까지 쓸 기본값이다. 1~4번은 2026-12-21에 사용자가 정했다(표 아래 "정해진 것"). 5, 6번은 아직 기본값이다.

| # | 무엇 | 기본값 | 닿는 단계 |
|---|---|---|---|
| 1 | `../signet-client/HANDOVER.md` 3절 4번 "서버에 명령하는 기능은 만들지 않는다"를 더 푼다. 승인, 일시정지, 되돌리기가 여기에 걸린다 | 푼다. 스택 관리에서 이미 한 번 풀었고, 사용자가 승인 기능을 예로 들었다. 그 문서와 명세 7절의 문구를 함께 고친다 | 2, 4 |
| 2 | 기본 웹 페이지의 범위 | 조회 전부, 재배포, 일시정지. 승인은 서버가 세션 승인을 허락했을 때만. 스택 추가·제외와 계정 관리는 넣지 않는다 | 3 |
| 3 | 승인을 무엇으로 받나 | 서명이 기본이다. 세션(로그인 + OTP) 승인은 `[approval] accept`에 적은 서버만 받는다 | 2 |
| 4 | 웹 로그인에 OTP를 강제하나 | 강제하지 않는다. v0.7에서 OTP를 선택으로 되돌린 것과 맞춘다. 강제하려면 `[ops] web_require_otp = true` | 3 |
| 5 | 이 저장소에 CI(GitHub Actions)를 넣나 | 넣는다. 시험만 돌리고 비밀이 없다 | 0 |
| 6 | 원격 되돌리기를 넣나 | 넣되 기본은 꺼 둔다. 이력 확인을 건너뛰는 기능이라 따로 켜야 한다 | 4 |

### 정해진 것 (2026-12-21)

사용자의 말을 그대로 옮기고, 그 아래에 이 문서의 어디가 바뀌는지를 적는다. 바뀌는 곳의 풀이는 받는 쪽의 해석이다.

| # | 사용자가 정한 것 | 이 문서에서 바뀌는 곳 (해석) |
|---|---|---|
| 1 | "서버에 명령하는 기능을 만들 수 없다기보다는 과한 명령을 제한하는 것" | 원칙을 "명령을 받지 않는다"에서 "과한 명령을 받지 않는다"로 바꾼다. 받는 명령: 재배포, 일시정지·재개, 승인·거부, 스택 추가·제외, 자기 키 등록. 받지 않는 명령은 2절 6, 7번 그대로다(`.env`·허락 목록 쓰기, `--force`, 이력 다시 잇기, 임의 명령 실행). 명세 7절과 `../signet-client/HANDOVER.md` 3절 4번의 문구를 이 뜻으로 고친다 |
| 2 | "웹페이지는 상용 페이지만큼의 퀄리티로 모던하고 AI 느낌 없는 페이지" | 8절의 범위(조회, 재배포, 일시정지, 승인)는 그대로 두고 완성도의 기준을 올린다. 빌드 도구와 외부 자원을 쓰지 않는다는 조건(2절 4번)은 그대로다. 기본 템플릿 같은 모양(보라색 그라데이션, 이모지 아이콘, 카드만 늘어놓은 화면)을 피하고, 실제 운영 도구처럼 정보 밀도와 타이포그래피, 상태 표현, 빈 화면·오류 화면·불러오는 중 화면까지 갖춘다. 브라우저에서 직접 열어 확인한 화면을 사용자에게 보인다 |
| 3 | "승인 알림이 오고 해당 프로젝트의 관리자로 설정된 사람의 컨펌(버튼 클릭)" | 승인의 기본 길을 **세션(로그인한 계정의 단추)** 으로 바꾼다. 승인자는 스택마다 **계정 이름**으로 정한다(`approvers = ["alice"]`, 없으면 `admin` 역할 전부). 승인을 기다리게 되면 그 사람들에게 알림이 간다(앱, 웹, 9.3의 앱 밖 알림). 7.1의 `accept` 기본값은 `["session"]`이 되고, 서명 승인은 더 조이고 싶은 서버가 `accept = ["signature"]`로 고르는 선택이 된다. 앱의 단추는 세션으로 보낸다 |
| 4 | "OTP 강제는 취소" | 웹 로그인에 OTP를 강제하지 않는다(기본값과 같다). 3번과 맞춰 **승인 요청마다 OTP를 다시 묻는 것도 하지 않는다**(7.3 "세션"의 OTP 조건, 6.7과 9.2의 요청별 OTP). OTP를 켠 계정은 로그인 때 확인한 것으로 충분하다. 조이고 싶은 서버를 위해 `[approval] require_otp = true`를 선택으로 둔다 |

3번과 4번으로 생기는 차이를 README에 숨기지 않고 적는다. 세션 승인은 창구가 뚫리면 꾸밀 수 있다. 다만 승인만으로는 배포되지 않고, 그 커밋은 이미 서명과 이력을 통과한 것이어야 한다(2절 1번). 꾸며서 얻는 것은 "관리자의 확인을 건너뛴다"까지다.

### 평가 뒤에 더한 것 (2026-12-21, 0.13.0)

사용자가 프로젝트 평가를 받고 "제안한 것 가운데 가상화 켜기만 빼고 전부" 하라고 했다. 아래는 그때 더한 것이다.
**이 PC(Windows)는 서버 시험을 돌릴 수 없다**(WSL 이 가상화가 꺼져 있어 뜨지 않는다). Windows 에서 돌아가는 시험만 돌려 예전에 통과하던 것이 그대로 통과하는 것을 봤고,
새 시험(`test_deploy.py` 의 함께 배포하기, `test_accounts.py` 의 웹 세션, `test_setup.py` 의 `host`)은 fork·flock·root 가 필요해 돌리지 못했다.
그 뒤 PR #10 의 CI 에서 새 시험까지 모두 통과했다(Linux, root, Python 3.11·3.13). 이것을 0.13.0 으로 냈다(`VERSION`, `UPGRADING.md`, 명세 v0.13). 실제 서버에서는 아직 돌려 보지 않았다.

#### 함께 배포하기 (`[deploy] parallel`)

- 기본은 1(전과 같이 하나씩)이다. 함께 빌드하면 메모리를 더 쓰므로 고른 서버만 켠다. 2~8 밖의 값은 1로 읽는다.
- 잠금은 둘이다. 전체 잠금 `deploy` 는 주기를 나누는 프로세스(`main`)만 쥐고, 스택마다 `deploy-<이름>` 잠금을 따로 잡는다. 손으로 돌리는 배포(`manual`)는 parallel 이 1이면 전처럼 전체 잠금도 잡고, 아니면 그 스택의 잠금만 잡는다.
- parallel 이 2 이상이면 `dispatch` 가 스택마다 일꾼을 fork 한다. 일꾼은 그 스택의 잠금을 기다리지 않고 잡아 보고, 남이 쥐고 있으면 지나간다(`run_stack`). 배포가 도는 동안에는 `ROUND_SEC`(30초)마다 설정을 다시 읽고 돌고 있지 않은 스택을 다시 살핀다. `SPAWN_WINDOW`(1시간)이 지나면 새 일을 시작하지 않는다. 그래서 유닛의 `TimeoutStartSec` 을 3000 에서 7200 으로 늘렸다.
- 공유하는 것: 사건 기록(`events` 잠금), 배포 기록(`deploys` 잠금), 저장소 보관소(읽기만, `git archive`), 풀어 둘 폴더(`stage/<스택>`, 스택마다 따로). 이미지 정리: `templates/compose.sh` 는 끝날 때 `docker image prune -f` 를 도는데, 함께 배포할 때 다른 스택이 빌드하는 도중의 이름 없는 이미지를 지울 수 있다(옛 빌더). 그래서 parallel 이 2 이상이면 절차에 `SIGNET_PRUNE_LATER` 를 주어 정리를 건너뛰게 하고 표시(`stage/.prune-images`)만 남긴다. `dispatch` 가 일꾼이 모두 끝난 뒤 모든 스택의 잠금을 기다리지 않고 잡아 보고, 다 잡히면 한 번 정리한다(`prune_images`). 손으로 돌리는 배포가 잠금을 쥐고 있으면 다음 주기로 미룬다.
- 시험: `test_parallel_option`, `test_default_is_one_at_a_time`, `test_parallel_stacks_run_together`, `test_parallel_failure_is_reported`, `test_long_deploy_does_not_hold_other_stacks`, `test_busy_stack_is_left_alone`, `test_lock_without_waiting`, `test_prune_images_waits_for_deploys`, `test_parallel_cycle_prunes_once_at_the_end`, `test_template_leaves_pruning_for_later`.

#### 웹 로그인 이어 주기 (`[ops] web_keep_sessions`)

- 창구를 다시 시작해도 웹 로그인이 이어진다. 세션 표를 `$RUNTIME_DIRECTORY/web-sessions.json`(`/run/signet-ops`, 0700, 파일 0600)에 적는다. 세션 값이 아니라 그 sha256 과 `[만료, 계정, OTP 여부]` 만 적는다.
- 유닛에 `RuntimeDirectory=signet-ops`, `RuntimeDirectoryPreserve=restart` 를 더했다. `restart` 로는 남고, `stop` 뒤 `start` 나 재부팅이면 지워진다. 끄려면 `web_keep_sessions = false`.
- 읽을 때 믿지 않는다: 64자리 16진수 키, 만료가 지금 뒤이면서 `web_session_minutes` 안, 계정 이름 형식, OTP 가 참·거짓인 것만 받고, 한도(`web_sessions`)를 넘으면 늦게 끝나는 것만 남긴다. 계정이 지워졌거나 역할이 바뀐 것은 쓸 때마다 다시 보므로(`web_session`) 되살린 세션에도 반영된다.
- 앱의 관리 세션(`sgs_`)은 전처럼 메모리에만 둔다.
- 시험: `test_web_sessions_survive_restart`, `test_web_session_store_is_not_trusted`.

#### GitHub 밖의 저장소 (스택의 `host`)

- 평가 때 "GitHub 에 묶인 코드를 한곳으로 모은다"고 제안했으나, 읽어 보니 묶인 곳이 두 갈래였다. (1) 저장소를 읽는 주소가 `git@github.com:` 으로 박혀 있었다(`watch.py`, `setup.py` `_reach`). (2) CI 기다리기, 저장소 목록, 토큰 점검은 GitHub API 다. (1)만 풀었다: 스택에 `host = "git.example.com"`(포트가 다르면 `:2222`)을 적으면 그 호스트에서 SSH 로 읽는다(`common.git_url`). 서명 확인과 배포는 git 만 쓰므로 그대로 된다. (2)는 다른 서비스로 만들어도 시험할 곳이 없어 손대지 않았다. `host` 를 적은 스택에는 `ci_workflow` 를 적을 수 없다(설정 오류).
- `host` 는 주소에 그대로 들어가므로 호스트 이름(소문자)과 포트만 받는다(`HOST_RE`). 앱의 요청으로 만든 스택은 `host` 를 정하지 못한다. 같은 `소유자/저장소` 를 두 호스트에서 읽으면 보관소·배포 키 이름이 겹치므로 설정 오류로 막는다.
- 그 호스트의 SSH 호스트 키는 관리자가 확인해서 `/etc/signet/watch/known_hosts` 에 더한다(`add-stack --host` 가 명령을 보여 준다). 감시는 계속 `StrictHostKeyChecking=yes` 다.
- `/status` 의 `stacks[].host` 를 더했다(명세 3.1). 앱, 웹 화면, 명령줄 도구는 저장소 이름 앞에 호스트를 붙여 보이고(`git.example.com/me/wiki`), 앱은 그런 스택에 "GitHub" 문구와 배포 키 등록 단추를 쓰지 않는다.
- 시험: `test_stack_host`, `test_add_stack_on_other_host`.

#### 명령줄 도구 (`../signet-cli`)

Windows 앱을 옮기는 대신 Python 파일 하나(`signetctl.py`, 표준 라이브러리만)로 키 등록, 조회, 일시정지·재개·재배포·승인·거부를 한다. 명세의 요청만 쓰므로 서버는 바뀌지 않았다. 시험은 명세대로 답하는 가짜 창구에 붙여 돌린다(이 PC 에서 13개 통과, CI 의 `cli` 작업). 진짜 서버에는 붙여 보지 않았다.

#### CI

`.github/workflows/ci.yml` 에 `cli`(Ubuntu, Python 3.9·3.13)와 `client`(Windows, `cargo test`, `cargo clippy -D warnings`) 작업을 더했고, 남의 액션은 커밋 해시로 고정했다. PR #10 에서 다섯 작업이 모두 통과했다. `ubuntu-latest` 에는 Python 3.9 가 없어 `cli` 작업은 `ubuntu-24.04` 에서 돈다.

### 0.12.0: 웹은 보기만, 관리는 앱 (2026-12-21, 사용자 결정)

사이트가 열리면서 생긴 걱정에서 나왔다. 창구가 뚫리면 root 부품이 믿는 요청 파일을 꾸며낼 수 있고, 그러면 관리자 계정과 같은 일을 할 수 있었다(공격자의 키 승인 → 공격자 저장소 추가 → 서버에서 코드 실행). 사용자가 정한 방향은 둘이다. **웹에서는 명령을 전부 없앤다. 믿는 범위를 넓히는 일은 서명 키의 서명을 요구한다.**

- 웹 화면은 로그인·로그아웃과 조회만 한다. `/web/*` 의 쓰기 경로와 웹 세션으로 받던 스택 요청을 없앴다. `web/app.js` 에서 단추, 설정 탭, 계정 화면의 입력을 지웠다.
- 관리는 `/manage/*` 로 옮겼다. 앱의 관리 세션으로만 받는다(`serve.manage`, root 쪽은 `enroll.manage`, 요청 파일의 `action` 은 `manage`).
- 서명 키 승인, 소유자 추가, 설정 끄기는 `enroll.check_approval` 이 서명을 확인한다. 허용 목록의 키를 `namespaces="signet-approve"` 로 임시 파일에 옮겨 `ssh-keygen -Y find-principals`·`verify` 를 돌린다. 쓴 `nonce` 는 `state/.approvals.json`(root 600)에 기한까지 둔다. **이 검사를 창구 쪽으로 옮기거나 느슨하게 하지 않는다.** 창구가 만들 수 없다는 것이 전부다.
- 첫 키: 허용된 키도 대기 중인 키도 없고 요청한 계정이 확인된 admin 이면 승인 없이 넣는다(`enroll.apply` 의 `first`). 키를 전부 지운 서버에서도 같은 조건이 되므로, 그때 admin 계정이 털려 있으면 첫 키를 넣을 수 있다. 사용자가 고른 편의다. 막으려면 `signet add-signer` 만 남기면 된다.
- `signet add-signer <이름> <공개 키|파일>`, `signet init` 의 관리자 계정 입력(`--admin`).
- 웹 로그인의 "이 브라우저에서 OTP 요구 안 함"(`serve.device_mac`). 쿠키 `__Secure-signet_dev` 는 `이름.기한.HMAC` 이고, 열쇠는 그 계정의 OTP 비밀 값과 비밀번호 해시에서 만든다. 서버에 따로 저장하는 것이 없고, 둘 중 하나가 바뀌면 못 쓴다. 웹은 보기만 하므로 이 쿠키가 새도 할 수 있는 일은 조회다(비밀번호도 있어야 한다).
- 설정 이름 `web_admin` → `remote_admin`. 예전 이름도 읽는다.

남은 일:

1. **앱이 따라와야 한다.** 그 전에는 재배포·일시정지·승인과 관리 전부를 서버 명령으로만 할 수 있다. 할 일은 `signet-client/HANDOVER.md` 0-0 절.
2. ~~OTP 필수인 서버에서 OTP 가 없는 계정은 `/session` 이 거절돼 앱에서 OTP 를 켤 수 없다.~~ → 했다(2026-12-21): `/session` 이 OTP 를 켜는 세션을 내주고 `"otp_setup_required": true` 를 붙인다. 그 세션으로 되는 일은 예전처럼 `/manage/otp`·`/manage/password`·`GET /manage/me` 뿐이다. 사용자가 말한 "관리자 계정이면 OTP 강제"는 아직이다.
3. 승인에 서명할 수 있는 키를 "admin 계정이 등록한 키"로 좁히지 않았다. 지금은 허용된 키면 된다(요청한 계정이 admin 인지는 따로 본다). `ops-tokens` 의 셋째 칸으로 좁힐 수 있지만 예전 줄에는 계정이 없다.
4. 창구가 계정 파일(비밀번호 해시, OTP 비밀 값)을 읽는 것은 그대로다. 로그인 확인을 별도 프로세스로 떼는 일은 하지 않았다.
5. `docs/images/web-overview.png` 는 단추가 있던 때의 사진이다.
6. 아래 8절(웹 화면 설계)과 "0.11.0 에서 더한 것"에는 웹에서 관리하던 때의 설명이 남아 있다. 이 절이 먼저다.

### 역할별 알림 (2026-12-21, 사용자 요청)

`accounts.EVENT_ROLE` 이 알림 종류마다 받을 가장 낮은 역할을 적은 표다. 창구가 `/events` 를 내보낼 때 거른다(`serve.events` 의 `mine`). 표에 없는 종류는 admin 에게만 간다. 새 알림을 넣으면 `tests/test_accounts.py` 의 `test_every_event_kind_is_placed` 가 표에 넣든 admin 전용 목록에 넣든 고르라고 실패한다. 자기 계정의 일(`EVENT_SELF`)은 본인에게 간다. 계정마다 알림 묶음을 끄는 기능은 넣지 않았다(기본값을 먼저 써 보기로 했다).

### 0.11.0 에서 더한 것 (2026-12-21, 사용자 요청)

- 웹 화면의 서명 키 승인·거부(OTP 를 켠 `admin` 만 승인). 화면 표기는 `Signet`.
- 웹에서 자기 OTP 켜기(`POST /web/otp`). **남은 일: `admin` 계정에만 OTP 강제.** 지금은 "OTP 필수"가 서버 전체(모든 계정)에 걸린다. 같은 잠금 방식(`SETUP_*`)을 `admin` 역할에만 거는 선택지를 더하면 된다.
- 같은 이름의 새 키: 요청·승인 사건, `approve-signer` 출력, `POST /signers` 응답(`replaces`)으로 기존 기기의 조회가 끊긴다고 알린다. 앱은 `replaces` 를 등록 화면에 보여야 한다(아직 안 됨).
- 계정별 저장소 범위(`accounts.json` 의 `repos`, `signet set-repos`, 웹 설정 탭). 지금은 "보인다/안 보인다"뿐이다. 저장소마다 다른 권한을 주려면 `repos` 를 `{"소유자/저장소": 권한}` 꼴로 넓히고 `accounts.scope_of`·`sees` 와 `enroll.in_scope` 를 고친다. 스택별 `approvers` 와 겹치는 부분을 그때 정리한다.
- 알림: 서버 명령과 주소를 문구에 적지 않는다. 관리 알림은 `admin` 에게만 나간다(그때는 `serve.ADMIN_EVENTS`, 지금은 `accounts.EVENT_ROLE` 표). 문구 규칙(같은 날 사용자가 다시 고쳐 줌): 제목은 짧게, 설명은 조각을 점으로 잇지 않고 사람이 쓰는 문장으로 적는다(`common.actor` 가 주어를 만든다). 거부 사건에 실리는 오류 문구도 같다.
- 새 서명 키는 첫 키 말고 전부 승인(0.13 부터 끌 수 없다, 0-B 절). 웹 설정 탭의 보안 항목(`/etc/signet/settings.json`, `accounts.site_settings`)이 `projects.toml` 보다 먼저다. OTP 필수는 로그인을 막지 않고 계정 화면만 열어 둔다(`serve.SETUP_GET`·`SETUP_POST`). 화면은 계정 화면(이름을 누르면)과 설정 탭(사이트 설정, admin 만)으로 나눴다.
- `POST /signers/check`(등록 전에 기기 이름이 쓰이는지), OTP 설정 화면의 QR 코드(`signet/qr.py`, 표준 라이브러리만).

### 이어받는 사람이 할 일 (0.11.0 뒤, 2026-12-21)

확인하지 못한 것부터 적는다. 이 서버 코드는 시험(103개)과 가짜 자료로 찍은 화면까지만 확인했다.

**확인할 것**

1. **OTP QR 코드가 실제로 읽히는가.** `signet/qr.py` 는 리드 솔로몬·형식 정보·버전 정보를 알려진 값과 맞춰 봤지만, 판독기로 읽어 보지는 못했다(시험 환경에 판독기가 없었다). 휴대폰 인증 앱으로 한 번 찍어 본다. 안 읽히면 자료 배치(`make` 의 지그재그)와 마스크부터 본다. 키를 직접 넣는 길은 QR 과 무관하게 된다.
2. **웹 화면의 단추를 실제로 눌러 보기.** 로그인, 계정 화면의 비밀번호·OTP 설정, 서명 키 승인·거부, 설정 탭의 보안 항목·계정별 저장소·GitHub·스택. 창구와 root 부품의 동작은 시험이 보지만 화면의 클릭은 사람이 본 적이 없다.
3. **OTP 필수를 켠 서버에서 OTP 없는 계정의 흐름.** 로그인 → 계정 화면만 열림 → OTP 설정 → 다시 로그인.

**앱(Windows PC)에서 할 일** — 자세한 것은 `signet-client/HANDOVER.md` 3절 앞머리

1~4는 앱에 반영했다(2026-12-21): 등록 전 `POST /signers/check`, `replaces` 표시와 "다른 이름으로 다시 등록", "관리자 승인 대기" 문구, `signer_declined`, `otp_setup_required` 안내, "OTP 를 넣으면 바로 등록" 문구 삭제.

- **앱이 부탁한 것을 넣었다(2026-12-21):** 대기 중이거나 거부된 요청의 조회 토큰에는 `401` 의 `error` 로 `signer_pending`·`signer_declined` 를 준다(`serve.token_wait`, 해시는 `state/.signer-tokens.json` 에 두고 내보내지 않는다. 거부 기록은 30일·64건). 앱은 대기 중의 조회에서 이 값을 읽으면 된다(`signet-client/HANDOVER.md`).
- 서버 여러 대와 묶음(10절)은 그대로 남아 있다.

**서버에서 남은 일**

1. **`admin` 계정에만 OTP 강제.** 사용자가 마무리 단계에서 넣겠다고 한 것이다. 지금의 "OTP 필수"는 모든 계정에 걸린다. `serve.require_otp()` 가 계정의 역할을 받아 `admin` 일 때만 참이 되는 선택지(`settings.json` 의 값을 `true|false|"admin"` 으로)를 더하면 `SETUP_*` 잠금을 그대로 쓸 수 있다. 역할을 `admin` 으로 올릴 때 그 계정에 OTP 가 없으면 다음 로그인부터 계정 화면만 열린다.
2. **저장소별 세부 권한.** 지금은 계정마다 "보이는 저장소"만 있다. 사용자는 저장소마다 권한을 나누는 것을 준비해 두라고 했다. `accounts.json` 의 `repos` 를 `{"소유자/저장소": "viewer"|"deployer"}` 꼴로 넓히고, `accounts.scope_of`·`sees`, `enroll.in_scope`, 창구의 범위 확인(`serve.do_POST` 의 `sc`)이 역할까지 보게 한다. 스택별 `approvers` 와 겹치는 부분을 그때 정한다.
3. **예전에 등록한 기기의 조회 토큰에는 계정이 적혀 있지 않다.** 그런 기기는 저장소 범위와 관리 알림 가리기가 걸리지 않고 전부 받는다. 걸려면 그 기기에서 다시 등록한다. 강제로 맞추려면 `ops-tokens` 의 셋째 칸이 없는 줄을 `list-signers` 가 표시하게 하고, 정해 둔 날 뒤로는 받지 않게 한다.
4. **이미 쌓인 사건은 옛 문구 그대로다.** `events.jsonl` 은 감사 기록이라 고치지 않는다. 옛 사건에는 서버 명령과 주소가 설명에 남아 있다. 가리려면 기록을 고치지 말고 창구가 내보낼 때 가린다.
5. **기본값이 바뀐 것을 올리는 사람이 알아야 한다.** 새 서명 키는 전부 승인이 기본이고(`UPGRADING.md` 0.11.0), `web_require_otp` 의 뜻이 "로그인 거절"에서 "OTP 를 켜기 전에는 계정 화면만"으로 바뀌었다.
6. 프록시에서 경로를 골라 넘기는 서버는 `POST /ops/v1/signers/check` 를 열어야 한다. `signet init` 의 프록시 안내(`setup.proxy_help`)에 이 경로가 들어 있는지 확인하고 없으면 더한다.

7. **GitHub 토큰 권한 점검(`common.gh_audit`)은 알리기만 한다.** 과한 토큰도 계속 쓴다. 막으려면(예: 과한 토큰이면 저장소 목록과 원격 스택 추가를 받지 않기) 사용자와 정한 뒤에 한다. CI 를 기다리는 스택이 멈추지 않게 CI 조회는 남겨야 한다. 판별은 빈 쓰기 요청의 응답 코드(403 이면 권한 없음)에 기대고 있으니, GitHub 가 검사 순서를 바꾸면 `GH_WRITE_PROBES` 를 다시 맞춘다.

**하지 않기로 한 것(바뀌지 않았다)**: 웹에서 새 서명 키를 등록하는 길, 서명으로 하는 승인, 원격으로 `.env`·허락 목록 쓰기.

### 진행 상황 (2026-12-21)

아래 표의 단계를 버전 하나씩으로 나누지 않고 0.10.0 하나로 냈다.

| 항목 | 상태 |
|---|---|
| 6.1 사건에 계정 이름, 6.2 역할 | 됨 |
| 6.3 스택별 서명자, 6.4 한도, 6.5 조직 저장소, 6.6 서버 이름·묶음(`server_id` 포함) | 됨 |
| 8절 기본 웹 페이지 | 됨. 조회, 재배포, 일시정지·재개, 승인·거부, 되돌리기 |
| 5절 CI | 됨(`.github/workflows/ci.yml`). 처음에는 서버 시험만이었고, 앱(Windows)과 명령줄 도구 작업은 뒤에 더했다(3절 "평가 뒤에 더한 것") |
| 7절 관리자 승인 | 됨. 세션(단추)과 서버 명령으로만. 서명으로 하는 승인(7.3의 둘째 길)은 만들지 않았다 |
| 9.2 되돌리기 | 됨. 서버 명령 `rollback-stack`, 원격은 `[ops] remote_rollback` |
| 9.1 일시정지·재개, 9.3 앱 밖 알림 | 됨 |
| 5절의 어긋난 문서 정리 | 됨(명세 1·5·7절, client HANDOVER 3절 4·5번과 9.7절) |
| 6.7 원격 키 승인 | 하지 않음(사용자가 뺌) |
| 10절 앱 쪽 | 일부 됨(2026-12-21, Windows PC). 일시정지·재개, 승인·거부, 되돌리기 단추와 창, 역할 확인(로그인 뒤 `can`·`role`·`approvers` 를 보고 보내지 않는다), `forbidden` 문구, `signature.note`·`signers`·`group` 표시, 새 상태 둘. 서버 여러 대와 묶음은 아직 하지 않았다 |

사용자가 더 정한 것 (2026-12-21)

- 7절의 승인은 보안 장치가 아니라 **책임을 남기는 장치**로 본다. 기본은 꺼 두고, 나중에 스택별 선택 항목("관리자의 승인을 받도록 함")으로 더한다. 켠 스택만 승인을 기다리고, 누가 승인했는지를 기록에 남기는 것이 목적이다.
- 경고문과 화면에 나오는 글은 짧은 제품 문구로 쓴다. 풀어 설명하는 문장, "~해 주세요", 까닭을 덧붙이는 말을 넣지 않는다(예: `권한이 없습니다.`, `shop 재배포 요청됨`, `알림 없음`).

문서와 다르게 정한 것

- 웹 로그인에 OTP 를 강제하지 않는다. 기본은 계정 설정대로이고, 서버가 원하면 `[ops] web_require_otp = true` 로 켠다.
- (0.12 에서 바뀜: 웹은 보기 전용, 관리는 앱. 0.12.0 절 참고) ~~웹 화면은 관리 화면이다.~~ 사용자의 말: "웹페이지를 추가한 이유는 관리의 편함을 위해서임. 기본 관리자 계정을 만들고 그 계정으로 들어가서 계정을 만들고 권한설정, 관리, github계정 추가, 서버관리 등을 하기 위해서임." 그래서 `signet init` 이 `admin` 계정을 만들고, 설정 탭에서 계정·GitHub(토큰, 저장소 소유자)·스택을 관리한다. 창구는 `web_admin` 요청을 내려놓고 `enroll.web_admin` 이 반영한다. 비밀번호는 창구가 scrypt 로 계산한 값만 넘긴다.
- 승인은 7절과 다르게 만들었다. 승인자는 서명 키의 이름이 아니라 **계정**이고(`approvers`), 단추 하나로 승인한다. OTP 를 다시 묻지 않고 `self_approve` 도 없다(서명한 사람이 승인해도 된다). 목적이 "두 번째 사람의 확인"이 아니라 "누가 올리기로 했는지 남기기"이기 때문이다. `[approval]` 에는 `timeout_hours` 만 있다.
- 되돌리기의 권한도 같은 까닭으로 `admin` 세션만 본다(OTP·서명 없음). 대신 조건(켜 둔 서버, 성공한 적 있는 최근 배포본, 지금도 유효한 서명)은 배포 부품이 실행 직전에 다시 본다.
- 화면이 처음 열릴 때 최근 알림을 보이도록 `/events` 에 `tail=1` 을 더했다.
- 앱 밖 알림은 사건 기록을 쓸 권한이 없는 별도 계정(`signet-notify`)이 보낸다. 실패·복구 사건은 `collect` 가 그 부품이 남긴 상태 파일을 보고 대신 낸다.

## 4. 단계

단계마다 버전 하나로 내고, 그대로 설치해 쓸 수 있는 상태로 끝낸다. 뒤 단계는 앞 단계 위에 선다.

| 단계 | 버전 | 내용 | 앱이 고칠 것 |
|---|---|---|---|
| 0 | 0.9.1 | CI, 어긋난 문서 정리 | 없음 |
| 1 | 0.10.0 | 사건에 계정 이름, 역할, 스택별 서명자, 한도 설정, 조직 저장소, 서버 이름과 묶음 표시 | 없어도 된다 |
| 2 | 0.11.0 | 관리자 승인 뒤 배포 | 승인 화면 |
| 3 | 0.12.0 | 기본 웹 페이지 | 없음 |
| 4 | 0.13.0 | 일시정지, 원격 되돌리기, 앱 밖 알림 (실제로는 0.10~0.12 에 들어갔다. 0.13.0 은 3절 "평가 뒤에 더한 것"으로 냈다) | 단추 몇 개 |

단계마다 함께 고칠 것은 같다.

- `VERSION`, `UPGRADING.md`(그 버전에서 손볼 것. 없으면 "손볼 필요 없음"으로), `README.md`, `etc/projects.example.toml`
- 명세의 버전과 9절 "달라진 점", 새 응답은 `docs/examples/`에 새 파일로
- `signet check`와 `signet doctor`가 새 설정을 보고 틀린 곳을 알려 주게
- 시험. 지금 방식(임시 폴더에 `c.STATE`·`c.ETC`를 돌려 놓고 `unittest`)을 그대로 쓴다

`docs/examples/`의 기존 파일은 앱의 단위 시험이 읽는다. 필드를 더하는 것은 괜찮고, 있던 값을 바꾸거나 지우면 이 PC의 `cargo test`가 깨진다.

## 5. 단계 0: 바탕 (0.9.1)

**CI.** `.github/workflows/test.yml` 하나를 둔다.

- `ubuntu-latest`에서 `cd signet-server && python3 -I -m unittest discover -s tests`. 시험이 `git`, `ssh-keygen`, `rsync`, `bash`를 실제로 부르므로 러너에 있는지 먼저 확인한다. docker는 시험이 가짜로 바꿔 부르는 것으로 읽었는데, 러너에서 실제로 그런지도 본다.
- `windows-latest`에서 `cd signet-client && cargo test --locked`. `.signet.env`가 없으면 빈 값으로 빌드된다.
- `permissions: contents: read`만 준다. 비밀을 쓰지 않는다. 가져다 쓰는 액션은 커밋 해시로 고정한다.
- 이 CI는 시험만 한다. 배포와는 아무 관계가 없다는 것을 최상위 README의 "저장소 구성"에 한 줄 적는다.

**문서 정리.** 1절 끝에 적은 어긋난 곳을 지금 코드에 맞춘다. 3절 1번의 답을 받기 전이므로 "서버에 명령하는 기능" 문구는 지금 있는 기능(키 등록, 스택 추가·제외·재배포)까지만 맞춰 적는다.

끝났다는 기준: 두 작업이 모두 통과한다. 서버 코드는 `admin.py`의 설명 말고는 바뀌지 않는다.

## 6. 단계 1: 권한 바탕 (0.10.0)

서버만 바뀐다. 0.9 앱이 그대로 동작해야 한다.

### 6.1 사건에 계정 이름

`stacks.add`·`remove`·`redeploy`와 `enroll.apply`가 요청의 `account`를 사건에 싣는다. 값은 `accounts.NAME_RE`로 다시 검사한 것만 쓴다.

- 사건에 `account` 필드를 더한다: `stack_added`, `stack_removed`, `deploy_retry`, `signer_added`, `signer_pending`, `signer_token_renewed`.
- `detail` 끝에도 `· 계정 alice`를 붙인다. 앱은 `detail`을 그대로 보여 주므로 앱을 고치지 않아도 보인다.
- 서버에서 명령으로 한 일은 `account`가 없다. 지금처럼 `ip`가 `"local"`이다.

이 `account`는 창구가 적어 넘긴 값이다. 창구가 뚫리면 꾸밀 수 있다는 점을 README의 계정 절에 적는다.

### 6.2 계정 역할

`accounts.json`의 계정 기록에 `role`을 더한다.

| 역할 | 조회·웹 로그인 | 자기 서명 키 등록 | 재배포·일시정지 | 스택 추가·제외 | 승인·되돌리기·키 승인 |
|---|---|---|---|---|---|
| `viewer` | ○ | × | × | × | × |
| `deployer` | ○ | ○ | ○ | × | × |
| `admin` | ○ | ○ | ○ | ○ | ○ |

- `role`이 없는 기록은 `admin`으로 읽는다. 지금 있는 계정이 그대로 전부 할 수 있어야 하기 때문이다. 모르는 값은 `viewer`로 읽는다.
- 명령: `signet set-role <이름> <역할>`, `signet add-account <이름> --role <역할>`. `admin.main`이 지금은 인자를 정확히 둘만 받으므로 손봐야 한다. `list-accounts`와 `accounts/list.json`에 역할을 보인다. 바꾸면 `account_changed`(warning)를 낸다.
- 새 계정의 기본 역할은 `[accounts] default_role`로 정한다. 적지 않으면 `admin`이다.
- 직접 만든 관리 화면의 요청(`account_add`)은 `role`을 실어 보낼 수 있다. 다만 그 화면이 만든 계정이 `admin`이 되는 것은 서버가 `[accounts] web_roles = true`를 적었을 때만이다. 적지 않으면 요청의 `role`을 무시하고 `default_role`을 쓴다. 새 동작 `account_set_role`도 같은 조건으로 받는다.
- 마지막 `admin` 계정의 역할을 내리거나 지우려 하면 명령이 경고를 보여 주고 한 번 더 묻는다. 막지는 않는다. 서버 명령으로 언제든 되돌릴 수 있다.

확인은 두 곳에서 한다.

- 창구: 세션을 쓸 때마다 `accounts.load()`로 그 계정이 아직 있는지와 지금 역할을 본다. 세션에 역할을 넣어 두지 않는다. 그래야 역할을 내리거나 계정을 지우면 바로 반영된다. 모자라면 `403 {"error": "forbidden"}`으로 답한다. `POST /signers`는 `viewer`면 `forbidden`이다.
- root 부품: `enroll`이 요청의 `account`로 `accounts.json`을 다시 읽어 같은 표로 판단한다. 계정이 없거나 역할이 모자라면 거부하고 `stack_rejected`나 `signer_rejected`를 낸다.

`viewer`는 앱에서 쓸 수 없다. 앱이 조회 토큰을 받는 길이 키 등록뿐이기 때문이다. `viewer`는 웹 페이지(단계 3)로 본다. README에 그렇게 적는다.

### 6.3 스택별 서명자

스택에 `signers`를 적으면 그 이름의 키로 서명한 커밋만 그 스택에 배포된다.

```toml
[stacks.shop]
signers = ["alice", "build-pc"]     # allowed_signers 의 이름. 적지 않으면 허용된 키 전부
```

- 판정 함수를 `verify.py`에 하나 둔다(`check_signature`를 감싸는 것). 서명이 `valid`인데 서명자가 그 스택의 `signers`에 없으면 `status`를 `untrusted`로 내리고 `note`에 `이 스택에 허락되지 않은 서명자`를 넣는다. `principal`과 `fingerprint`는 그대로 채운다. enum 값을 늘리지 않으려는 것이다.
- `verify.process`와 `deploy.tick`이 같은 함수를 쓴다. `tick`의 거부 사유는 `note`가 있으면 그것을 쓴다. `require_signed = "all"`의 커밋마다 하는 확인에도 같은 함수를 쓴다.
- `load_config`에서 형식을 본다. 문자열 목록이고 이름은 `enroll.NAME_RE`와 같은 규칙이다. 틀리면 설정 오류다.
- 원격으로 추가한 스택은 요청으로 `signers`를 정할 수 없다. `load_config`가 `.json` 스택에서 지우는 목록(`allow`, `trust_deploy_owner` …)에 이 단계부터 새로 생기는 스택 항목을 전부 더한다: `signers`, `approval`, `approvers`, `group`. 원격 스택의 기본값은 `[remote_stacks] signers = [...]`로 준다(`deploy_user`와 같은 방식).
- `signet check <스택>`은 `signers`에 적은 이름이 `allowed_signers`에 없으면 알려 준다.
- `/status`의 `stacks[].signers`에 목록을 싣는다. 적지 않은 스택은 `null`이다.

### 6.4 한도 설정

```toml
[limits]
signers = 8            # 허용 키
pending_signers = 8
accounts = 16
remote_stacks = 16
sessions = 8
```

범위는 1에서 256까지다. 적지 않으면 지금 값이다. 범위를 벗어나면 기본값을 쓰고 `signet doctor`가 알려 준다. `accounts.settings()`처럼 `projects.toml`을 읽는 함수 하나에 모으고, 각 모듈의 상수는 그 함수의 기본값으로 옮긴다. 창구는 요청 때마다 설정 파일을 다시 읽지 않아도 된다(`sessions`는 창구를 다시 시작해야 반영된다고 README에 적는다).

### 6.5 조직 저장소

```toml
[remote_stacks]
deploy_root = "/srv"
owners = ["my-org"]     # 토큰 주인 말고 더 허락할 소유자
```

- `stacks.add`의 소유자 확인을 "토큰 주인이거나 `owners`에 있다"로 바꾼다. 비교는 지금처럼 대소문자를 가리지 않고, 저장하는 이름은 설정에 적힌 표기를 쓴다.
- `repos.fetch`는 `owners`가 있으면 `affiliation=owner,organization_member`로 받아 허락된 소유자의 것만 남긴다.
- fine-grained 토큰은 소유자(Resource owner) 하나의 저장소만 읽는 것으로 알고 있다. 그렇다면 조직 저장소를 쓰는 서버는 토큰을 그 조직 것으로 만들어야 하고, 이때 `gh-owner`(토큰을 만든 사람)와 저장소의 소유자가 달라진다. `owners`가 필요한 경우가 바로 이것이다. 실제 토큰으로 `user/repos`가 무엇을 돌려주는지 확인한 뒤 README의 "GitHub 토큰"에 맞게 적는다.
- `/status`의 `remote_stacks.owner`는 그대로 두고 `remote_stacks.owners`(토큰 주인 포함 전체 목록)를 더한다.

### 6.6 서버 이름과 묶음 표시

앱이 서버 여러 대를 묶어 보여 줄 때 쓰는 표시다. 서버는 값을 내보내기만 한다.

- `install.sh`가 `/etc/signet/server-id`를 없을 때만 만든다(무작위 16바이트를 16진으로, root 644). `/status`의 `server_id`로 나간다. 단계 2의 승인 서명에도 들어간다.
- `[host] name = "home"`을 적으면 `/status`의 `server_name`으로 나간다. 적지 않으면 `null`이다. 글자는 `NAME_RE`와 같다.
- 스택에 `group = "prod"`를 적으면 `stacks[].group`으로 나간다. 표시용이다.

### 6.7 (선택) 대기 중인 서명 키를 원격으로 승인

`[accounts] remote_signer_approval = true`를 적은 서버만 받는다. 기본은 받지 않는다.

- `POST /signers/approve` `{"fingerprint": "SHA256:…", "otp": "123456"}`. `admin` 세션이어야 하고, 그 계정에 OTP가 켜져 있어야 하며, **이 요청에 실은 코드**를 창구가 확인한다. 로그인 때 확인한 것으로 갈음하지 않는다.
- `[accounts] signer_requires = "approve"`인 서버에서는 켜 두어도 받지 않는다. 그 서버는 모든 키를 서버에서 승인하겠다고 적은 것이다.
- `enroll`은 역할을 다시 확인하고 지금의 `approve()`를 부른다. 사건 `signer_added`의 `detail`은 `서버에서 승인` 대신 `계정 alice 가 승인`이다.

### 6.8 끝났다는 기준

- 기존 시험이 고치지 않고 통과한다.
- 새 시험: 역할별로 되는 것과 안 되는 것(창구의 `403`, `enroll`의 거부 둘 다), `role` 없는 기록은 `admin`, 지운 계정의 세션은 바로 거부, `signers`에 없는 서명자의 커밋은 `rejected`·`서명`, `require_signed = "all"`과 함께일 때, 한도를 바꿨을 때, `owners`의 저장소 추가.
- 명세 v0.10. `forbidden`(403), 사건의 `account`, `/status`의 `server_id`·`server_name`·`stacks[].group`·`stacks[].signers`·`remote_stacks.owners`, `signature.note`, `POST /signers/approve`.

## 7. 단계 2: 관리자 승인 뒤 배포 (0.11.0)

### 7.1 설정

```toml
[approval]
approvers = ["alice", "bob"]   # 승인에 쓸 수 있는 서명 키의 이름 (allowed_signers 의 이름)
accept = ["signature"]         # 받는 방법. "signature", "session". 기본은 서명만
self_approve = false           # 커밋에 서명한 사람이 스스로 승인할 수 있는가
timeout_hours = 72             # 이만큼 기다리다 건너뛴다 (1~720)

[stacks.shop]
approval = "required"          # 이 스택은 승인을 받아야 배포한다. 적지 않으면 승인 없이 배포한다
approvers = ["alice"]          # 이 스택만 다르게 할 때
```

- `approval = "required"`인 스택이 하나도 없으면 이 단계의 코드는 아무 일도 하지 않는다.
- 혼자 쓰는 서버에서 "운영 스택은 한 번 더 확인하고 올린다"로 쓰려면 `self_approve = true`를 적는다.
- `approvers`가 비어 있고 `accept`에 `session`도 없는데 `approval = "required"`인 스택이 있으면 서버 명령으로만 승인된다. `signet check`가 이 상태를 알려 준다.

### 7.2 판정 순서에 끼는 자리

`deploy.tick`에서 서명, 이력, `require_signed`, CI를 지난 다음에 본다. 순서를 지킨다. 승인은 서명과 이력을 통과한 커밋에만 의미가 있다.

1. 스택이 승인을 요구하지 않으면 지나간다.
2. `state/deploy/<스택>.approval.json`의 `commit`이 지금의 끝 커밋과 정확히 같고 `decision`이 `approve`면 지나간다. 배포 기록에 `approved_by`와 `approved_via`를 싣는다.
3. `decision`이 `reject`면 `finish(… "skipped", "승인", "승인 거부: <누가>")`로 끝낸다.
4. 아직 없으면 기다린다. `d["waiting"]`에 `{"commit", "since", "approval": "pending"}`을 적고, 그 커밋에 대해 한 번만 `deploy_approval_pending`을 낸다.
5. `timeout_hours`가 지나면 `skipped`·`승인`·`승인 대기 시간 초과`로 끝낸다.

- 승인은 커밋 하나에 대한 것이다. 기다리는 동안 새 커밋이 올라오면 그 커밋은 새로 승인받아야 한다.
- `skipped`로 끝난 커밋은 지금의 재배포 요청(`.retry`)으로 다시 열 수 있다. 다시 열면 `approval.json`도 지우고 승인을 새로 기다린다. `tick`에서 `.retry`를 처리하는 자리에 이 일을 더한다.
- CI가 도는 동안 미리 온 승인도 받는다. `deploy_approval_pending`은 CI를 지난 뒤에 낸다. CI에서 떨어질 커밋으로 승인자를 부르지 않으려는 것이다.
- 승인을 기다리는 동안 `tick`은 30초마다 다시 돈다. `ci_gate`가 그때마다 GitHub에 묻지 않게, CI가 통과한 커밋은 `d["waiting"]`에 적어 두고 다시 묻지 않는다. 승인은 사흘까지 기다릴 수 있다.
- `--force`로 하는 손 배포는 지금처럼 승인을 보지 않는다.
- `collect.stacks`의 `state`에 `waiting_approval`을 더하고, `stacks[].approval`에 `{"required": true, "state": "pending" | "approved" | null, "commit", "since", "by"}`를 싣는다. 승인을 요구하지 않는 스택은 `null`이다.

### 7.3 승인을 받는 세 가지 길

**서버 명령.** 늘 된다.

```sh
sudo signet list-approvals
sudo signet approve-deploy <스택> [커밋]     # 커밋을 적지 않으면 지금 기다리는 것
sudo signet reject-deploy <스택>
```

**서명.** 앱이 아래 글을 `ssh-keygen -Y sign -n signet-approve`로 서명해 보낸다. 줄 끝은 `\n` 하나, 마지막 줄에도 붙는다. 앱과 서버가 글자 하나까지 같아야 하므로 명세에 이 형식을 그대로 적는다.

```
signet-approve-v1
server=<server_id>
stack=<스택 이름>
commit=<40자>
action=approve
```

`action`은 `approve`, `reject`, `rollback`(단계 4)이다.

```
POST /deploys/approve      Authorization: Bearer sgt_…   (조회 토큰)
{"stack": "shop", "commit": "…40자", "action": "approve",
 "principal": "alice", "signature": "-----BEGIN SSH SIGNATURE-----\n…"}
```

- 창구는 조회 토큰과 형식만 본다(이름, 40자 16진, `signature`는 2KB 이하). 조회 토큰은 승인 권한이 아니다. 아무나 요청 파일을 쌓지 못하게 하려는 문턱이다. 창구는 서명을 확인하지 않는다.
- 이 경로는 계정이 하나도 없는 서버에서도 받는다. 지금 `do_POST`는 계정이 없으면 모든 POST에 404로 답하므로, 그 조건을 "계정이 없고 승인을 요구하는 스택도 없으면"으로 고친다.
- `enroll`(root)이 확인한다. 순서대로다.
  1. `principal`이 그 스택의 `approvers`에 있다.
  2. `allowed_signers`에서 그 이름의 키를 꺼내 임시 파일에 `<이름> namespaces="signet-approve" <종류> <키>`로 적는다. 지금 `allowed_signers`의 줄은 `namespaces="git"`이라 그대로는 검증되지 않는다.
  3. 위 글을 자기가 가진 값(`server-id`, 요청의 스택·커밋·`action`)으로 다시 만들어 `ssh-keygen -Y verify -f <임시 파일> -I <이름> -n signet-approve -s <서명 파일> -r <revoked_signers>`에 표준 입력으로 준다. 폐기한 키는 승인도 못 한다. `-r`은 `check_signature`처럼 폐기 목록이 비어 있지 않을 때만 붙인다.
  4. `commit`이 그 스택이 지금 본 끝 커밋(`state/stacks/<스택>.json`의 `tip`)과 같다. 지난 커밋에 대한 승인은 받지 않는다.
  5. `self_approve = false`면 승인한 키의 지문이 그 커밋에 서명한 키의 지문과 달라야 한다. 이름이 아니라 지문으로 비교한다. 같은 키를 다른 이름으로 두 번 등록해 둘 수 있기 때문이다.
- 통과하면 `approval.json`을 쓰고 `deploy_approved`(info)나 `deploy_approval_declined`(warning)를 낸다. 서명이 틀리면 `approval_rejected`를 `critical`로 낸다. 누군가 승인을 꾸며 보낸 것일 수 있다. 그 밖의 거부(지난 커밋, 승인자가 아님)는 `warning`이다.
- 같은 서명을 다시 보내도 같은 커밋을 다시 승인할 뿐이다. `server=`가 들어 있어서 같은 저장소를 올리는 다른 서버로 옮겨 쓸 수 없다.

**세션.** `accept`에 `session`을 적은 서버만 받는다. 웹 페이지에서 승인하려면 이것이 필요하다. 브라우저에는 서명 키가 없다.

```
POST /deploys/approve      Authorization: Bearer sgs_…  (또는 웹 세션)
{"stack": "shop", "commit": "…", "action": "approve", "otp": "123456"}
```

- `admin` 역할이어야 하고, 그 계정에 OTP가 켜져 있어야 하며, 이 요청에 실은 코드를 창구가 확인한다. OTP가 없는 계정은 세션으로 승인하지 못한다(`403 forbidden`).
- `enroll`은 역할과 끝 커밋을 다시 확인한다. OTP는 창구만 확인할 수 있다.
- `self_approve = false`를 지키려면 그 커밋에 서명한 키를 어느 계정이 등록했는지 알아야 한다. 키를 등록할 때 `/etc/signet/signer_meta.json`(root 600)에 `{<지문>: {"account", "added_at"}}`를 남긴다(`enroll._allow`를 부르는 두 곳). 승인하는 계정이 그 계정과 같으면 거부한다. 손으로 넣은 키처럼 등록한 계정을 모르는 키로 서명한 커밋은 세션으로 승인하지 못하고 서명 승인만 받는다.
- `GET /signers`의 항목에 `account`(없으면 `null`)를 더한다.

서명 승인과 세션 승인의 차이를 README에 적는다. 창구가 뚫리면 세션 승인은 꾸밀 수 있고 서명 승인은 꾸밀 수 없다. 어느 쪽이든 승인만으로는 배포되지 않는다. 그 커밋은 이미 서명과 이력을 통과한 것이어야 한다. 그래서 세션 승인을 꾸며서 얻는 것은 "두 번째 사람의 확인을 건너뛴다"까지다.

### 7.4 끝났다는 기준

- 승인을 요구하는 스택이 없으면 기존 시험이 그대로 통과한다.
- 새 시험: 승인 전에는 배포하지 않고 `waiting_approval`, 승인 뒤 배포와 기록의 `approved_by`, 거부, 시간 초과, 새 커밋이 오면 승인이 넘어가지 않음, 재배포 요청으로 다시 열기, 서명 검증(맞는 서명, 다른 스택·다른 커밋·다른 `server_id`로 만든 서명, 승인자가 아닌 키, 폐기한 키, 스스로 승인), 세션 승인(역할, OTP 없음, 등록 계정을 모르는 키).
- 서명 시험은 `test_signature.py`처럼 임시 키를 만들어 실제 `ssh-keygen`으로 한다.
- 명세 v0.11. 위 서명 글의 형식, `POST /deploys/approve`, `stacks[].approval`, `state`의 `waiting_approval`, 배포 기록의 `approved_by`·`approved_via`, 사건 넷, `/status`의 `approval`(`{"accept": […], "self_approve": bool}`. 앱이 어떤 단추를 보일지 정하는 데 쓴다).

## 8. 단계 3: 기본 웹 페이지 (0.12.0)

signet이 직접 내놓는 화면이다. Windows 앱이 없는 기기(전화기, 다른 OS)에서 상태를 보고, 급한 일 몇 가지를 할 수 있게 한다. 지금 README의 "계정 관리를 자기 웹 화면에 맡기기"와는 다른 것이다. 그쪽은 계정을 만드는 화면을 서버 주인이 따로 만들어 붙이는 길이고, 그대로 둔다.

### 8.1 켜기

```toml
[ops]
web = true                   # 기본은 꺼져 있다. 꺼져 있으면 아래 경로가 전부 404
web_session_minutes = 60     # 5~720
web_require_otp = false      # true 면 OTP 를 켠 계정만 웹에 로그인한다
```

- 계정이 하나도 없으면 켜 두어도 로그인할 수 없다.
- 화면은 `/ops/ui/`에서 나온다. 지금 프록시가 `/ops/*`를 창구로 넘기고 있으면 프록시를 고치지 않아도 된다. POST 경로만 골라 넘기도록 조여 둔 서버는 `/ops/ui/*`와 새 경로를 더해야 한다. `signet init`의 안내(`setup.proxy_help`)에 이 내용을 더한다.
- `[ops] web`을 바꾸면 `signet-ops`를 다시 시작한다(`listen`과 같다).

### 8.2 파일

`signet-server/web/`에 `index.html`, `app.js`, `app.css` 셋을 두고 `install.sh`가 `/usr/local/lib/signet/web/`으로 복사한다(root 644).

- 빌드 단계가 없다. 틀(프레임워크), 외부 스크립트, 외부 글꼴, 외부 그림을 쓰지 않는다. 받은 그대로 읽고 검토할 수 있는 크기로 둔다.
- 창구는 이 세 파일만 내준다. 요청 주소에서 파일 경로를 만들지 않고, 주소 세 개를 파일 세 개에 고정해 둔다.
- 이 파일들은 로그인 전에 받는 것이다. 서버 이름, 버전, 스택 이름 같은 것을 넣지 않는다.
- 전화기 화면에서 쓸 수 있어야 한다. 밝은 테마와 어두운 테마는 `prefers-color-scheme`을 따른다. 문구는 한국어 합니다체다.

### 8.3 로그인과 세션

| 경로 | 하는 일 |
|---|---|
| `POST /ops/v1/web/login` | 아이디·비밀번호·(OTP). 지금 `login()`을 그대로 쓴다. 시도 제한과 `otp_required`·`otp_locked`도 같다 |
| `POST /ops/v1/web/logout` | 세션을 지운다 |
| `GET /ops/v1/web/me` | `{"account", "role", "otp", "expires_at", "can": {…}}`. 화면이 어떤 단추를 보일지 정한다 |

- 로그인하면 `Set-Cookie: __Secure-signet_web=sgw_…; HttpOnly; Secure; SameSite=Strict; Path=/ops; Max-Age=<초>`를 준다. 스크립트가 세션 값을 읽지 못하게 하려는 것이다. 응답 본문에는 세션 값을 싣지 않는다.
- 웹 세션은 앱의 관리 세션(`sgs_`)과 다른 표에 둔다. 메모리에만 있고, 창구를 다시 시작하면 전부 로그아웃된다. 개수는 `[limits] web_sessions`(기본 16)다.
- 웹 세션이 있으면 조회(`/status`, `/deploys`, `/deploys/{id}`, `/events`, `/signers`)를 조회 토큰 없이 받는다. `do_GET`의 `authed()` 자리에 "조회 토큰이거나 웹 세션"을 둔다. `/repos`는 주지 않는다(스택 추가를 웹에 넣지 않는다).
- 세션을 쓸 때마다 계정이 아직 있는지와 역할을 다시 본다(6.2와 같다).
- 쿠키로 인증하는 POST는 아래를 전부 만족해야 받는다. 하나라도 어긋나면 `403 forbidden`이다.
  - `X-Signet-Web: 1` 헤더가 있다. 다른 사이트의 폼이나 단순 요청은 이 헤더를 붙이지 못한다.
  - `Origin`이 있으면 `https://<Host 헤더>`와 같다.
  - `Content-Type`이 `application/json`이다.
- 창구는 CORS 헤더를 내지 않는다.

### 8.4 응답 헤더와 화면에 그리는 방식

`/ops/ui/`의 응답에 붙인다.

```
Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'
X-Content-Type-Options: nosniff
Referrer-Policy: no-referrer
Cache-Control: no-store
```

- `index.html`에 인라인 스크립트와 인라인 스타일을 두지 않는다. 위 정책이 막는다.
- **서버가 준 글자는 전부 `textContent`로만 넣는다.** 커밋 제목, 사건의 `title`·`detail`, 배포 로그, 스택 이름은 저장소에 push할 수 있는 사람이 정하는 값이다. `innerHTML`, `insertAdjacentHTML`, 문자열로 만든 마크업을 쓰지 않는다. 시험에서 `app.js`에 이 이름들이 없는지 확인한다.
- `stacks[].url`은 `https://`로 시작하고 `collect.URL_RE`에 맞는 것만 링크로 만든다. `rel="noopener noreferrer"`를 붙인다.

### 8.5 화면

한 페이지에 탭 넷이다.

| 탭 | 보여 주는 것 |
|---|---|
| 개요 | 스택마다 상태, 끝 커밋과 서명, CI, 배포본, 마지막 배포. 서버의 디스크·컨테이너·UPS·백업·인증서·버전. `generated_at`이 3분 넘게 지났으면 정보가 오래됐다고 알린다 |
| 배포 | 최근 기록. 누르면 단계별 시간과 로그 |
| 알림 | 사건 목록. `/events?wait=25`를 탭 하나에 연결 하나로 받는다. 바로 빈 응답이 오면 1초 쉰다(명세 4절의 규칙) |
| 서명 키 | 허용된 키와 승인을 기다리는 키 |

할 수 있는 일은 역할이 허락하는 단추만 보인다. 판단은 늘 서버가 한다. 화면에서 단추를 숨기는 것은 편의다.

| 일 | 조건 |
|---|---|
| 재배포 | `deployer` 이상. 지금 `/stacks/redeploy`를 웹 세션으로도 받는다 |
| 승인·거부 | `admin`이고 서버의 `accept`에 `session`이 있을 때. 누를 때마다 OTP를 묻는다(7.3) |
| 일시정지·재개 | 단계 4에서 더한다 |
| 대기 중인 서명 키 승인 | 6.7을 켠 서버만 |

넣지 않는 것은 이렇다.

- 계정 만들기, 비밀번호 바꾸기, OTP 설정. 2절 3번 때문이다.
- 서명 키 등록. 브라우저에는 키가 없다.
- 스택 추가·제외. 배포 키를 GitHub에 등록하는 일이 따라오는 흐름이라 "기본" 화면의 범위를 넘는다고 보았다. 3절 2번에서 사용자가 달리 정하면 더한다.

### 8.6 README에 적을 것

- 웹을 켜면 인터넷 쪽에 로그인 화면이 하나 생긴다. 그래서 기본이 꺼져 있다. 켤 때는 OTP를 켠 계정을 쓰기를 권한다.
- 조회만 할 사람에게는 `viewer` 역할의 계정을 준다.
- 화면은 세션이 끝나면 다시 로그인을 묻는다. 창구를 다시 시작해도 그렇다.

### 8.7 끝났다는 기준

- `[ops] web`을 적지 않으면 `/ops/ui/`와 `/web/*`가 404다.
- 새 시험(`test_accounts.py`의 창구 시험과 같은 방식): 로그인과 쿠키 속성, 웹 세션으로 조회, `X-Signet-Web` 없는 POST 거부, 다른 `Origin` 거부, 역할별 단추에 해당하는 요청의 허용과 거부, 세션 만료, 계정을 지우면 세션이 바로 끊김, 정적 파일 셋 말고는 404(`/ops/ui/../…` 포함), 응답 헤더.
- 브라우저에서 직접 열어 본다. 전화기 폭에서도 본다. 쿠키에 `Secure`가 붙어 있어서 `https`나 `localhost`로 열어야 로그인이 유지된다. 커밋 제목에 `<img src=x onerror=…>` 같은 글자를 넣은 기록이 글자 그대로 보이는지 확인한다.
- 명세 v0.12에 `/web/*`와 웹 세션으로 받는 경로를 적는다.

## 9. 단계 4: 운영 (0.13.0)

### 9.1 일시정지와 재개

- 표시 파일 `state/deploy/<스택>.paused`(`{"by", "at", "reason"}`). `.removed`, `.retry`와 같은 방식이다.
- `deploy.tick`은 중단된 배포를 정리한 다음(`interrupted`) 이 파일이 있으면 돌아간다. 감시와 검증은 계속 돈다. 서명 판정과 사건은 그대로 나온다.
- `POST /stacks/pause` `{"name", "reason"}`과 `POST /stacks/resume` `{"name"}`. `deployer` 이상의 세션(앱이나 웹)으로 받는다. `reason`은 200자까지고 제어 문자를 뺀다.
- 서버 명령 `signet pause-stack <이름> [사유]`, `signet resume-stack <이름>`.
- 사건 `stack_paused`, `stack_resumed`(warning). `/status`의 `stacks[].paused`(객체나 `null`), `state`에 `paused`.
- 재개하면 그때의 끝 커밋을 평소 순서대로 판정한다.

### 9.2 원격 되돌리기

`[ops] remote_rollback = true`를 적은 서버만 받는다. 기본은 받지 않는다. 이력 확인("배포본의 후속 커밋인가")을 건너뛰는 유일한 원격 기능이기 때문이다. 그 확인은 옛 버전으로 되돌려 놓는 공격을 막는 것이므로 조건을 좁게 둔다.

- 되돌릴 수 있는 커밋은 그 스택에서 `succeeded`로 끝난 적이 있는 것 가운데 최근 `[ops] rollback_depth`개(기본 5)다. `deploys.jsonl`에서 찾는다.
- 그 커밋의 서명을 **지금** 다시 확인한다(6.3의 스택별 서명자 포함). 그 뒤에 키를 폐기했으면 되돌리지 못한다.
- 권한은 승인과 같은 방법으로 받는다(7.3). 서명이면 `action=rollback`과 되돌릴 커밋을 넣은 글에 서명하고, 세션이면 `admin`과 요청에 실은 OTP다. `self_approve`는 보지 않는다.
- 경로는 `POST /stacks/rollback` `{"name", "commit", …7.3과 같은 필드}`다. 7.3의 네 번째 확인(끝 커밋과 같은가)은 "되돌릴 수 있는 커밋인가"로 바뀐다.
- `enroll`은 검사한 뒤 `state/deploy/<스택>.rollback`에 커밋을 적어 둘 뿐이다. 실행은 `deploy` 부품이 한다(`enroll` 유닛에는 네트워크도 docker도 없다). 배포 기록에는 `manual: false`, `rollback: true`로 남는다.
- **되돌린 스택은 같이 일시정지한다.** 그러지 않으면 다음 주기에 끝 커밋이 다시 올라간다. 재개하면 끝 커밋으로 돌아간다.
- 사건 `deploy_rollback`(critical).

서버 명령으로 하는 되돌리기(`run.py deploy --force --commit`)에도 `--pause`를 더해 같은 일을 하게 한다.

### 9.3 앱 밖 알림

PC가 꺼져 있을 때도 긴급 사건을 받게 한다. 서버에서 **밖으로 나가는** 요청이다. 들어오는 길은 늘지 않는다.

```toml
[notify]
format = "discord"            # "discord", "slack", "ntfy", "json"
min_severity = "critical"     # 기본. "warning", "info"
```

- 보낼 주소는 `projects.toml`에 적지 않는다(그 파일은 644다). `/etc/signet/notify-url`(root 소유, 알림 부품만 읽게 640)에 한 줄로 둔다. `https://`만 받는다.
- 새 부품 `signet-notify`를 둔다. 전용 계정으로 돌고 `events.jsonl`을 읽기만 한다. 타이머(1분)나 경로 유닛으로 깨운다. 유닛은 다른 부품처럼 조인다(`ProtectSystem=strict`, `NoNewPrivileges`, 쓸 수 있는 곳은 자기 커서 파일을 두는 폴더 하나).
- 어디까지 보냈는지를 `/var/lib/signet/notify/cursor`에 적는다. 실패하면 다음 주기에 다시 보내되 한 번에 20건까지만 보내고, 하루가 지난 사건은 버린다. 알림이 막혀도 다른 부품은 영향받지 않는다.
- 보내는 것은 `severity`, `title`, `detail`, `at`, 서버 이름(`[host] name`)이다. 사건의 내용이 그 서비스로 나간다는 것을 README에 적는다. `ip`와 `fingerprint`는 `json` 형식에만 싣는다.
- 실패가 이어지면 `notify_failed`(warning)를 상태가 바뀔 때 한 번 낸다. `gh_note`와 같은 방식이다. 이 사건 자체는 밖으로 보내지 않는다.
- `signet doctor`가 설정과 마지막으로 보낸 시각을 보여 준다. `signet notify-test`가 시험 사건을 하나 보낸다.

명세 8절의 "PC가 꺼져 있을 때의 보조 알림 채널"을 이 내용으로 바꾼다.

### 9.4 끝났다는 기준

- 새 시험: 일시정지한 스택은 판정만 하고 배포하지 않음, 재개 뒤 배포, 되돌리기의 조건(목록 밖 커밋, 폐기한 키, 꺼진 서버), 되돌린 뒤 일시정지, 알림의 형식별 본문과 커서, 실패했을 때 다시 보내기.
- 알림 시험은 PC 안의 가짜 수신 서버(`127.0.0.1`)로 한다. 시험에서만 `http://127.0.0.1`을 받는 길이 필요하면 환경 변수로 열고 README에 적지 않는다.

## 10. 앱 쪽에서 할 일 (이 PC에서)

서버가 맞춰 줘야 하는 것을 알 수 있게 적는다. 앱은 서버 단계가 끝난 뒤에 따라간다. 옛 앱이 새 서버와 그대로 동작해야 한다.

| 서버 단계 | 앱이 하는 일 | 서버에서 쓰는 것 |
|---|---|---|
| 1 | 로그인한 계정의 역할에 따라 단추를 숨긴다. `forbidden`을 사람이 읽을 말로 보여 준다. 스택 상세에 허락된 서명자를 보인다 | `403 forbidden`, `stacks[].signers`, `signature.note` |
| 2 | 승인을 기다리는 배포를 알림과 스택 상세에 보이고, 승인·거부 단추를 둔다. 지금 서명하는 길(`ssh-keygen`, 암호 창)을 `-n signet-approve`로 한 번 더 쓴다. 승인 서명도 서명 기록에 남긴다 | `stacks[].approval`, `/status`의 `approval`·`server_id`, `POST /deploys/approve`, 사건 넷 |
| 4 | 일시정지·재개 단추, 되돌리기(지난 성공 배포 목록에서 고른다) | `stacks[].paused`, `/stacks/pause`·`resume`·`rollback` |
| 따로 | **서버 여러 대와 묶음.** 설정에 서버 목록을 두고(이름, 주소, 묶음), 서버마다 조회 스레드와 커서를 따로 둔다. 조회 토큰은 이미 주소별로 저장한다. 왼쪽 메뉴에서 서버와 묶음을 고르고, 알림은 모아서 서버 이름을 붙여 보인다 | `server_id`, `server_name`, `stacks[].group` |

앱은 세션을 창마다 새로 받기 때문에 로그인하기 전에는 역할을 모른다. 그래서 단추를 미리 숨기지 않고, 로그인한 뒤 그 계정으로 할 수 없는 일이면 보내지 않고 알린다(표의 "단추를 숨긴다"와 다르게 정한 것).

서버 묶음에서 서버가 할 일은 6.6이 전부다. 앱에 이 기능이 들어가면 최상위 README의 "서버 여러 대를 한곳에서 묶어 관리하는 기능은 없습니다"를 그때 고친다. 서버끼리 서로를 알게 하는 것, 한 서버가 다른 서버에 배포를 시키는 것은 만들지 않는다(2절 5번).

## 11. 하지 않는 것과 나중으로 미룬 것

| 무엇 | 까닭 |
|---|---|
| 원격으로 `.env`나 허락 목록 쓰기 | 2절 6번. 의도한 동작이다 |
| 강제 푸시 뒤 원격으로 다시 잇기 | 2절 7번 |
| 웹 페이지의 계정 관리 | 2절 3번 |
| 서버끼리 잇는 단계적 배포(한 서버에서 성공하면 다음 서버) | 서버가 서로를 믿어야 한다. 필요해지면 앱이 순서를 잡는 방식으로 따로 설계한다 |
| GitHub 말고 다른 저장소 서비스의 API(CI 기다리기, 저장소 목록), Windows 말고 다른 OS의 창 있는 앱 | 범위 밖. 저장소를 읽는 것은 스택의 `host` 로, 다른 OS 는 명령줄 도구로 일부 풀었다(3절 "평가 뒤에 더한 것") |
| 조회 토큰의 범위 나누기(스택별로 보이는 것 제한) | `viewer` 역할과 웹 페이지로 먼저 풀고, 필요해지면 본다 |

## 12. 받는 쪽이 돌려줄 것

단계 하나를 끝낼 때마다 아래를 사용자에게 알린다. 이 PC의 앱 작업이 그것을 보고 이어진다.

- 돌린 시험과 결과. 돌리지 못한 것이 있으면 그것도.
- 명세에서 이 문서와 다르게 정한 것과 그 까닭.
- 새로 넣거나 바꾼 `docs/examples/`의 파일.
- 3절의 항목 가운데 사용자가 정한 것.
