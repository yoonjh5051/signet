# 버전을 올릴 때

버전마다 기존 서버에서 손봐야 하는 것을 적습니다. 올린 뒤에는 `sudo signet doctor`로 확인하세요.

```bash
cd /opt/signet && sudo git pull
cd signet-server && sudo ./install.sh --require-signed
sudo signet doctor
```

## 0.15.1

손볼 필요 없습니다. **정책 검사를 우회할 수 있던 문제를 고쳤으니 되도록 바로 올리세요.**

| 무엇 | 달라진 점 |
|---|---|
| compose 정책 검사 | 이름에 `$`가 든 경로를 docker가 실제로 여는 경로로 검사합니다. 전에는 `$`가 든 이름의 심볼릭 링크로 허락하지 않은 호스트 경로를 물릴 수 있었습니다(허용된 키로 서명한 커밋이어야 했습니다). 허락 목록에 `$$`로 적어 둔 경로가 있으면 `$`로 고치세요 |
| 알림 유실 | 사건이 쏟아져 기록에서 밀려났을 때 "알림 일부를 보내지 못함"이 빠지던 경우를 고쳤습니다 |

## 0.15.0

손볼 필요 없습니다.

| 무엇 | 달라진 점 |
|---|---|
| 병합 알림 | GitHub 병합으로 받은 커밋의 `병합 확인` 사건이 정보(info)에서 주의(warning)로 바뀌었습니다. 앱에는 병합할 때마다 Windows 알림이 뜨고, 앱 밖 알림을 `min_severity = "warning"`이나 `"info"`로 받는 서버는 그쪽으로도 갑니다 |
| `approval = "merges"` | 스택에 적으면 GitHub 병합으로 받은 배포만 승인을 기다립니다([관리자의 승인을 받도록 하기](README.md#관리자의-승인을-받도록-하기-선택)). 적지 않으면 전과 같습니다. 앱은 새로 빌드하지 않아도 승인 단추가 그대로 동작하고, 새로 빌드하면 스택 화면에 "병합만 받음"이 보입니다 |

## 0.14.1

손볼 필요 없습니다.

| 무엇 | 달라진 점 |
|---|---|
| 첫 키 안내 | 승인을 기다리는 키만 있는 서버에서 키를 등록하면, 앱이 "승인을 기다립니다"를 제대로 알립니다. 전에는 첫 키처럼 안내했지만 실제로는 대기 목록에 들어갔습니다 |
| `[ops] web_require_otp` | 이 설정으로만 OTP 필수를 켠 서버에서, root 부품도 요청이 OTP를 확인한 세션에서 왔는지 다시 봅니다. 전에는 창구만 확인했습니다 |

## 0.14.0

손볼 필요 없습니다. 다만 **GitHub 병합 단추로 만든 병합 커밋이 이제 기본으로 배포됩니다.** 전처럼 거부하려면 스택에 `accept_merges = false`를 적으세요.

| 무엇 | 달라진 점 |
|---|---|
| 이력 이어 받기 | 강제 푸시로 이력이 바뀌어 거부된 스택에 앱의 "이력 이어 받기…" 단추가 나옵니다. 이 PC의 서명 키로 승인하면 그 커밋을 새 기준으로 배포합니다. 서명 확인은 그대로 합니다. 서버에서 `--force`로 손 배포하던 일을 대신합니다([이력을 다시 썼을 때](README.md#이력을-다시-썼을-때)) |
| GitHub 병합 받기 | GitHub 병합 단추로 만든 병합 커밋을 서버가 다시 계산해 같을 때 받습니다. 기본으로 켜져 있고, `accept_merges = false`로 끕니다. git 2.38 이상이 필요하며, 그보다 낮으면 전처럼 거부하고 `sudo signet doctor`가 알려 줍니다([GitHub에서 병합하기](README.md#github에서-병합하기)) |
| 창구의 경로 | `POST /ops/v1/stacks/accept-history`가 늘었습니다. 프록시가 `/ops/*`를 통째로 넘기면 고칠 것이 없습니다. 프록시에서 경로를 골라서만 넘긴다면 이 경로를 더해야 앱의 이력 이어 받기가 됩니다 |

## 0.13.0

**설치 전에 확인할 것이 셋 있습니다.** 그러지 않으면 다음 배포가 `정책 검사`에서 멈추거나 계정 관리 화면이 동작하지 않습니다. 서버 스크립트 방식의 스택은 정책 검사와 상관없습니다.

1. **포트.** 정책 검사가 이제 루프백·사설 주소가 아닌 곳에 여는 포트를 막습니다. `docker compose config`로 `ports`에 주소가 없는(`"8080:80"`) 서비스가 있으면, `127.0.0.1:8080:80`처럼 주소를 적거나 그 스택에 `allow.ports = [8080]`을 적어 두세요.
2. **바깥 네트워크.** `external`로 붙이는 네트워크(리버스 프록시와 함께 쓰는 네트워크 등)는 스택마다 `allow.networks = ["그 이름"]`으로 허락해야 합니다. 그 밖에 `oom_score_adj` 음수, 다른 로그 드라이버, 쓰기로 물린 폴더 안의 경로를 다른 서비스가 쓰는 것도 새로 걸립니다([compose 정책 검사](README.md#compose-정책-검사)). 올리기 전에 `sudo signet check`로 스택마다 확인하세요.
3. **직접 만든 계정 관리 화면.** `[accounts] web_requests`로 바깥 화면이 계정을 만들게 하던 길을 없앴습니다. 그 화면이 `/var/lib/signet/accounts`를 물고 있었다면 마운트를 빼고 그 폴더를 지우세요(설치가 알려 줍니다). 계정은 서버 명령과 앱으로만 만듭니다.

**발급은 서명으로만 합니다.** 첫 관리 계정은 서버 명령으로 만들고, 앱에서는 이 서버의 첫 키 말고는 무엇을 내주든 이미 허용된 키의 서명이 붙어야 합니다. 앱을 이 버전에 맞게 새로 빌드해야 앱에서 계정을 만들고, 관리 계정을 올리고, 같은 PC에서 토큰을 다시 받을 수 있습니다. 그 전에는 서버 명령(`sudo signet add-account`, `set-role`, `add-signer`)으로 합니다.

그 밖에 새 기능은 모두 설정에 적어야 켜지거나(함께 배포하기, 저장소 호스트), 켜져도 전과 똑같이 동작합니다(웹 로그인 이어 주기). 창구의 경로는 그대로이므로 프록시도 고칠 것이 없습니다.

**믿는 범위를 줄였습니다.** 창구가 뚫리거나 관리자 계정이 새도 서명 없이는 할 수 없어야 하는 일에, 그동안 돌아가는 길이 있었습니다. 아래 표의 앞쪽 여섯 줄이 그것입니다. 앱은 다른 관리자나 승인자의 계정을 되살릴 때 서명을 붙이도록 새로 빌드해야 합니다. 그 전에는 그 일을 서버에서 `sudo signet passwd`·`sudo signet clear-otp`로 합니다.

**설치 직후 한 번은 웹 로그인이 끊깁니다.** 이번부터 창구가 웹 세션을 `/run/signet-ops`에 적어 두는데, 설치하며 창구를 다시 시작할 때는 아직 적힌 것이 없기 때문입니다. 그 뒤로는 `systemctl restart signet-ops`로 끊기지 않습니다.

| 무엇 | 달라진 점 |
|---|---|
| 함께 배포하기 | `[deploy] parallel = 2`(2~8)를 적으면 스택을 함께 배포합니다. 적지 않으면 전처럼 하나씩입니다. 함께 빌드하면 메모리를 그만큼 더 쓰므로 여유가 있는 서버에서만 켜세요. 켜면 이름 없는 이미지 정리가 배포마다가 아니라 주기 끝에 한 번 돕니다([언제 도나](README.md#언제-도나)) |
| 배포 주기의 시간 한도 | `signet-deploy.service`의 `TimeoutStartSec`가 3000초에서 7200초가 됐습니다. 함께 배포할 때 한 주기가 다른 스택의 새 커밋도 이어서 맡기 때문입니다. 스택 하나의 배포 한도(40분)는 그대로입니다. drop-in으로 `TimeoutStartSec`를 정해 둔 서버는 그 값이 이깁니다 |
| 웹 로그인 | 창구를 다시 시작해도 이어집니다. 세션 값이 아니라 그 해시만 `/run/signet-ops/web-sessions.json`(창구 계정만 읽음)에 적고, 서버를 다시 켜면 사라집니다. 웹 로그인을 모두 끊으려면 `sudo systemctl stop signet-ops` 뒤에 `start` 합니다. 이어 주지 않으려면 `[ops] web_keep_sessions = false` |
| GitHub 밖의 저장소 | 스택에 `host = "git.example.com"`(SSH 포트가 다르면 `:2222`)을 적으면 그 호스트에서 저장소를 읽습니다. `sudo signet add-stack <이름> <소유자/저장소> --host <호스트>`도 됩니다. 그 호스트의 SSH 호스트 키는 직접 확인해 `/etc/signet/watch/known_hosts`에 더해야 하고, 그런 스택에는 `ci_workflow`를 적을 수 없습니다([저장소가 GitHub 밖에 있을 때](README.md#저장소가-github-밖에-있을-때)) |
| 검사한 compose 설정으로 배포 | 정책 검사를 통과한 설정을 `deploy-home/<스택>.compose.json`(root 600)에 남기고, 빌드부터 배포 후 단계, 실패 뒤 되돌리기까지 compose는 그 파일만 읽습니다. 검사 뒤에 배포 폴더의 compose 파일이나 `.env`가 바뀌어도 올라가는 것은 검사한 설정입니다 |
| 토큰 주인이 바뀔 때 | 다른 GitHub 계정의 토큰으로 바꾸면 새 주인을 저장소 소유자로 믿지 않고 `GitHub 토큰 주인 바뀜`(긴급) 알림을 냅니다. 믿으려면 앱에서 서명해 소유자로 더하거나 서버에서 `/etc/signet/gh-owner`를 지웁니다. 같은 주인의 새 토큰은 전처럼 됩니다. `gh-owner`에 `trusted` 줄이 하나 늘어납니다 |
| 첫 서명 키 | 한 번이라도 키를 폐기한 서버는 원격으로 첫 키를 받지 않습니다. 키를 모두 지웠다면 `sudo signet add-signer`로 넣습니다 |
| 남의 계정 되살리기 | 다른 관리 계정이나 배포 승인자의 비밀번호를 바꾸거나 OTP를 지우려면 서명한 승인이 필요합니다. 자기 비밀번호와 OTP는 관리 화면의 계정 목록에서 바꾸지 못하고 내 계정 화면에서만 바꿉니다 |
| 알림 부품 | `signet-notify`가 사건 기록, 설정, 주소 파일만 봅니다. 예전에는 같은 그룹이라 계정 파일도 읽을 수 있었습니다 |
| 새 서명 키 | 이 서버의 첫 키 말고는 OTP를 확인했어도 늘 승인을 기다립니다. `[accounts] signer_requires = "otp"`와 웹 설정의 "서명 키 등록 시 관리자 승인"은 없어졌습니다(적어 두어도 읽지 않습니다) |
| 계정 만들기, `admin`으로 올리기 | 앱에서 하려면 서명한 승인이 필요합니다. 앱이 비밀번호를 scrypt로 계산해 보냅니다. `[accounts] web_requests`·`default_role`·`web_roles`와 `signet confirm-account`는 없어졌습니다. 서버 명령으로 역할 없이 만들면 `admin`입니다 |
| 토큰 다시 받기 | 이미 허용된 키로 조회 토큰을 다시 받으려면 앱이 그 키로 서명한 승인을 붙입니다. 이름도 그 키가 허용된 이름이어야 합니다 |
| 정책 검사 | 포트 주소를 표기와 상관없이 봅니다(`::0`, `::ffff:0.0.0.0` 등도 모든 주소). 바깥 네트워크(`allow.networks`), OOM 설정, 로그 드라이버, 복제 수(20 넘으면 거부), 쓰기로 물린 폴더 안의 경로, 다른 프로젝트의 compose `name`을 새로 봅니다 |
| 알림 | 앱 밖 알림(Discord, Slack, ntfy)에 요청 주소와 키 지문을 싣지 않습니다. 사건이 알림 전에 밀려나면 몇 건이 빠졌는지 먼저 알리고, 긴급 사건은 기록을 자를 때도 남깁니다. 거부된 요청이 쏟아지면 10분에 30건까지만 기록하고 `requests_flood`로 한 번 알립니다 |
| 관리 계정 OTP | 관리 계정(`admin`)은 서버 설정과 상관없이 OTP가 필수입니다. OTP를 켜지 않은 관리 계정은 앱에서 자기 OTP를 켜는 것과 비밀번호 바꾸기만 됩니다. 올리기 전에 `sudo signet list-accounts`로 확인하고, 꺼진 관리 계정이 있으면 `sudo signet set-otp <이름>`으로 켜 두세요 |
| `install.sh` | 소스 저장소의 `.git` 주인이 root가 아니면 멈춥니다. `--require-signed`는 `/etc/signet/allowed_signers`가 있어야 합니다 |
| 포트 | 모든 주소에 여는 포트는 `allow.ports`로 허락해야 합니다(위 참고) |
| 이미지 정리 | 그 스택이 빌드하다 남긴 이름 없는 이미지만 지웁니다(compose 라벨로 거름). signet 밖의 이미지는 건드리지 않습니다. `[deploy] prune_images = false`면 지우지 않습니다 |
| 역할별로 보이는 것 | 배포·조회 계정에는 `/status`의 막은 주소, 업데이트, 토큰 상태, 백업, 소유자와 기다리는 키의 주소·계정이 가지 않고, `/repos`는 관리 계정만 받습니다. 원격 스택 관리 값도 가지 않으므로, 그 계정으로 등록한 PC의 앱에는 스택 등록·제외 단추가 없습니다. 계정을 지우면 그 계정으로 등록한 기기의 조회 토큰도 없어집니다 |
| 로그인 | 앱의 관리 세션과 웹 세션은 한 계정이 표의 4분의 1까지만 씁니다. 등록한 기기의 토큰으로 로그인 잠금을 건너뛰는 것은 그 기기의 계정일 때만입니다. 기기 이름 확인에서 틀린 비밀번호도 로그인 실패로 셉니다. 저장소 목록을 새로 받는 일은 관리 계정이 로그인할 때 1분에 한 번까지입니다. 현재 비밀번호를 다시 묻는 곳에서 틀린 것도 로그인 실패로 셉니다. OTP 필수인 서버에서는 root 부품도 OTP 확인 여부를 다시 봅니다 |
| 유닛과 권한 | `signet-verify`·`signet-repos`·`signet-enroll`·`signet-collect`는 파일을 다루는 권한만 갖고, `signet-deploy`는 새 권한을 얻지 못합니다(`NoNewPrivileges`). `signet-verify`는 쓸 수 있는 곳이 `intake`·`state`·`pub`·`pending`으로 줄었습니다. `mirror`·`pending` 폴더는 750, 묶음은 640이 됩니다. 창구는 docker를 끌어올리지 않습니다(`Wants=docker.service`를 뺐습니다) |
| `/status` | 스택에 `host`가 붙습니다. GitHub 저장소면 `null`입니다 |
| 명령줄 도구 | Windows 앱을 쓸 수 없는 PC(Linux, macOS)에서 키 등록, 조회, 배포 조작을 하는 [`signet-cli`](../signet-cli/README.md)가 생겼습니다. 서버에서 할 일은 없습니다 |
| 앱 | 서명을 맡길 때 git이 보내는 인자 모양만 받고, 서명할 내용을 복사해 둔 뒤 서명합니다. 평소 쓰임은 달라지지 않습니다. 새로 빌드해 쓰는 것을 권합니다 |

## 0.12.0

**웹 화면이 보기 전용이 됩니다.** 재배포·일시정지·승인·되돌리기, 계정, GitHub 토큰, 스택, 서명 키, 설정, 비밀번호와 OTP는 전부 앱에서 합니다. 웹의 설정 탭과 단추가 사라지고 `POST /ops/v1/web/*`는 로그인과 로그아웃만 남습니다. 앱이 이 버전에 맞게 올라오기 전에는 그 일들을 서버 명령으로 합니다.

**서명 키 승인, 저장소 소유자 추가, 설정 끄기는 서명이 필요합니다.** 앱이 PC의 서명 키로 서명한 승인을 붙여야 하고, 계정과 OTP만으로는 되지 않습니다. 서버 명령(`sudo signet approve-signer` 등)은 그대로 됩니다.

프록시에서 경로를 골라 넘기는 서버는 `GET`·`POST /ops/v1/manage/*`를 열고, `POST /ops/v1/web/*`는 `/web/login`·`/web/logout`만 남깁니다.

| 무엇 | 달라진 점 |
|---|---|
| 설정 이름 | `[ops] web_admin`이 `remote_admin`이 됐습니다. 예전 이름도 읽습니다. `web`을 켜지 않은 서버에서도 앱의 관리는 받습니다 |
| 첫 서명 키 | 허용된 키도 승인을 기다리는 키도 없는 서버에서 `admin` 계정이 보낸 첫 키는 승인 없이 들어갑니다. 0.13부터는 폐기한 키도 없어야 합니다 |
| `signet add-signer` | 서버에서 공개 키를 바로 넣는 명령이 생겼습니다 |
| `signet init` | 첫 관리자 계정의 아이디와 비밀번호를 묻습니다. 물어볼 수 없으면 `--admin <아이디>`와 만들어 준 비밀번호를 씁니다 |
| 웹 로그인 | OTP 코드를 넣을 때 "이 브라우저에서 OTP 요구 안 함"을 고를 수 있습니다(30일) |
| 알림 | 역할에 따라 받는 알림이 달라집니다. 조회·배포 계정은 서버 상태(인증서, UPS, 백업, 일일 요약)와 서명 키 승인 대기 알림을 받지 않습니다. 자기 계정의 일은 본인에게 갑니다([역할별 알림](README.md#역할별-알림)) |
| 조회의 `401` | 대기 중이거나 거부된 요청의 토큰이면 본문의 `error`가 `signer_pending`·`signer_declined`입니다 |
| OTP 필수 서버 | OTP가 없는 계정도 앱의 관리 화면에 로그인해 자기 OTP를 켤 수 있습니다. 그 전에는 다른 일이 되지 않습니다 |

## 0.11.0

**새 서명 키의 기본이 바뀝니다.** 이제 OTP를 확인한 요청도 관리자가 승인해야 등록됩니다. 예전처럼 OTP를 확인한 요청을 바로 받으려면 `[accounts] signer_requires = "otp"`를 적거나 웹 설정 탭에서 "서명 키 등록 시 관리자 승인"을 끕니다. 이미 등록된 키는 그대로입니다.

`[ops] web_require_otp = true`인 서버는 OTP가 없는 계정도 로그인은 되고, OTP를 켜기 전에는 계정 화면만 열립니다. 앱의 로그인(`/session`)과 키 등록도 OTP가 없는 계정이면 거절합니다.

프록시에서 경로를 골라 넘기는 서버는 `POST /ops/v1/web/*`에 더해 `POST /ops/v1/signers/check`를 엽니다.

| 무엇 | 달라진 점 |
|---|---|
| 서명 키 승인 | 웹 화면에서도 됩니다. OTP를 켠 `admin` 계정이 OTP로 로그인했을 때만 됩니다. OTP는 웹 설정 탭에서 자기 계정에 켤 수 있습니다(서버의 `sudo signet set-otp <이름>`도 그대로) |
| 같은 이름의 키 | 이미 있는 기기 이름으로 새 키가 오면 요청·승인 알림과 `approve-signer` 출력, 앱에 주는 응답(`replaces`)이 기존 기기의 조회가 끊긴다고 알립니다 |
| 계정별 저장소 범위 | `sudo signet set-repos <이름> <소유자/저장소>…` 또는 웹 설정 탭. 정하지 않은 계정은 지금처럼 전부 봅니다 |
| 기기 이름 조회 | `POST /ops/v1/signers/check`가 생겼습니다. 프록시에서 경로를 골라 넘기는 서버는 이 경로를 더합니다 |
| GitHub 토큰 점검 | 토큰에 쓰기 권한이 있으면 `GitHub 토큰 권한 과다` 알림이 옵니다. 토큰은 계속 쓰입니다. 알림이 오면 읽기 권한만 있는 fine-grained 토큰으로 바꿉니다 |
| 알림 | 설명을 문장으로 고쳤고, 알림에 서버 명령과 요청한 주소를 적지 않습니다. 계정·로그인·GitHub 토큰 알림은 `admin`에게만 나갑니다 |
| 조회 토큰 파일 | `ops-tokens`의 줄에 등록한 계정이 셋째 칸으로 붙습니다. 예전 줄은 그대로 읽고, 그 기기는 계정이 적혀 있지 않아 저장소 범위를 가리지 않고 전부 봅니다. 범위를 걸려면 그 기기에서 다시 등록합니다 |

## 0.10.1

compose 정책 검사를 조였습니다. **올리기 전에 정해진 절차(`template = "compose"`)를 쓰는 스택마다 `sudo signet check <스택>`을 돌려 보세요.** 새로 걸리는 것이 있으면 그 스택의 배포가 `정책 검사`에서 멈춥니다.

| 무엇 | 하지 않으면 | 하는 법 |
|---|---|---|
| 모르는 compose 항목 | signet이 아는 항목만 받습니다. `models`, 옛 표기 `net`·`volume_driver`·`credential_spec` 같은 항목이 있으면 걸립니다 | 지금 쓰는 표기로 바꾸거나 뺍니다 |
| 새로 검사하는 항목 | `cgroup_parent`, `runc`이 아닌 `runtime`, `gpus`, `deploy.resources`의 `devices`, `external_links`가 걸립니다 | `check`가 보여 주는 허락 목록(`privileged`·`host`)을 적습니다 |
| 빌드가 읽고 쓰는 경로 | 배포 폴더 밖의 `dockerfile`·`additional_contexts`, `type=local`인 빌드 캐시, `label_file`이 걸립니다 | 파일을 배포 폴더 안으로 옮깁니다. 캐시와 `label_file`은 `binds`로 허락할 수 있습니다 |
| 드라이버 | `bridge`가 아닌 네트워크, 그 밖의 `driver_opts`, `local`이 아닌 볼륨 드라이버가 걸립니다 | 서버에서 직접 만들어 `external`로 붙입니다 |

그 밖에 바뀐 것 (손볼 필요 없음)

- 로그인 실패를 세는 표가 가득 차면, 처음 보는 주소를 막지 않고 가장 오래된 주소의 기록을 비웁니다. 주소를 많이 가진 쪽이 모든 사람의 로그인을 막지 못하게 하려는 것입니다. 계정마다 세는 한도는 그대로이고, 없는 계정 이름은 계정 칸을 만들지 않습니다
- `/events`와 밖으로 보내는 알림이 사건 번호를 숫자로 비교합니다. 예전에는 999999번을 넘으면 알림이 더 나가지 않았습니다. 이제 999999번을 넘어도 순서가 맞습니다. 앱도 같이 고쳤으니 새로 빌드하세요(옛 앱은 그때부터 읽지 않은 알림 표시가 틀립니다)

## 0.10.0

손볼 필요 없음. 지금 있는 계정은 전부 `admin`으로 읽혀 하던 일을 그대로 합니다.

- 계정 역할(`viewer`·`deployer`·`admin`): `signet set-role`, `signet add-account <이름> --role`, `[accounts] default_role`·`web_roles`
- 스택 추가·제외·재배포와 키 등록의 사건에 계정 이름(`account`)이 남습니다
- 로그인 응답에 `account`·`role`·`can`이 더해졌습니다. 옛 앱은 무시합니다
- 지운 계정의 세션이 만료를 기다리지 않고 바로 끊깁니다
- 스택별 서명자: 스택의 `signers`, 앱에서 추가한 스택에는 `[remote_stacks] signers`
- 개수 한도를 `[limits]`로 바꿀 수 있습니다
- 조직 저장소: `[remote_stacks] owners`
- 서버 이름 `[host] name`, 스택 묶음 `group`. `/status`에 `server_id`·`server_name`이 더해졌습니다
- 일시정지와 재개: `signet pause-stack`·`resume-stack`, `POST /stacks/pause`·`/stacks/resume`
- 앱 밖 알림: `/etc/signet/notify-url`, `[notify]`, `signet notify-test`. 새 계정 `signet-notify`와 유닛 `signet-notify.timer`가 생깁니다. 주소 파일이 없으면 아무것도 보내지 않습니다
- 웹 화면: `[ops] web = true`를 적은 서버에서만 `/ops/ui/`가 열립니다. `admin` 계정은 여기서 계정·권한·GitHub 토큰·스택·서명 키를 관리합니다(`web_admin = false`로 끌 수 있습니다)
- `signet init`이 계정이 없는 서버에 `admin` 계정을 만들고 비밀번호를 한 번 보여 줍니다
- 관리자 승인: 스택에 `approval = "required"`를 적은 경우에만 배포 전에 승인을 기다립니다. `signet approve-deploy`·`reject-deploy`·`list-approvals`, `POST /deploys/approve`
- 되돌리기: `signet rollback-stack`. 원격(`POST /stacks/rollback`)은 `[ops] remote_rollback = true`를 적은 서버만 받습니다. `run.py deploy --force --commit`에 `--pause`가 생겼습니다

프록시에서 `/ops/v1`의 경로를 골라 넘기는 서버는, 쓰려는 기능에 맞춰 `POST /ops/v1/stacks/pause`·`/stacks/resume`·`/stacks/rollback`·`/deploys/approve`·`/web/*`와 `GET /ops/ui/*`를 더해야 합니다. 더하지 않으면 그 기능만 프록시에서 막히고 나머지는 그대로 돕니다.

## 0.9.0

리버스 프록시와 분리하고, 배포 경로와 창구를 조인 버전입니다. 기본값이 조여졌으므로 **올리기 전에 아래를 맞추지 않으면 배포가 멈춥니다.**

| 무엇 | 하지 않으면 | 하는 법 |
|---|---|---|
| 프록시 주소 | signet이 더는 프록시 설정을 쓰지 않습니다. 저장소의 `signet.config.toml`에 남은 `[expose]`·`[edge]`·`[check]`는 읽지 않습니다 | 스택마다 프록시 설정에 블록을 직접 적습니다. `signet setup-edge`는 없어졌습니다 |
| 믿을 프록시 | 프록시가 컨테이너면 모든 요청이 주소 하나로 세어져 로그인 제한이 한꺼번에 걸립니다 | `sudo signet init --proxy container --proxy-ip <주소>` 또는 `[ops] trusted_proxies` |
| 배포 폴더의 주인 | 주인이 로그인 계정이면 배포가 `설정` 단계에서 실패합니다 | 전용 계정으로 바꿉니다([README](README.md#배포-폴더의-주인)). 믿는 계정이면 스택에 `trust_deploy_owner = true` |
| compose 정책 | 배포 폴더 밖의 경로 마운트, `cap_add`, `privileged` 등이 있으면 `정책 검사`에서 실패합니다 | `sudo signet check <스택>`이 보여 주는 허락 목록을 설정에 적습니다 |
| 관리 화면의 계정 요청 | 직접 만든 화면으로 계정을 만드는 서버에서 요청이 거부됩니다 | `[accounts] web_requests = true` |
| 새 서명 키 | OTP를 켜지 않은 계정으로 등록한 새 키는 승인 대기로 들어갑니다(로그인과 스택 관리는 그대로 됩니다) | 대기 중인 키는 `sudo signet approve-signer <이름>`. 승인 없이 바로 등록하려면 `sudo signet set-otp <이름>` |
| 앱 | 로그인 요청에 조회 토큰을 같이 보내고, 키가 승인을 기다리면 그렇게 알려 줍니다. 옛 앱도 동작하지만 계정 잠금 예외와 승인 대기 안내는 받지 못합니다 | 앱을 새로 빌드합니다 |
| compose의 변수 | compose 파일에서 `SIGNET_COMMIT`·`SIGNET_STACK`·`DEPLOY_DIR`을 쓰던 프로젝트는 그 값이 비어 나옵니다(정해진 절차를 쓰는 스택) | 필요한 값은 서버의 `.env`에 적습니다 |

새로 생긴 것 (손볼 필요 없음)

- 명령: `signet init`, `add-stack`, `remove-stack`, `check`, `doctor`, `version`, `approve-signer`, `remove-signer`, `revoke-token`, `list-signers`, `confirm-account`
- 스택별 설정 파일 `/etc/signet/stacks.d/<이름>.toml`. `projects.toml`의 `[stacks.*]`도 그대로 읽습니다. 옮기려면 스택의 항목을 머리글 없이 그 파일에 적고, `[stacks.<이름>.allow]`는 `[allow]`로 바꾼 뒤 `projects.toml`에서 지웁니다
- 실패한 배포는 파일을 이전 배포본으로 되돌립니다. `rollback = true`면 컨테이너도 되돌립니다
- `install.sh --require-signed`, `--no-start`
