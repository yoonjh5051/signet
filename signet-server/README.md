# signet-server

GitHub에 올라온 커밋 중 **등록해 둔 키로 서명된 것만** 서버에 배포하는 프로그램입니다. 배포 결과와 서버 상태는 HTTP API로 제공하고, [앱](../signet-client/README.md)이 그것을 받아 보여 줍니다. 계정을 만들어 두면 앱에서 키 등록, 스택 관리, 일시정지, 승인, 되돌리기 같은 요청도 보낼 수 있습니다.

Python 표준 라이브러리만 써서 따로 설치할 패키지가 없고, systemd 유닛으로 돕니다. 웹훅은 받지 않습니다. 서버가 1분마다 GitHub를 보러 나갑니다.

이 문서는 서버를 설치하고 운영하는 사람을 위한 설명서입니다. signet이 무엇이고 왜 만들었는지는 [저장소 README](../README.md)에 있고, 설계하면서 정한 것과 각각의 장단점은 [HANDOVER.md](HANDOVER.md)에 적어 두었습니다.

AI 도우미에게 맡기려면 [AI에게 맡기는 설치 안내](../docs/ai-setup.md)를 읽게 하세요.

처음 설치한다면 "설치 따라 하기"부터 "보안 설정"까지 순서대로 읽으세요. 나머지는 필요할 때 찾아보면 됩니다.

| 분류 | 절 |
|---|---|
| 어떤 프로그램인지 | [동작 흐름](#동작-흐름) · [구성 요소](#구성-요소) |
| 서버에 올리기 | [설치 따라 하기](#설치-따라-하기) → [배포 켜기](#배포-켜기) → [보안 설정](#보안-설정) |
| 배포 | [배포가 처리되는 과정](#배포가-처리되는-과정) · [프로젝트 저장소에서 일하는 방식](#프로젝트-저장소에서-일하는-방식) · [저장소의 signet.config.toml](#저장소의-signetconfigtoml) · [주소 열기](#주소-열기-리버스-프록시) |
| 외부 연결 | [GitHub 토큰](#github-토큰) · [API 서버 열기](#api-서버-열기) · [웹 화면](#웹-화면-선택) · [앱 밖 알림](#앱-밖-알림-선택) |
| 계정과 권한 | [계정과 원격 요청](#계정과-원격-요청-선택) · [앱에서 하는 관리](#앱에서-하는-관리) |
| 배포 다루기 | [스택별 서명자](#스택별-서명자) · [일시정지와 재개](#일시정지와-재개) · [승인](#관리자의-승인을-받도록-하기-선택) · [되돌리기](#이전-배포본으로-되돌리기) |
| 운영 | [운영](#운영) · [파일 위치](#파일-위치) · [보안 설계](#보안-설계) |

## 동작 흐름

```
개발 PC ──(서명한 커밋 push)──▶ GitHub
                                  │  1분마다 조회 (읽기 전용 배포 키)
                                  ▼
 ┌─ 서버 ──────────────────────────────────────────────────────────────┐
 │ 감시 watch ──▶ 검증 verify ──▶ 배포 deploy ──▶ 스택의 배포 절차             │
 │ (signet 계정)   (root)          (root)                                      │
 │                    │               │                                        │
 │ 수집 collect ──────┴───────────────┴──▶ /var/lib/signet/state (기록 파일)    │
 │ (root, 서버 상태)                              │                             │
 │                                    API 서버 serve (signet-ops 계정)        │
 └───────────────────────────────────────────────┼─────────────────────────────┘
                                                  ▼
                              리버스 프록시 ──▶ 앱 (조회와 요청) · 웹 화면 (조회)
```

커밋이 배포되려면 세 가지가 모두 맞아야 합니다.

1. 브랜치의 마지막 커밋이 허용된 키로 서명돼 있습니다.
2. 그 커밋이 지금 배포본의 후속 커밋입니다. 되돌리거나 갈라진 이력은 거부합니다.
3. 스택에 `ci_workflow`를 적었다면 그 GitHub Actions 워크플로가 통과했습니다.

스택마다 [서명자](#스택별-서명자)를 좁히거나 [승인](#관리자의-승인을-받도록-하기-선택)을 받게 할 수도 있습니다. 이런 조건은 서명 위에 더해질 뿐 서명을 대신하지 않습니다.

## 구성 요소

일을 프로세스 여러 개로 나눠 두었습니다. 프로세스끼리는 파일로만 주고받고, root 권한이 필요 없는 일은 권한 없는 계정이 맡습니다.

| 프로세스 | 실행 | 계정 | 하는 일 |
|---|---|---|---|
| 감시 `watch` | 1분 타이머 | `signet` | GitHub 브랜치를 조회해 새 커밋을 넘깁니다 |
| 검증 `verify` | 감시가 넘기면 | root | 받은 커밋의 서명을 판정해 기록합니다 |
| 배포 `deploy` | 30초 타이머 | root | 조건을 확인하고, 파일을 반영하고, 배포 절차를 실행합니다 |
| 수집 `collect` | 1분 타이머 | root | 컨테이너, 디스크, UPS, 백업, 인증서 상태를 모읍니다 |
| API 서버 `serve` | 상주 | `signet-ops` | 기록을 HTTP로 내보내고, 앱의 요청을 받아 요청 파일로 넘깁니다 |
| 등록 `enroll` | 요청 파일이 놓이면 | root | API 서버가 넘긴 요청을 계정과 역할부터 다시 검사해서 반영합니다 |
| 저장소 목록 `repos` | 요청이 있을 때 | root | 앱에서 스택을 추가할 때 고를 저장소와 브랜치를 조회합니다 |
| 알림 `notify` | 1분 타이머 | `signet-notify` | 새 이벤트를 Discord 같은 곳으로 보냅니다. 주소를 적어 두었을 때만 일합니다 |

## 설치 따라 하기

빈 서버에서 시작해 "서명을 판정해 기록하는" 상태까지 갑니다. 아직 배포는 하지 않습니다. 배포는 다음 절인 [배포 켜기](#배포-켜기)에서 켭니다.

예시는 저장소 `octocat/myapp`의 `main` 브랜치를 `/srv/myapp`에 배포하는 경우입니다. 이름은 자기 것으로 바꿔서 따라 하세요.

### 빠른 방법: 명령으로 하기

[필요한 것](#1-필요한-것)을 갖추고 [저장소를 받았다면](#2-저장소-받기) 나머지는 명령 몇 개로 끝납니다.

```bash
sudo ./install.sh                                   # 설치
sudo signet init                                    # 전용 계정, 관리 계정, API 서버 주소를 맞추고 프록시에 넣을 설정을 보여 줍니다
sudo signet add-stack myapp octocat/myapp --url https://myapp.example.com
                                                    # 배포 키, 배포 폴더, 설정 파일을 만들고 남은 일을 알려 줍니다
sudo signet check myapp                             # 배포하지 않고 미리 봅니다
sudo signet doctor                                  # 서버 전체를 점검합니다
```

| 명령 | 하는 일 |
|---|---|
| `signet init` | 배포 전용 계정 `signet-deploy`를 만들고 API 서버 주소(`[ops] listen`, `trusted_proxies`)와 systemd의 허용 주소를 맞춥니다. 계정이 하나도 없으면 첫 관리 계정도 만듭니다(아이디를 묻고, 그냥 넘기면 `admin`). 고치기 전의 `projects.toml`은 `.bak-<시각>`으로 남깁니다. 프록시와 방화벽은 건드리지 않고 넣을 내용만 보여 줍니다 |
| `signet add-stack <이름> <소유자/저장소>` | 읽기 전용 배포 키, 배포 폴더, 빈 `.env`, `/etc/signet/stacks.d/<이름>.toml`을 만들고 GitHub에 등록할 공개 키를 보여 줍니다. 이름은 소문자, 숫자, `-`로 32자까지입니다. 옵션은 `--branch`, `--dir`(기본 `/srv/<이름>`), `--url`, `--ci`, `--host`, `--enforce`, `--proxy-network`(프록시가 컨테이너일 때 [함께 쓸 네트워크](#프로젝트를-프록시에-붙이는-방법)를 허용합니다) |
| `signet check <이름>` | 설정과 권한, 마지막 커밋의 서명과 이력, compose 정책, `.env`에 빠졌거나 비어 있는 이름을 봅니다. `.env.example`에서 `#`으로 꺼 둔 이름도 서버에 없으면 알려 줍니다. 정책에 걸리면 **compose 파일에서 바꿀 줄**과, 바꿀 수 없을 때 서버에서 허용하는 명령을 보여 줍니다. 아무것도 바꾸지 않습니다 |
| `signet allow <이름> [<항목> <값>…] [--remove]` | [compose 정책](#compose-정책-검사)에서 그 스택에 허용할 것을 더하거나(`--remove`면 빼고), 항목 없이 부르면 지금 허용한 것을 보여 줍니다. 앱에서 추가한 스택에도 씁니다 |
| `signet doctor` | 유닛, API 서버 주소, 배포 키, 토큰, docker, 계정, 스택별 권한을 한 화면에 보여 줍니다. 아무것도 바꾸지 않습니다. `--offline`이면 저장소에 접속해 보는 일은 건너뜁니다 |
| `signet remove-stack <이름> [--down \| --purge]` | 스택을 설정에서 뺍니다. `--down`은 컨테이너도 내리고, `--purge`는 배포 폴더까지 지웁니다. 이미 뺀 스택에 붙이면 정리만 합니다. `projects.toml`에 적은 스택은 그 파일에서 직접 지우라고 알려 줍니다 |

`check`와 `doctor`는 문제가 있으면 종료 코드 1로 끝나서 스크립트에서 쓰기 좋습니다.

아래 1~7은 같은 일을 손으로 하는 설명입니다. 명령으로 했다면 [6. 서명 키 등록](#6-서명-키-등록)으로 넘어가세요.

### 1. 필요한 것

| 무엇 | 왜 |
|---|---|
| systemd가 있는 Linux | 프로세스가 전부 systemd 유닛과 타이머입니다 |
| Python 3.11 이상 | Ubuntu 24.04, Debian 12부터 기본으로 들어 있습니다 |
| git 2.34 이상 | SSH 서명을 확인합니다. GitHub의 병합 버튼을 쓰려면 2.38 이상이 필요합니다 |
| OpenSSH, rsync, tar, `setpriv`(util-linux) | GitHub 접속과 서명 확인, 파일 반영에 씁니다 |
| docker와 compose 플러그인 | 정해진 배포 절차(`template = "compose"`)를 쓸 때 |

`upsc`(UPS), `fail2ban-client`(차단 IP), `apt-check`(업데이트 수)는 있으면 쓰고, 없으면 그 항목만 비어서 나옵니다.

```bash
# Debian·Ubuntu 기준
sudo apt install git rsync openssh-client python3 curl util-linux
```

`install.sh`가 설치하기 전에 확인해서, 빠진 것이 있으면 아무것도 바꾸지 않고 무엇이 필요한지 알려 줍니다.

### 2. 저장소 받기

```bash
sudo git clone https://github.com/<소유자>/signet.git /opt/signet
cd /opt/signet/signet-server
```

다른 곳에 받아도 되지만 **root만 쓸 수 있는 곳**이어야 합니다. `install.sh`를 root로 실행하기 때문입니다.

받은 폴더는 나중에 갱신할 때 쓰니 그대로 두세요. 실제로 도는 코드는 설치할 때 복사해 둔 `/usr/local/lib/signet`입니다. 이 폴더의 소스를 고쳐도 다시 설치하기 전에는 바뀌지 않습니다.

### 3. 설치

```bash
sudo python3 -I -m unittest discover -s tests   # 테스트 (선택)
sudo ./install.sh                               # 설치본과의 차이를 보여 주고 물어본 뒤 설치합니다
```

| 옵션 | 뜻 |
|---|---|
| `--yes` | 묻지 않고 설치합니다 |
| `--require-signed` | 마지막 커밋이 이 서버가 허용한 키(`/etc/signet/allowed_signers`)로 서명돼 있을 때만 설치합니다. signet을 직접 서명해 올리는 서버에서 씁니다([갱신](#갱신)) |
| `--no-start` | 코드만 바꾸고 유닛을 켜거나 다시 띄우지 않습니다 |

설치하면 시스템 계정 셋(`signet`, `signet-ops`, `signet-notify`), 코드(`/usr/local/lib/signet`), 관리 명령(`/usr/local/bin/signet`), 설정 폴더(`/etc/signet`), 기록 폴더(`/var/lib/signet`), systemd 유닛이 생깁니다. 이미 있는 설정은 건드리지 않습니다. 자세한 자리는 [파일 위치](#파일-위치)에 있습니다.

막 설치한 서버에는 스택이 하나도 없어서 타이머만 돌고 아무 일도 하지 않습니다.

```bash
systemctl list-timers 'signet-*'      # 타이머 네 개가 보이면 정상입니다
systemctl status signet-ops           # active (running)
```

### 4. 배포 키: 서버가 저장소를 읽는 열쇠

서버는 저장소를 **읽기 전용 배포 키**(SSH)로 읽습니다. GitHub가 같은 키를 두 저장소에 등록해 주지 않으므로 저장소마다 하나씩 만듭니다. 한 저장소의 브랜치 여러 개를 쓰더라도 키는 하나면 됩니다.

```bash
REPO=octocat/myapp
KEY=/etc/signet/watch/${REPO/\//__}_ed25519          # → /etc/signet/watch/octocat__myapp_ed25519
sudo ssh-keygen -t ed25519 -N "" -C signet-watch -f $KEY
sudo chown signet:signet $KEY $KEY.pub && sudo chmod 600 $KEY
sudo cat $KEY.pub
```

파일 이름은 이 규칙을 따라야 감시가 찾습니다. 마지막 명령이 출력한 한 줄을 GitHub 저장소의 **Settings → Deploy keys → Add deploy key**에 붙여 넣습니다. **Allow write access는 체크하지 마세요.** 서버는 읽기만 하면 됩니다.

GitHub의 호스트 키는 설치할 때 `/etc/signet/watch/known_hosts`에 넣어 두었습니다. 감시는 이 파일에 없는 호스트에는 접속하지 않습니다. 지문이 GitHub 문서("GitHub's SSH key fingerprints")의 ED25519 값과 같은지 한 번 확인해 두면 좋습니다.

```bash
ssh-keygen -lf /etc/signet/watch/known_hosts      # SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU
```

#### 저장소가 GitHub 밖에 있을 때

Gitea, Forgejo, GitLab처럼 `git@<호스트>:<소유자>/<저장소>.git`로 읽을 수 있는 곳이면 서명 확인과 배포가 똑같이 됩니다. 스택에 `host`를 적습니다.

```bash
sudo signet add-stack wiki me/wiki --host git.example.com          # SSH 포트가 22가 아니면 git.example.com:2222
```

- 명령이 출력한 공개 키를 그 저장소의 읽기 전용 배포 키로 등록합니다.
- 그 호스트의 SSH 호스트 키를 `/etc/signet/watch/known_hosts`에 더합니다. 명령이 `ssh-keyscan` 줄을 보여 줍니다. 받아 온 키의 지문을 그 호스트 관리자에게서 받은 값과 맞춰 본 뒤에 넣으세요.
- `ci_workflow`, 앱에서 저장소 고르기, 토큰 점검은 GitHub 저장소에서만 됩니다.
- 이름(`소유자/저장소`)이 같은 저장소를 두 호스트에서 읽을 수는 없습니다.

### 5. `projects.toml` 처음 채우기

서버 설정은 `/etc/signet/projects.toml`에 있습니다. 설치가 넣어 둔 예시를 고쳐서 스택을 적습니다. "스택"은 저장소의 브랜치 하나와 그것이 배포되는 폴더 하나를 묶은 것입니다. 같은 저장소의 `dev` 브랜치를 다른 폴더에 올리고 싶으면 스택을 하나 더 적습니다.

```toml
# "observe": 서명을 판정해 기록만 합니다.  "enforce": 조건이 맞는 커밋을 배포합니다.
mode = "observe"

[ops]
listen = "127.0.0.1:3300"        # API 서버가 듣는 주소

[host]
disks = ["/"]                    # 사용량을 볼 마운트 지점

[stacks.myapp]                   # myapp 이 스택 이름입니다
repo = "octocat/myapp"
branch = "main"
deploy_dir = "/srv/myapp"        # 파일을 반영할 폴더
template = "compose"             # 배포 절차
```

스택마다 파일 하나로 나눠 적어도 됩니다. `signet add-stack`이 이 방식을 씁니다. `/etc/signet/stacks.d/<이름>.toml`에 헤더(`[stacks.myapp]`) 없이 적고, 표는 `[allow]`만 씁니다. 같은 이름을 양쪽에 적으면 설정 오류입니다.

```toml
# /etc/signet/stacks.d/myapp.toml
repo = "octocat/myapp"
branch = "main"
deploy_dir = "/srv/myapp"
template = "compose"
mode = "enforce"
require = [".env"]
url = "https://myapp.example.com"

[allow]
binds = ["/srv/myapp-data"]
```

스택에 적을 수 있는 항목입니다. 꼭 필요한 것은 `repo`와, 배포할 때의 `deploy_dir`뿐입니다.

| 항목 | 뜻 |
|---|---|
| `repo`, `branch` | 저장소 `소유자/이름`과 볼 브랜치(기본 `main`) |
| `host` | [저장소가 GitHub 밖에 있을 때](#저장소가-github-밖에-있을-때)의 호스트 |
| `deploy_dir` | 파일을 반영할 폴더. 미리 만들어 둡니다 |
| `deploy_user` | 파일을 쓸 계정을 폴더 소유자와 다르게 할 때 |
| `mode` | 이 스택만 `observe`/`enforce`를 다르게 둘 때 |
| `template` | `"compose"`면 정해진 절차, 없으면 `/etc/signet/deploy/<이름>.sh` |
| `require` | 배포 전에 있어야 하는 파일과 폴더. 예: `[".env", "/srv/data/myapp"]` |
| `ci_workflow` | 예: `"ci.yml"`. 이 워크플로가 통과할 때까지 기다립니다. [GitHub 토큰](#github-토큰)이 필요합니다 |
| `signers` | 배포를 일으킬 수 있는 [서명자](#스택별-서명자) |
| `approval`, `approvers` | [승인](#관리자의-승인을-받도록-하기-선택)을 받은 뒤에 배포합니다 |
| `require_signed` | `"all"`이면 마지막 커밋만이 아니라 이전 배포본 뒤의 모든 커밋에 서명을 요구합니다 |
| `accept_merges` | `false`면 [GitHub 병합 버튼](#github에서-병합하기)로 만든 커밋을 받지 않습니다 |
| `rollback` | `true`면 배포가 실패했을 때 [컨테이너도 되돌립니다](#실패한-배포는-되돌립니다) |
| `trust_deploy_owner` | 배포 폴더의 소유자가 로그인 계정이어도 배포합니다 ([배포 폴더의 소유자](#배포-폴더의-소유자)) |
| `[allow]` | [compose 정책 검사](#compose-정책-검사)에서 허용할 것 |
| `group`, `url` | 화면에 보일 묶음 표시와 주소(`https://`). 표시만 합니다 |
| `deployed_git_dir`, `deployed_commit_file` | 전부터 돌던 스택에서 지금 배포본이 무엇인지 알려 주는 방법. 둘 중 하나만 씁니다 |

스택 말고 적을 수 있는 표입니다. 전체 예시는 [etc/projects.example.toml](etc/projects.example.toml)에 있습니다.

| 표 | 뜻 |
|---|---|
| `[ops]` | `listen`, `trusted_proxies`([API 서버에 연결하는 경로](#api-서버에-연결하는-경로)), `web`으로 시작하는 값([웹 화면](#웹-화면-선택)), `remote_admin`([앱에서 하는 관리](#앱에서-하는-관리)), `remote_rollback`·`rollback_depth`([되돌리기](#이전-배포본으로-되돌리기)), `expose_container_logs`([배포 기록](#배포-기록에-담기는-것)) |
| `[host]` | `name`(서버 이름), `disks`, `ups = "이름@localhost"`(NUT), `cert_host = "example.com"`(인증서 만료일을 볼 이름) |
| `[backups.<이름>]` | `dir`의 최신 파일이 기한 안에 만들어졌는지 봅니다. `pattern`은 기본이 전부, `max_age_hours`는 26입니다 |
| `[remote_stacks]` | 앱에서 스택을 추가하게 합니다 ([스택 추가·제외·재배포](#스택-추가제외재배포)) |
| `[deploy]` | `parallel`([언제 도나](#언제-도나)), `prune_images`(배포 뒤 이름 없는 이미지 정리, 기본 켜짐) |
| `[approval]`, `[notify]`, `[retention]`, `[limits]` | 승인 기한, [앱 밖 알림](#앱-밖-알림-선택), [기록 보관 기간](#배포-기록에-담기는-것), [개수 한도](#한도) |

고친 내용은 다음 주기에 자동으로 읽습니다. `[ops]`와 `[limits]`만 API 서버가 시작할 때 읽으므로, 바꿨으면 `sudo systemctl restart signet-ops`를 합니다. 문법이 틀리면 감시, 검증, 수집, 배포가 멈추니 저장한 뒤에 `sudo signet doctor`를 한 번 돌려 보세요.

### 6. 서명 키 등록

**커밋을 올리기 전에 키부터 등록하세요.** 이미 본 커밋은 나중에 키를 넣어도 다시 판정하지 않습니다. 순서가 바뀌었으면 새 커밋을 하나 올리면 됩니다(`git commit --allow-empty`도 됩니다).

앱을 쓴다면 앱에서 계정으로 로그인해 등록합니다([앱에서 하는 관리](#앱에서-하는-관리)). 앱 없이 하려면 커밋에 서명하는 PC의 **공개 키**를 서버에서 넣습니다.

```bash
sudo signet add-signer alice-pc ~/alice.pub        # 공개 키 파일
sudo signet add-signer alice-pc "ssh-ed25519 AAAA…"  # 또는 한 줄 그대로
```

이름은 기록에 서명한 사람으로 남습니다. 앱을 쓰지 않는 PC에서는 git의 SSH 서명을 직접 켭니다(`gpg.format ssh`, `user.signingkey`, `commit.gpgsign true`).

**WSL이나 개발 컨테이너 안에서 커밋한다면** 그곳의 git은 Windows의 git 설정과 앱을 쓰지 않습니다. Linux PC가 하나 더 있는 것처럼 그 안에서 키를 만들어 등록합니다([명령줄 도구](../signet-cli/README.md#2-커밋에-서명하기)). VS Code의 WSL 창에서 하는 커밋도 여기에 듭니다.

### 7. 확인

```bash
sudo systemctl start signet-watch && sleep 5
sudo cat /var/lib/signet/state/stacks/myapp.json
```

`tip`(마지막 커밋)과 `signature.status`가 보이면 된 것입니다.

| `signature.status` | 뜻 |
|---|---|
| `valid` | 허용된 키로 서명됐거나, 서버가 다시 계산해 확인한 [GitHub 병합](#github에서-병합하기)입니다 |
| `untrusted` | 등록되지 않은 키이거나, 이 스택에 허용되지 않은 서명자입니다. GitHub 웹에서 고친 커밋도 여기에 듭니다 |
| `none` | 서명이 없습니다 |

파일이 생기지 않으면 `journalctl -u signet-watch`를 보세요. "조회 실패"가 나오면 배포 키를 GitHub에 등록하지 않았거나, 키 파일의 이름이나 권한이 다르거나, `known_hosts`가 없는 경우입니다.

## 배포 켜기

관찰 모드에서 서명이 `valid`로 나오는 것을 확인한 다음에 하세요.

### 1. 배포 폴더 준비

`signet add-stack`으로 더한 스택은 폴더가 이미 있습니다. 직접 만든다면 로그인할 수 없는 계정을 소유자로 둡니다. signet은 그 소유자의 권한으로 파일을 씁니다.

```bash
sudo useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin signet-deploy   # signet init 을 했으면 이미 있습니다
sudo install -d -o signet-deploy -g signet-deploy -m 755 /srv/myapp
```

`.env`와 compose override 파일처럼 저장소에 올리지 않는 파일은 이 폴더에 직접 만들어 둡니다. 저장소에 같은 이름이 있어도 덮어쓰지 않습니다. 이런 파일이 없을 때 배포하지 않게 하려면 스택에 `require = [".env"]`를 적습니다.

정해진 절차를 쓰는 스택은 compose 파일의 `${이름}`이 `.env`에 없으면 배포하지 않고 그 이름을 알려 줍니다.

| 적는 법 | `.env`에 이름이 없으면 |
|---|---|
| `${DB_PASSWORD}` | 배포하지 않습니다. 비워도 되면 `.env`에 `DB_PASSWORD=`라고 적습니다 |
| `${LOG_LEVEL:-info}`, `${EXTRA:-}` | 기본값으로 배포합니다 |
| `${DB_PASSWORD:?비밀번호가 필요합니다}` | 배포하지 않습니다. `.env`에 `DB_PASSWORD=`로 비워 두어도 마찬가지입니다 |

`env_file`로만 읽는 이름은 compose가 알려 주지 않아 여기서 걸리지 않습니다. 저장소에 `.env.example`을 두면 `signet check`가 비교해 봅니다. 값에 `$`가 들어 있으면 `PW='ab$cd'`처럼 작은따옴표로 감싸세요. 그러지 않으면 compose가 `$cd`를 변수로 읽어 지웁니다.

### 2. 배포 절차 고르기

| 방식 | 스택 설정 | 어울리는 경우 |
|---|---|---|
| 정해진 절차 (권장) | `template = "compose"` | 저장소에 compose 파일이 있고 `docker compose up`으로 뜨는 프로젝트 |
| 서버 스크립트 | `template` 없음 | 호스트에서 직접 해야 하는 일이 있을 때 |

**정해진 절차**는 저장소 최상위에 `compose.yaml`(또는 `docker-compose.yml` 등 compose가 아는 이름)만 있으면 됩니다. 다른 이름이나 위치면 서버 `.env`의 `COMPOSE_FILE`에 적습니다. 무슨 일을 하는지는 [아래](#정해진-절차-compose)에 있습니다.

**서버 스크립트**는 `/etc/signet/deploy/<스택>.sh`에 root 소유로, 남이 쓸 수 없게 만듭니다.

```bash
sudo install -o root -g root -m 700 /dev/null /etc/signet/deploy/myapp.sh
sudoedit /etc/signet/deploy/myapp.sh
```

```bash
#!/bin/bash
set -euo pipefail
step() { echo "::step:: $1"; shift; ( set -euo pipefail; "$@" ); }

step "이미지 빌드"   docker compose build
step "컨테이너 교체" docker compose up -d
step "헬스체크"      curl -fsS --retry 10 --retry-delay 3 http://127.0.0.1:8080/healthz
```

- root로 실행되고, 현재 폴더는 배포 폴더입니다. 환경 변수로 `DEPLOY_DIR`, `SIGNET_STACK`, `SIGNET_COMMIT`을 받습니다.
- `::step:: 이름`을 출력한 줄이 단계의 경계가 되어 기록에 남습니다.
- 종료 코드가 0이 아니면 실패입니다. 제한 시간은 40분입니다.
- 타이머로 돌 때는 `/usr`, `/boot`, `/etc`가 읽기 전용이고 `/tmp`도 따로 씁니다. 손으로는 되는데 자동으로는 실패한다면 이것부터 의심해 보세요.

### 3. 손으로 한 번 배포

배포 폴더가 비어 있는 새 스택은 건너뛰어도 됩니다. 서명한 첫 커밋이 그대로 첫 배포가 됩니다.

이미 파일이 든 폴더라면 꼭 필요합니다. 자동 배포는 "새 커밋이 지금 배포본의 후속인가"를 보는데, 한 번도 배포한 적이 없으면 기준이 없기 때문입니다.

```bash
sudo python3 -I -B /usr/local/lib/signet/run.py deploy --stack myapp --force
```

`succeeded: <배포 번호>`가 나오면 그 커밋이 기준이 됩니다. 다른 방법으로 배포해 온 폴더라면 스택에 `deployed_git_dir`이나 `deployed_commit_file`을 적어 지금 배포본을 알려 줘도 됩니다.

`--force`는 서명, 이력, CI를 확인하지 않습니다. 서버에 들어온 root가 직접 판단할 때만 쓰세요.

### 4. `enforce`로 바꾸기

```toml
[stacks.myapp]
mode = "enforce"
ci_workflow = "ci.yml"     # 선택. 이 워크플로 통과를 기다립니다
```

이제 서명된 새 커밋이 올라오면 보통 2분 안에 배포가 시작됩니다. 서명 없는 커밋은 배포되지 않고 `deploy_rejected` 이벤트가 납니다.

전에 쓰던 배포 수단(GitHub Actions 러너 등)은 꼭 끄세요. 그 길이 열려 있으면 서명을 확인하는 뜻이 없어집니다.

## 보안 설정

`enforce`로 바꾸기 전에 한 번 읽어 두세요. 기본으로 조여 있고, 풀려면 서버 설정에 적어야 합니다. 무엇이 걸릴지는 `sudo signet check <스택>`으로 미리 볼 수 있습니다.

### 배포 폴더의 소유자

signet은 배포 폴더에서 `docker compose`를 root로 돌립니다. 그래서 그 폴더의 파일을 아무나 바꿀 수 없어야 합니다. 배포 전에 아래를 확인하고, 어긋나면 컨테이너를 건드리기 전에 `설정` 단계에서 멈춥니다.

- 배포 폴더의 소유자는 root이거나 **로그인할 수 없는 계정**(셸이 `nologin`이나 `false`)입니다.
- compose 파일, `.env`, override의 소유자는 root이거나 배포 폴더의 소유자입니다.
- 폴더와 이 파일들을 그룹이나 다른 계정이 쓸 수 없습니다.

```bash
sudo chown -R signet-deploy: /srv/myapp && sudo chmod 755 /srv/myapp    # 볼륨 데이터가 이 안에 있으면 그 폴더는 빼고 하세요
sudo chown root:root /srv/myapp/.env && sudo chmod 600 /srv/myapp/.env
```

앱에서 추가하는 스택의 폴더 소유자는 `[remote_stacks] deploy_user = "signet-deploy"`로 정합니다. 로그인 계정이 소유자여도 괜찮은 서버라면 스택에 `trust_deploy_owner = true`를 적습니다.

### compose 정책 검사

정해진 절차를 쓰는 스택은 빌드하기 전에 `정책 검사`를 거칩니다. 저장소의 파일과 서버의 override, `.env`를 합친 결과를 보고 호스트에 접근하는 설정을 막습니다. 서명한 커밋이라도 마찬가지입니다.

signet이 아는 항목만 받습니다. 모르는 항목은 조용히 넘기지 않고 걸리게 했습니다(`x-`로 시작하는 확장 항목은 괜찮습니다).

| 기본으로 막는 것 | 허용하는 곳 |
|---|---|
| 배포 폴더 밖의 호스트 경로: 마운트(`docker.sock` 등), `driver_opts`로 묶은 볼륨, `secrets`·`configs`·`env_file`·`label_file`, `include`·`extends`·`COMPOSE_FILE`이 읽는 파일, `build.ssh`의 키, `type=local` 빌드 캐시 | `binds` |
| 모든 주소나 공인 주소에 여는 포트. `127.0.0.1:8080:80`처럼 루프백·사설 주소를 적은 것은 받습니다. 호스트 포트를 적지 않은 포트(`"80"`)는 `"*"`로만 허용됩니다 | `ports` |
| `external`로 붙이는 외부 네트워크 | `networks` (실제 네트워크 이름) |
| `cap_add`, `devices`, `security_opt`(`no-new-privileges` 제외) | 같은 이름의 항목 |
| GPU(`gpus`, `deploy.resources`의 `devices`) | `gpus` (서비스 이름) |
| `privileged`, `cgroup_parent`, `runc`이 아닌 `runtime`, `use_api_socket`, `oom_kill_disable` 등 컨테이너의 격리를 푸는 것 | `privileged` (서비스 이름) |
| 호스트의 `network_mode`·`pid`·`ipc`·`uts` 등, 다른 컨테이너에 붙기, 로그를 다른 곳으로 보내는 설정 | `host` (서비스 이름) |
| 배포 폴더 밖의 빌드 컨텍스트와 Dockerfile, `include`·`extends`의 원격 주소, `provider` 서비스, 20개가 넘는 복제, 다른 프로젝트가 쓰는 프로젝트 이름, 쓰기로 마운트한 폴더 안을 다른 서비스가 다시 쓰는 것 | 허용하지 않습니다 |
| `local`이 아닌 볼륨 드라이버, `type`을 적은 볼륨(NFS 등), `bridge`·`overlay` 밖의 네트워크 드라이버, 사설 대역이 아닌 `ipam` | 허용하지 않습니다. 서버에서 직접 만들어 `external`로 붙이세요 |

```toml
[stacks.myapp.allow]
binds = ["/srv/myapp-data"]         # 이 경로와 그 아래
cap_add = ["NET_BIND_SERVICE"]
ports = [80, 443]                   # 모든 주소에 여는 포트
networks = ["proxy"]                # external 로 붙이는 네트워크
```

걸리면 배포가 `정책 검사`에서 멈춥니다. 서버에서 `sudo signet check myapp`을 실행하면 줄마다 고칠 방법이 나옵니다. 제안하는 포트는 그 서버에서 비어 있는 번호입니다.

```
  문제  compose 정책 (마지막 커밋 1a2b3c4): 2건
        db: 모든 주소에 여는 포트 5432
          바꾸기: 이 ports 줄을 지웁니다. 같은 compose 의 다른 서비스는 지금처럼 db:5432 주소로 접속합니다
          서버 안에서도 접속해야 하면 "5432:5432" → "127.0.0.1:5432:5432"
        web: 모든 주소에 여는 포트 8080
          바꾸기: "8080:80" → "127.0.0.1:3002:80"
          프록시가 연결할 주소: 127.0.0.1:3002 (프록시도 컨테이너면 ports 를 지우고 프록시의 네트워크에 붙입니다)
      compose 파일을 고칠 수 없을 때만 서버에서 허용합니다
        sudo signet allow myapp ports 5432 8080
```

compose 파일을 고쳐 다시 커밋하는 것이 먼저입니다. 고칠 수 없으면 마지막 명령으로 허용하고 앱에서 "재배포…"를 누릅니다.

- `/etc/localtime`과 `/etc/timezone`은 읽기 전용(`:ro`)이면 허용 없이 받습니다.
- 검사를 통과한 설정을 따로 적어 두고, 빌드부터 배포까지 그 사본만 씁니다. 검사한 뒤에 배포 폴더의 파일이 바뀌어도 올라가는 것은 검사한 설정입니다.
- compose 파일에서 쓸 수 있는 변수는 서버의 `.env`에 적은 것뿐입니다. `.env`는 심볼릭 링크가 아닌 보통 파일이어야 합니다.
- 앱에서 추가한 스택은 허용한 것 없이 시작합니다. 서버에서 `sudo signet allow`로 허용하면 `stacks.d/<이름>.allow`에 적힙니다. 앱에서는 허용할 수 없습니다.
- 서로 믿지 못하는 프로젝트는 서버를 나눠 올리세요.

### 실패한 배포는 되돌립니다

배포가 실패하면 반영했던 파일을 이전 배포본으로 되돌립니다. 첫 배포였다면 되돌릴 것이 없어 새 파일이 그대로 남고, 고쳐서 다시 올리면 그 폴더에서 이어 갑니다.

컨테이너까지 되돌리려면 스택에 `rollback = true`를 적습니다. 배포 전에 돌던 이미지를 보관해 두었다가 실패하면 그것으로 다시 올립니다. 마이그레이션이 이미 돈 뒤라면 옛 코드가 새 스키마 위에서 뜨게 되므로, 되돌릴 수 있는 마이그레이션만 쓰는 프로젝트에서 켜세요.

### 서명 키와 계정

- **앱으로 등록한 새 서명 키는 관리자의 승인을 기다립니다.** 이 서버의 첫 키만 예외입니다. 앱에서 [서명해 승인](#서명한-승인)하거나 서버에서 `sudo signet approve-signer <이름>`으로 승인합니다.
- **키를 빼려면** `sudo signet remove-signer <이름 또는 지문>`입니다. 뺀 키는 폐기 목록에 올라 다시 등록할 수 없습니다. 조회만 끊으려면 `sudo signet revoke-token <기기>`, 지금 상태는 `sudo signet list-signers`로 봅니다.
- **관리 계정은 만들자마자 OTP를 켜세요.** OTP를 켜야 관리 일을 할 수 있고, 켜지 않은 관리 계정은 `sudo signet doctor`가 알려 줍니다.
- **모든 커밋의 서명을 요구하려면** 스택에 `require_signed = "all"`을 적습니다. 기본은 마지막 커밋만 봅니다. 마지막 커밋에 서명한 사람이 그 안의 변경을 보증한다는 뜻입니다.

### 로그인 시도

틀린 시도는 10분 동안 주소당 5번, 계정당 20번까지입니다. 3번 쌓이면 `login_failed` 알림이 옵니다. 비밀번호는 맞았는데 OTP가 이어서 틀리면 `otp_failed`(긴급)로 알리고, 5번 이어지면 그 계정의 OTP 확인을 10분 잠급니다. 반복되면 잠그는 시간이 두 배씩 늘어 하루까지 갑니다.

이미 등록한 PC의 앱은 계정 단위 제한에 걸리지 않습니다. 남이 틀린 비밀번호를 계속 보내도 소유자는 로그인할 수 있습니다.

### API 서버에 연결하는 경로

API 서버 앞의 프록시가 컨테이너라면 그 주소를 `trusted_proxies`에 꼭 적으세요. 적지 않으면 모든 요청이 프록시 주소 하나로 세어져 시도 제한이 한꺼번에 걸립니다. systemd의 `IPAddressAllow`와 방화벽도 대역이 아니라 그 주소 하나로 좁힙니다. 프록시는 `X-Forwarded-For`를 받은 값에 덧붙이지 말고 접속한 주소로 덮어써야 합니다(Caddy는 기본이 그렇고, nginx는 `proxy_set_header X-Forwarded-For $remote_addr;`). API 서버는 IPv4로만 듣습니다.

```toml
[ops]
listen = "172.17.0.1:3300"
trusted_proxies = ["172.17.0.5"]    # 리버스 프록시 컨테이너의 고정 주소
```

### 배포 기록에 담기는 것

- 배포 폴더 `.env`의 값(8자 이상)과 같은 문자열은 배포 기록에서 `***`로 가립니다.
- 실패했을 때 붙이는 컨테이너 로그는 무엇이 찍혔을지 모르므로 `/var/lib/signet/deploy-private/<배포 번호>.log`(root만 읽음)에 따로 둡니다. 앱에서도 보고 싶으면 `[ops] expose_container_logs = true`를 적습니다.
- 배포 로그는 90일, 배포 기록은 1000건을 남깁니다. `[retention] deploy_logs_days`, `deploys_keep`으로 바꿉니다.

## 배포가 처리되는 과정

배포가 생각대로 되지 않을 때 여기를 보면 보통 이유가 나옵니다.

### 언제 도나

`signet-deploy.timer`가 앞의 실행이 끝나고 30초 뒤에 다시 돕니다. 기본으로는 스택을 차례로 하나씩 배포하므로, 한 스택의 배포가 길어지면 다른 스택은 그동안 기다립니다. 메모리에 여유가 있는 서버라면 함께 돌릴 수를 늘립니다.

```toml
[deploy]
parallel = 2        # 스택 2개까지 함께 배포합니다 (1~8, 기본 1)
```

한 스택은 항상 한 번에 하나만 배포됩니다. 서명, 이력, CI, 승인, 정책 검사도 스택마다 똑같이 합니다.

### 판정 순서

위에서 아래로 확인하고, 걸리는 곳에서 멈춥니다.

| 순서 | 보는 것 | 걸리면 |
|---|---|---|
| 1 | 스택이 `enforce`이고 [멈춰 두지](#일시정지와-재개) 않았는가 | 아무 일도 하지 않습니다 |
| 2 | 아직 결론을 내지 않은 새 커밋인가 | 아무 일도 하지 않습니다 |
| 3 | 배포 폴더, `require`의 파일, 배포 절차 파일이 있고 [소유자와 권한](#배포-폴더의-소유자)이 맞는가 | `failed` · `설정` |
| 4 | 마지막 커밋의 서명. 앞서 내린 판정을 믿지 않고 다시 확인합니다 | `rejected` · `서명` |
| 5 | 지금 배포본의 후속 커밋인가 | `rejected` · `이력` |
| 6 | `ci_workflow`가 통과했는가 | 기다리거나 `skipped` · `CI` |
| 7 | 승인을 받는 스택이면 승인됐는가 | 기다리거나 `skipped` · `승인` |

**한 커밋에는 결론을 한 번만 냅니다.** 실패하거나 거부된 커밋을 자동으로 다시 시도하지 않습니다. 새 커밋이 올라오면 그 커밋을 봅니다.

### CI 기다리기

`ci_workflow`를 적은 스택은 그 커밋의 push로 돈 워크플로 결과를 GitHub에 물어봅니다.

| CI 상태 | 처리 |
|---|---|
| 통과 | 배포합니다 |
| 실패 | `skipped` (`CI 실패`) |
| 도는 중 | 다시 묻습니다. 60분이 지나면 `skipped` (`CI 대기 시간 초과`) |
| 실행이 없음 | 15분이 지나면 `skipped` (`CI 실행 없음`) |
| 알 수 없음 (토큰 없음·만료) | 60분 동안 기다린 뒤 `skipped` (`CI 상태 확인 불가`) |

CI는 품질을 확인하는 용도입니다. 배포를 허용하는 것은 서명입니다.

### 정해진 절차 (compose)

커밋의 파일을 임시 폴더에 풀고(`체크아웃`), 배포 폴더에 반영한 뒤(`파일 동기화`), 아래를 차례로 합니다. 하나라도 실패하면 거기서 멈추고 [되돌립니다](#실패한-배포는-되돌립니다).

| 단계 | 하는 일 |
|---|---|
| `정책 검사` | compose 설정을 합쳐서 [허용된 것인지](#compose-정책-검사) 봅니다. compose 파일이 없으면 여기서 실패합니다 |
| `Compose 설정 확인` | 검사한 설정의 서비스 목록을 기록에 남깁니다 |
| `이미지 빌드` | `docker compose build` |
| `배포 전: <이름>` | 저장소의 `[deploy] before`. 새 이미지로 한 번 실행합니다. DB 마이그레이션을 넣는 자리입니다 |
| `컨테이너 교체·확인` | `docker compose up -d`를 하고, `healthcheck`가 있는 서비스가 `healthy`가 될 때까지 기다립니다(기본 180초) |
| `배포 후: <이름>` | 저장소의 `[deploy] after`. 올라온 컨테이너 안에서 실행합니다 |
| `이미지 정리` | 그 스택이 빌드하다 남긴 이름 없는 이미지를 지웁니다 |

저장소에 적은 단계는 **그 스택의 컨테이너 안에서만** 돕니다. 저장소에 든 스크립트를 서버에서 직접 실행하는 일은 없습니다.

### 파일이 반영되는 방식

배포 폴더에는 그 폴더 소유자의 권한으로, 내용이 다른 파일만 씁니다. 지우는 것은 **이전 배포본에 있었고 새 커밋에서 없어진 파일**뿐이라, 업로드된 파일처럼 배포 폴더에만 있는 데이터는 그대로 남습니다. `.env`, compose override 파일, `.git`, `.github`는 저장소에 있더라도 반영하지 않습니다.

폴더였던 경로가 새 커밋에서 파일로 바뀌었는데 그 폴더에 저장소에 없는 데이터가 있으면, 지우지 않고 `파일 동기화`에서 실패합니다. 데이터를 옮긴 뒤 다시 배포하세요.

### 결과와 기록

| 결과 | 뜻 |
|---|---|
| `succeeded` | 모든 단계를 통과했습니다 |
| `failed` | 단계 하나가 실패했습니다. 긴급 알림이 갑니다 |
| `rejected` | 서명이나 이력 조건에 걸렸습니다. 파일에는 손대지 않았습니다. 긴급 알림이 갑니다 |
| `skipped` | CI가 통과하지 못했거나, 승인이 거부됐거나 기한을 넘겼습니다 |

배포 로그는 `/var/lib/signet/state/deploy-logs/<배포 번호>.log`에 남습니다(하나에 16MB까지). 앱과 웹 화면에서는 끝부분 60KB를 봅니다.

### 실패했을 때

- 코드 문제였으면 고친 커밋을 서명해서 올립니다.
- 서버 쪽 문제(빠진 `.env`, 디스크 부족 등)였으면 고친 뒤 앱에서 "재배포…"를 누릅니다. 실패하거나 건너뛴 마지막 커밋을 서명 확인부터 다시 시도합니다.
- 배포 도중에 서버가 꺼졌다면 그 배포를 실패(`중단`)로 기록하고 알립니다. 자동으로 다시 돌리지는 않으니 재배포를 누르세요.
- 배포는 성공했는데 서비스가 이상하다면 [이전 배포본으로 되돌립니다](#이전-배포본으로-되돌리기).

## 프로젝트 저장소에서 일하는 방식

### 저장소가 갖출 것

- 저장소 최상위에 compose 파일을 둡니다.
- 서버마다 다른 값은 compose 파일에 변수로 적고, 값은 서버 배포 폴더의 `.env`에 둡니다.
- "떴다"고 말할 수 있는 조건을 compose의 `healthcheck`에 적습니다. 헬스체크가 없는 서비스는 실행만 되면 통과합니다.
- 배포 전후에 돌릴 단계가 있으면 [signet.config.toml](#저장소의-signetconfigtoml)에 적습니다.

[docs/examples/shop/](../docs/examples/shop/)에 이 모양을 갖춘 틀이 있습니다.

### 저장소에 다 들어 있어야 합니다

서버는 그 저장소 하나만 받습니다. 서브모듈은 빈 폴더가 되고 Git LFS 파일은 짧은 안내 텍스트가 되므로, 그런 것이 있으면 파일을 반영하기 전에 `failed`(`체크아웃`)로 멈춥니다. 돌던 컨테이너는 그대로입니다.

| 있는 것 | 이렇게 |
|---|---|
| 배포에 필요한 서브모듈 | 파일을 저장소에 직접 넣거나, 패키지 관리자나 이미지로 받게 합니다 |
| 배포에 필요한 LFS 파일 | 저장소에 직접 넣거나, 빌드할 때 받게 하거나, 서버의 폴더에 두고 마운트합니다 |
| 배포에 필요 없는 것 | `.gitattributes`에 `경로 export-ignore`라고 적습니다. 배포 폴더에 놓이지 않습니다. 적기 전에 이미 배포된 파일은 지우지 않으니 서버에서 직접 지웁니다 |

### 이미지를 CI에서 만들 때

서버에서 빌드하지 않고, CI가 레지스트리(GHCR 등)에 올린 이미지를 받아 쓸 수도 있습니다. 세 가지를 맞춥니다.

```yaml
services:
  web:
    image: ghcr.io/octocat/myapp:latest
    pull_policy: always        # 없으면 서버에 있는 옛 이미지로 뜨고도 배포가 성공합니다
```

1. **`pull_policy: always`를 적습니다.** 태그를 `latest`로 두고 이것을 빠뜨리면 `signet check`와 배포 로그가 알려 줍니다. 데이터베이스 같은 이미지는 `postgres:17`처럼 태그를 고정하세요.
2. **스택에 `ci_workflow`를 적습니다.** 그러지 않으면 CI가 이미지를 올리기 전에 배포가 시작될 수 있습니다. 이미지를 올리는 일까지 그 워크플로 안에 있어야 합니다.
3. **비공개 이미지면 signet이 쓰는 자리에 로그인해 둡니다.** root나 내 계정으로 한 `docker login`은 배포에 쓰이지 않습니다. 비밀번호를 물으면 읽기 권한만 있는 토큰을 붙여 넣습니다(GHCR은 `read:packages`).

   ```bash
   sudo env HOME=/var/lib/signet/deploy-home docker login ghcr.io -u octocat
   ```

서명이 보증하는 것은 커밋입니다. 레지스트리에 올라간 이미지의 내용은 보증하지 않으므로, 레지스트리나 CI를 빼앗은 사람은 다음 배포에 자기 이미지를 끼울 수 있습니다. 그것까지 막으려면 서버에서 빌드하거나(`build:`) 이미지를 다이제스트(`@sha256:…`)로 적어 그 커밋에 서명하세요.

### 브랜치 끝은 서명한 커밋으로

감시하는 브랜치에 마지막으로 올라가는 커밋은 등록된 키로 서명한 것이어야 합니다. PR은 GitHub의 병합 버튼으로 합치거나 로컬에서 병합해 올립니다.

```bash
git switch main && git pull --ff-only
git merge --no-ff feature        # 병합 커밋이 내 키로 서명됩니다
git push origin main
```

거부된 뒤에는 서명한 커밋을 하나 더 올립니다. 내용을 바꿀 것이 없으면 빈 커밋(`git commit --allow-empty`)이어도 됩니다.

### GitHub에서 병합하기

GitHub의 "Create a merge commit"으로 만든 병합 커밋도 받습니다. 이 커밋은 GitHub의 키로 서명돼 있지만, 서버가 병합을 직접 다시 계산해서 확인합니다.

- 부모 둘이 모두 믿을 수 있는 커밋이어야 합니다. 허용된 키로 서명했거나, 이미 배포된 내용이거나, 같은 규칙으로 받을 수 있는 병합 커밋입니다. 둘 중 하나는 서명된 것이어야 합니다.
- 두 부모를 다시 합친 결과가 그 커밋의 내용과 똑같아야 합니다. 충돌을 손으로 풀었거나 다른 변경을 섞은 병합은 받지 않습니다.

"Update branch" 버튼이 만든 병합도 같은 규칙으로 받습니다. squash와 rebase 병합은 새 커밋을 만들어 다시 계산할 수 없으므로 받지 않습니다. GitHub 저장소 설정에서 "Allow merge commits"만 켜 두면 헷갈릴 일이 없습니다. 서버의 git은 2.38 이상이어야 합니다.

**Dependabot처럼 봇이 올린 PR**은 봇의 커밋에 내 서명이 없어 병합 버튼으로 합치면 거부됩니다. 내용을 보고 로컬에서 병합하면 병합 커밋이 내 키로 서명됩니다. 등록하지 않은 사람의 PR도 같습니다.

```bash
git fetch origin && git switch main && git pull --ff-only
git merge --no-ff origin/dependabot/npm_and_yarn/vite-7.1.0
git push origin main
```

병합으로 받은 커밋은 앱에 "GitHub 병합"으로 표시되고 주의 알림으로 뜹니다. 병합한 배포만 한 번 더 확인하고 싶으면 `approval = "merges"`로 [승인](#관리자의-승인을-받도록-하기-선택)을 받게 하고, 아예 받지 않으려면 `accept_merges = false`를 적습니다.

### 이력을 다시 썼을 때

강제 푸시(rebase, amend 등)로 이력을 바꾸면 `강제 푸시 감지`(긴급) 알림이 오고, 새 마지막 커밋은 배포본의 후속이 아니라서 `rejected` · `이력`으로 거부됩니다.

내가 한 것이 맞다면 앱의 스택 화면에서 "이력 이어 받기…"를 누릅니다. 이 PC의 서명 키로 승인하면 다음 주기에 그 커밋이 배포되고 새 기준이 됩니다. 서명, CI, 배포 승인은 평소처럼 봅니다. `deployer` 이상이 할 수 있고, 승인은 그 커밋 하나에 24시간 동안만 쓰입니다.

내가 한 것이 아니라면 이어 받지 말고 저장소부터 살펴보세요. 누군가 옛 버전으로 되돌려 놓으려 한 것일 수 있습니다.

앱을 쓸 수 없으면 서버에서 [손으로 한 번 배포](#3-손으로-한-번-배포)합니다.

### 브랜치 여러 개

한 저장소의 `main`과 `dev`를 다른 폴더에 올리려면 스택을 둘 적습니다. 배포 전후 단계가 브랜치마다 다르면 `signet.config.toml`의 `[branch.<브랜치>.deploy]`에 다른 항목만 다시 적습니다.

## 저장소의 signet.config.toml

정해진 배포 절차 사이에 끼울 단계를 적는 파일입니다. 프로젝트 저장소 최상위에 두고, 없어도 됩니다. **서명한 커밋에 든 값만** 적용됩니다.

```toml
[deploy]                    # 정해진 절차에 끼울 단계
before = [ { service = "api", run = "node dist/migrate.js", name = "마이그레이션" } ]
after  = [ { service = "api", run = "node dist/warm.js" } ]
optional = ["mailer"]       # 끝나도 되는 서비스. 준비 대기에서 뺍니다
wait_timeout = 180          # 컨테이너가 준비되기를 기다리는 한도(초, 30~900)

[branch.dev.deploy]         # 브랜치마다 다르면 그 항목만 다시 적습니다
after = []
```

- `service`는 compose 파일에 있는 서비스여야 합니다.
- `run`은 셸을 거치지 않습니다. 셸이 필요하면 `run = ["sh", "-c", "…"]`처럼 목록으로 적습니다.
- `before`와 `after`는 각각 8개까지입니다.
- 형식이 틀리면 파일을 반영하기 전에 `failed`(`프로젝트 설정`)로 끝납니다.

전체 규칙은 [명세 6.7](../docs/ops-api-spec.md)에 있습니다.

## 주소 열기 (리버스 프록시)

도메인, HTTPS 인증서, 경로 규칙은 서버의 리버스 프록시(Caddy, nginx, Traefik 등)가 맡습니다. signet은 프록시 설정을 읽거나 쓰지 않습니다. 어느 주소를 누구에게 열지는 저장소의 커밋이 아니라 서버 관리자가 정하는 일이라고 봤고, 덕분에 프록시가 멈춰 있어도 배포는 그대로 돕니다.

### 프로젝트를 프록시에 붙이는 방법

프록시가 docker 컨테이너라면 주소를 열 서비스를 프록시와 같은 네트워크에 붙입니다. 네트워크 이름은 서버마다 다르므로 변수로 적고, 값은 서버의 `.env`에 둡니다.

```yaml
# 저장소의 compose.yaml
services:
  web:
    build: .
    healthcheck:
      test: ["CMD", "wget", "-qO-", "http://127.0.0.1:8080/healthz"]
      interval: 10s
      retries: 6
    networks:
      default:
      edge:
        aliases: ["${COMPOSE_PROJECT_NAME}-web"]    # 프록시가 부를 이름. 스택마다 달라야 합니다

networks:
  edge:
    name: ${EDGE_NETWORK}
    external: true
```

```bash
# 서버의 /srv/blog/.env
COMPOSE_PROJECT_NAME=blog
EDGE_NETWORK=edge-net
```

외부 네트워크는 서버가 허용해야 [정책 검사](#compose-정책-검사)를 지납니다. 실제 네트워크 이름을 적습니다. 스택을 추가할 때 `--proxy-network edge-net`을 붙이거나, 이미 추가했으면 이렇게 합니다.

```bash
sudo signet allow blog networks edge-net
```

그다음 프록시 설정에 블록을 더하고 다시 읽게 합니다. Caddy라면 이렇습니다.

```
blog.example.com {
	reverse_proxy blog-web:8080
}
```

```bash
docker exec <caddy 컨테이너> caddy validate --config /etc/caddy/Caddyfile   # 먼저 검사
docker exec <caddy 컨테이너> caddy reload   --config /etc/caddy/Caddyfile
```

프록시를 호스트에 직접 설치했다면 서비스의 포트를 `127.0.0.1:<포트>`로 내어 놓고 그 주소로 넘기면 됩니다. DNS 레코드도 직접 추가합니다.

배포의 성공은 컨테이너의 헬스체크로 판정합니다. 주소가 밖에서 열리는지는 따로 확인하세요. 인증서 만료일은 `[host] cert_host`를 적으면 signet이 같이 봅니다.

### 프록시 설정도 서명한 커밋으로 바꾸고 싶다면

프록시 설정을 저장소 하나에 두고 그 저장소를 스택으로 등록하면 됩니다. 설정만 바뀐 커밋은 컨테이너를 다시 만들지 않으므로, 다시 읽히는 단계를 적어 둡니다.

```toml
# 프록시 저장소의 signet.config.toml
[deploy]
before = [ { service = "caddy", run = "caddy validate --config /etc/caddy/Caddyfile", name = "설정 검사" } ]
after  = [ { service = "caddy", run = "caddy reload --config /etc/caddy/Caddyfile", name = "다시 읽기" } ]
```

설정 검사에서 실패하면 배포가 멈추고, 도는 프록시는 옛 설정 그대로입니다.

## GitHub 토큰

저장소 내용은 배포 키로 받습니다. 토큰(fine-grained PAT)은 GitHub API를 읽는 데만 쓰고, 아래 기능을 쓸 때만 필요합니다.

| 기능 | 필요한 권한 |
|---|---|
| 스택의 `ci_workflow` | **Actions: Read-only** |
| 앱의 저장소 목록과 스택 추가 | Metadata: Read-only (자동으로 붙습니다) |
| 앱에서 브랜치 고르기 | **Contents: Read-only** |

### 발급

1. GitHub의 **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**으로 들어갑니다.
2. 알아볼 이름을 적고 만료일을 정합니다. **Resource owner**는 저장소를 가진 계정입니다.
3. **Only select repositories**를 고르고, 배포할 저장소만 고릅니다.
4. **Repository permissions**에서 위 표의 권한만 **Read-only**로 줍니다. 쓰기 권한은 하나도 주지 않습니다.
5. **Generate token**을 누르고 나온 값(`github_pat_…`)을 복사합니다. 이 화면을 벗어나면 다시 볼 수 없습니다.

### 두는 곳

```bash
sudo install -o root -g root -m 600 /dev/null /etc/signet/gh-token
sudoedit /etc/signet/gh-token          # 토큰 한 줄을 붙여 넣고 저장합니다
sudo systemctl start signet-collect
cat /etc/signet/gh-owner               # 첫 줄에 토큰 소유자의 GitHub 아이디가 나오면 정상입니다
```

`echo <토큰> > …`처럼 명령줄에 직접 적지 마세요. 셸 기록에 남습니다. 관리 계정은 앱의 관리 화면(GitHub 탭)에서도 토큰을 바꿀 수 있습니다.

### 바꾸거나 만료됐을 때

- 같은 소유자의 새 토큰은 덮어쓰기만 하면 됩니다. GitHub이 토큰을 거부하면 `GitHub 토큰 거부됨` 알림이 오고, 새 토큰이 유효하면 `GitHub 토큰 정상`이 옵니다. 6시간에 한 번씩 물어봅니다.
- **소유자가 다른 토큰으로 바꾸면** 새 소유자를 바로 믿지 않고 `GitHub 토큰 소유자 바뀜`(긴급)을 냅니다. 의도한 것이면 앱에서 서명해 소유자로 더하거나, 서버에서 `sudo truncate -s 0 /etc/signet/gh-owner`로 그 파일을 비웁니다. 파일을 지우지는 마세요.
- 쓰기 권한이 섞인 토큰이면 `GitHub 토큰 권한 과다` 알림이 오고, 앱의 GitHub 탭에 무엇이 과한지 나옵니다. 읽기 권한만 있는 토큰으로 바꾸세요. classic 토큰(`ghp_…`)은 읽기 전용으로 만들 수 없어 항상 과다로 표시됩니다.

## API 서버 열기

API 서버는 서버 상태와 배포 기록을 HTTP로 내보냅니다. 기본으로 `127.0.0.1:3300`에서만 듣고, 주소는 `/ops/v1/…`입니다.

### 1. 조회 토큰

앱으로 등록한 기기는 토큰을 알아서 받습니다. 다른 프로그램에서 조회하려면 직접 만듭니다. GitHub 토큰과는 다른 것입니다.

```bash
cd /opt/signet/signet-server
sudo ./token.sh add my-pc              # sgt_… 가 한 번만 출력됩니다. 서버에는 해시만 남습니다
sudo ./token.sh list
sudo ./token.sh revoke my-pc

curl -H "Authorization: Bearer <토큰>" http://127.0.0.1:3300/ops/v1/status
```

### 2. 밖에서 보게 하기

리버스 프록시(HTTPS)에서 `/ops/*`를 API 서버로 넘깁니다. Caddy라면 이렇게 씁니다.

```
@ops path /ops/*
handle @ops {
	reverse_proxy 127.0.0.1:3300
}
```

필요한 경로만 넘기고 나머지는 프록시에서 끊어 두면 더 좋습니다. 어느 기능에 어느 경로가 필요한지는 `sudo signet init`이 보여 줍니다. 조회만 쓸 거라면 `GET`과 `HEAD`만 넘겨도 됩니다.

프록시가 컨테이너 안에 있으면 `127.0.0.1`로는 붙을 수 없습니다. API 서버가 그 docker 네트워크의 게이트웨이 주소에서 듣게 하고, 프록시 컨테이너의 주소를 허용합니다. `sudo signet init`이 값을 찾아 맞춰 주고, 손으로 한다면 [API 서버에 연결하는 경로](#api-서버에-연결하는-경로)의 `[ops]` 설정과 아래 파일을 적습니다.

```ini
# /etc/systemd/system/signet-ops.service.d/local.conf
[Service]
IPAddressAllow=172.17.0.5
```

```bash
sudo systemctl daemon-reload && sudo systemctl restart signet-ops
curl -H "Authorization: Bearer <토큰>" https://example.com/ops/v1/status
```

응답 형식은 [명세](../docs/ops-api-spec.md)에, 예시는 [docs/examples](../docs/examples/)에 있습니다.

## 계정과 원격 요청 (선택)

[앱](../signet-client/README.md)에서 서명 키를 등록하거나 스택을 다루려면 요청한 사람이 누구인지 확인할 **계정**이 있어야 합니다. 계정은 signet이 직접 가지고 있어서 다른 로그인 서비스가 필요 없습니다.

계정이 없어도 배포는 똑같이 됩니다. 그때 API 서버는 조회만 받고, 앱은 서명 도구로만 쓰게 됩니다.

### signet에 계정 만들기

첫 관리 계정은 `sudo signet init`이 만들어 줍니다. 그 뒤로는 앱의 관리 화면이나 아래 명령으로 만듭니다.

```sh
sudo signet add-account alice --role deployer   # 비밀번호를 두 번 묻습니다 (10자 이상)
sudo signet set-otp alice                       # 인증 앱에 넣을 키를 보여 주고, 6자리 코드를 확인한 뒤 저장합니다
sudo signet list-accounts
```

| 명령 | 하는 일 |
|---|---|
| `add-account <이름> [--role <역할>]` | 계정을 만듭니다. 이름은 소문자로 시작하고 소문자, 숫자, `._-`로 32자까지입니다. 역할을 적지 않으면 `admin`입니다 |
| `set-role <이름> <역할>` | 역할을 바꿉니다 |
| `set-repos <이름> <저장소…>` 또는 `--all` | [보이는 저장소](#계정별-저장소-범위)를 정합니다 |
| `passwd <이름>` | 비밀번호를 바꿉니다 |
| `set-otp <이름>`, `clear-otp <이름>` | OTP를 켜거나(다시 실행하면 새 키로 바뀝니다) 끕니다 |
| `remove-account <이름>` | 계정과, 그 계정으로 등록한 기기의 조회 토큰을 지웁니다 |

비밀번호나 OTP를 바꾸면 그 계정이 전에 로그인한 세션은 모두 끝납니다. 역할을 바꾸면 로그인해 있던 세션에도 바로 반영됩니다. 기기의 조회 토큰은 그대로이므로, 잃어버린 PC는 토큰과 서명 키를 따로 폐기하세요.

### 계정 역할

혼자 쓰는 서버라면 건드릴 것이 없습니다.

| 역할 | 할 수 있는 것 |
|---|---|
| `viewer` | 웹 화면에서 보기, 자기 비밀번호와 OTP |
| `deployer` | 위에 더해 서명 키 등록 요청, 재배포, 일시정지·재개, 이력 이어 받기, 승인자로 적힌 스택의 승인 |
| `admin` | 위에 더해 스택 추가·제외, 되돌리기, 서명 키 승인과 제거, 계정, GitHub 토큰, 서버 설정, 승인자를 적지 않은 스택의 승인 |

관리 계정은 OTP가 필수입니다. 켜기 전에는 앱에 로그인해도 자기 OTP를 켜고 비밀번호를 바꾸는 것만 됩니다. 다른 역할에게 OTP는 선택이고, 서버 설정에서 모두에게 요구할 수 있습니다.

`viewer`는 서명 키를 등록하지 못하므로 앱의 조회 토큰도 받지 못합니다. 웹 화면으로 보게 하거나 `token.sh`로 토큰을 따로 만들어 주세요.

### 서명 키 등록

앱에서 계정으로 로그인해 이 PC의 공개 키를 보냅니다. 허용된 키도, 기다리는 키도, 폐기한 키도 없는 서버에 `admin`이 보낸 첫 키는 바로 들어가고, 그 뒤의 키는 승인을 기다립니다. 승인에 서명할 키가 처음에는 없기 때문입니다. 키를 전부 잃었다면 서버에서 `sudo signet add-signer`로 넣습니다.

`add-signer`로 넣은 PC는 앱에서 같은 이름과 키로 등록하면 그 키로 서명해서 조회 토큰만 받습니다.

### 스택 추가·제외·재배포

`projects.toml`에 배포 폴더들의 상위 폴더를 적으면 앱에서 스택을 추가하고 제외할 수 있습니다. [GitHub 토큰](#github-토큰)이 필요합니다.

```toml
[remote_stacks]
deploy_root = "/srv"
deploy_user = "signet-deploy"     # 새 배포 폴더의 소유자
```

**추가.** 토큰 소유자의 저장소를 고를 수 있습니다. 조직의 저장소도 받으려면 `owners = ["my-org"]`를 적거나 앱에서 서명해 더합니다. 배포 폴더는 `<deploy_root>/<이름>`이고, 모드는 `enforce`, 절차는 `compose`입니다. 서버가 만든 배포 키를 앱이 보여 주니, GitHub에 등록하면 첫 배포가 시작됩니다. `.env`가 필요한 프로젝트는 그 폴더에 미리 만들어 둡니다.

**제외.** 자동 배포를 멈추고, 무엇을 정리할지 고릅니다.

| 선택 | 하는 일 |
|---|---|
| 둘 다 끔 | 자동 배포만 멈춥니다 |
| 컨테이너도 내리기 (앱의 기본) | 그 스택의 컨테이너와 네트워크를 내립니다. 볼륨과 폴더는 남습니다. 같은 이름·저장소·브랜치로 다시 등록하면 컨테이너가 다시 올라옵니다 |
| 배포 폴더도 지우기 | 배포 폴더를 통째로 지웁니다. **`.env`와 폴더 안의 데이터도 같이 지워지고 되돌릴 수 없습니다.** 이름 붙은 볼륨은 남습니다 |

결과는 `stack_cleaned` 알림으로 옵니다. 실패하면 `stack_cleanup_failed`가 오고, 서버에서 `sudo signet remove-stack <이름> --down`이나 `--purge`로 이어서 합니다. 더 쓰지 않을 저장소면 GitHub에 등록한 배포 키도 지우세요.

앱에서 제외할 수 있는 것은 앱에서 추가한 스택입니다. 서버에서 적은 스택까지 다루려면 `[remote_stacks] manage_all = true`를 적습니다.

**재배포.** 실패하거나 건너뛴 마지막 커밋을 다시 시도하게 합니다. `[remote_stacks]`를 적지 않아도 됩니다.

### 한도

여럿이 쓰는 서버에서 부족하면 바꿉니다. 1에서 256 사이의 값입니다.

```toml
[limits]
signers = 8            # 허용 키
pending_signers = 8    # 승인을 기다리는 키
accounts = 16          # 계정
remote_stacks = 16     # 앱에서 추가한 스택
sessions = 8           # 앱의 로그인 세션
web_sessions = 16      # 웹 화면의 세션
```

## 앱에서 하는 관리

서버에 들어가지 않고 앱에서 할 수 있는 일입니다. 처음에는 이 순서로 합니다.

1. 서버에서 `sudo signet init`으로 첫 관리 계정을 만듭니다.
2. 앱에서 그 계정으로 로그인해 OTP를 켭니다.
3. 앱에서 이 PC의 서명 키를 등록합니다.
4. 계정, GitHub 토큰, 스택, 설정을 앱에서 이어서 합니다.

`.env` 같은 서버 전용 파일, `[allow]` 허용, 리버스 프록시는 서버에서 직접 합니다.

앱의 요청은 API 서버가 받아 두고, root 프로세스가 계정과 역할을 다시 확인한 뒤 반영합니다. 결과는 알림으로 옵니다. 마지막 관리 계정은 앱에서 지우거나 역할을 내릴 수 없습니다. 앱에서 관리하지 않으려면 `[ops] remote_admin = false`를 적습니다. 자기 비밀번호와 OTP는 그래도 바꿀 수 있습니다.

### 서명한 승인

믿는 범위를 넓히거나 되돌리기 어려운 일은 로그인만으로 되지 않습니다. **이미 허용된 서명 키로 서명한 승인**이 붙어야 합니다. 앱이 무엇을 승인하는지 보여 주고 키 암호를 묻습니다.

| 일 | 왜 |
|---|---|
| 대기 중인 서명 키 승인 | 그 키로 서명한 커밋이 배포됩니다 |
| 계정 만들기, `admin`으로 올리기 | 새 사람이 요청을 보낼 수 있게 됩니다 |
| 다른 관리 계정이나 승인자의 비밀번호 재설정, OTP 끄기 | 그 사람으로 로그인할 수 있게 됩니다 |
| 저장소 소유자 추가 | 그 소유자의 저장소를 스택으로 넣을 수 있게 됩니다 |
| 스택 추가, 스택 제외 | 서비스가 올라가거나 내려갑니다. 무엇을 정리할지도 승인에 들어갑니다 |
| 이력 이어 받기 | 배포본에서 이어지지 않는 커밋이 새 기준이 됩니다 |
| OTP 필수 끄기 | 로그인 문턱이 낮아집니다 |
| 허용된 키로 조회 토큰 다시 받기 | 그 키를 가졌다는 증명입니다 |

서명은 root 프로세스가 확인합니다. 승인 하나는 서버 하나, 일 하나, 대상 하나에만 유효하고 한 번만 쓸 수 있습니다. API 서버나 비밀번호, OTP가 뚫려도 서명 키가 없으면 이 일들은 되지 않습니다.

### 역할별 알림

알림은 그것을 받고 할 수 있는 일이 있는 역할에 갑니다. 앱과 웹 화면이 같습니다.

| 알림 | 조회 | 배포 | 관리 |
|---|---|---|---|
| 배포(병합 확인, 시작, 성공, 실패, 거부, 건너뜀, 되돌림, 강제 푸시 감지) | ○ | ○ | ○ |
| 배포 조작(일시정지, 재개, 승인 대기·승인·거부, 요청 거부, 이력 이어 받음) | ○ | ○ | ○ |
| 스택 추가·제외와 정리 결과, 컨테이너 비정상·정상화, 새 커밋을 받지 못함 | ○ | ○ | ○ |
| 서명 키 등록·제거, 이력 이어 받기 요청 | | ○ | ○ |
| 서명 키 승인 대기, 조회 토큰 | | | ○ |
| 서버(인증서 만료, 재부팅 필요, UPS, 백업, 일일 요약) | | | ○ |
| 계정, 로그인 실패, 설정, GitHub 토큰, 저장소 소유자, 앱 밖 알림의 실패 | | | ○ |

- 내 계정의 일(비밀번호·OTP·역할 변경, 로그인 실패, 내가 보낸 요청의 거부)은 역할과 상관없이 나에게 옵니다.
- 배포 승인 대기는 승인할 수 있는 사람에게 주의로, 나머지에게는 정보로 갑니다.
- 요청한 주소(IP)는 `admin`에게만 보입니다.

### 계정별 저장소 범위

계정마다 보이는 저장소를 정할 수 있습니다. 범위를 정한 계정에는 그 저장소의 스택과 배포 기록, 알림만 보이고, 다른 스택에는 요청도 보내지 못합니다. `admin`은 항상 전부 봅니다.

```bash
sudo signet set-repos alice octocat/shop octocat/blog   # 이 둘만
sudo signet set-repos alice --all                       # 전부(기본)
```

## 배포 다루기 (선택)

스택마다 배포에 조건을 더하거나, 배포를 멈추고 되돌리는 기능입니다. 서버 명령으로는 계정 없이도 쓸 수 있습니다.

### 스택별 서명자

허용 키가 여럿인 서버에서, 스택마다 배포를 일으킬 수 있는 사람을 좁힙니다. 이름은 `sudo signet list-signers`가 보여 주는 것입니다.

```toml
# /etc/signet/stacks.d/shop.toml
repo = "octocat/shop"
signers = ["alice"]
```

다른 사람이 서명한 커밋은 `이 스택에 허용되지 않은 서명자`로 거부됩니다. 앱에서 추가한 스택 전체에 적용할 값은 `[remote_stacks] signers`에 적습니다.

### 일시정지와 재개

점검하는 동안 한 스택의 배포만 멈춥니다. 감시와 서명 판정, 알림은 계속 돌고, 서버를 다시 켜도 멈춘 상태가 유지됩니다.

```bash
sudo signet pause-stack shop "DB 점검"
sudo signet resume-stack shop
```

재개하면 그때의 마지막 커밋 하나를 평소 순서대로 판정해서 배포합니다. 앱에서도 할 수 있고, 누가 왜 멈췄는지 남습니다.

### 관리자의 승인을 받도록 하기 (선택)

스택에 적으면 서명과 CI를 통과한 커밋도 승인자가 눌러 줘야 배포됩니다. 누가 올리기로 했는지가 배포 기록에 남습니다.

```toml
# /etc/signet/stacks.d/shop.toml
approval = "required"      # "merges" 면 GitHub 병합으로 받은 배포만 승인을 받습니다
approvers = ["alice"]      # 승인할 계정(deployer 이상). 적지 않으면 admin 계정 누구나
```

- 앱에서 승인하거나 거부합니다. 서버에서는 `sudo signet list-approvals`로 보고 `approve-deploy <스택>`, `reject-deploy <스택>`을 씁니다.
- 승인은 커밋 하나에 대한 것입니다. 기다리는 동안 새 커밋이 올라오면 그 커밋을 새로 승인받습니다.
- 72시간 안에 승인이 없으면 건너뜁니다(`[approval] timeout_hours`). 건너뛰거나 거부된 커밋은 재배포로 다시 열 수 있습니다.
- 앱에서 추가한 스택 전체에 적용하려면 `[remote_stacks]`에 `approval`과 `approvers`를 적습니다.

### 이전 배포본으로 되돌리기

배포는 성공했는데 서비스가 이상할 때 씁니다.

```bash
sudo signet rollback-stack shop            # 되돌릴 수 있는 배포본의 목록
sudo signet rollback-stack shop 9f2c1ab    # 그 커밋으로 (앞 7자 이상)
```

- 그 스택에서 성공한 적이 있는 최근 배포본 5개 가운데서 고릅니다(`[ops] rollback_depth`).
- 서명을 지금 기준으로 다시 확인합니다. 그 뒤에 폐기한 키로 서명한 커밋으로는 되돌리지 못합니다.
- 되돌린 스택은 같이 일시정지합니다. 고친 커밋을 올린 뒤 `resume-stack`으로 재개하면 마지막 커밋이 배포됩니다.
- 앱에서도 하게 하려면 `[ops] remote_rollback = true`를 적습니다. `admin`만 할 수 있습니다.

목록에 없는 커밋으로 가야 하면 손으로 배포합니다. 서명, 이력, CI를 보지 않으니 서버 관리자가 직접 판단할 때만 쓰세요. `--pause`를 빼면 다음 주기에 마지막 커밋이 다시 올라갑니다.

```bash
sudo python3 -I -B /usr/local/lib/signet/run.py deploy --stack myapp --force --commit <40자 커밋 번호> --pause
```

## 웹 화면 (선택)

브라우저에서 스택 상태, 배포 기록과 로그, 알림, 서명 키를 보는 화면입니다. 보기 전용이라 요청과 관리는 앱에서 합니다.

![웹 화면의 개요: 스택별 상태와 서버 상태](../docs/images/web-overview.png)

```toml
[ops]
web = true
# web_session_minutes = 60     # 로그인이 이어지는 시간. 5~720
# web_require_otp = true       # OTP 필수(웹과 앱 모두). 앱에서 고른 값이 있으면 그것을 먼저 봅니다
# web_keep_sessions = false    # API 서버를 다시 시작하면 웹 로그인을 전부 끊습니다. 기본은 이어 줍니다
```

`sudo systemctl restart signet-ops` 뒤에 `https://<도메인>/ops/ui/`로 엽니다. HTTPS에서만 됩니다.

- OTP가 필요한 계정(모든 관리 계정, OTP 필수인 서버의 계정)이 아직 OTP를 켜지 않았으면, 로그인해도 앱에서 OTP를 켜라는 안내만 나옵니다.
- 로그인할 때 "이 브라우저에서 OTP 요구 안 함"을 고르면 그 브라우저에서는 30일 동안 코드를 묻지 않습니다. 비밀번호는 매번 묻습니다.
- 웹 로그인을 전부 끊으려면 `sudo systemctl stop signet-ops` 뒤에 `start` 합니다. 기본 설정에서는 `restart`로 끊기지 않습니다.
- 프록시에서 경로를 골라 넘긴다면 `GET /ops/ui/*`, `GET /ops/v1/*`와 `POST /ops/v1/web/login`, `/ops/v1/web/logout`을 엽니다.

## 앱 밖 알림 (선택)

PC가 꺼져 있을 때도 중요한 이벤트를 받도록 Discord, Slack, ntfy나 자기 서버로 보냅니다.

```bash
sudo install -o root -g signet-notify -m 640 /dev/null /etc/signet/notify-url
sudoedit /etc/signet/notify-url      # https 주소 한 줄. 명령줄에 적으면 셸 기록에 남습니다
sudoedit /etc/signet/projects.toml   # 아래 [notify] 를 적습니다
sudo signet notify-test              # 형식을 적은 뒤에 테스트합니다
```

```toml
[notify]
format = "discord"         # discord · slack · ntfy · json(기본)
min_severity = "critical"  # critical(기본) · warning · info
```

Discord와 Slack은 `json`을 받지 않으니 `format`을 꼭 적으세요. `json`은 이벤트를 그대로 보내고, 나머지는 제목과 설명만 보냅니다. 보내지 못한 이벤트는 하루 동안 다시 시도합니다.

## 운영

자주 쓰는 명령입니다.

```bash
sudo signet doctor                                       # 서버 전체 점검
sudo signet check myapp                                  # 스택 하나를 배포 없이 미리 확인
signet version                                           # 설치된 버전
systemctl list-timers 'signet-*'                         # 타이머 상태
journalctl -u 'signet-*' -n 50                           # 프로세스 로그
sudo tail /var/lib/signet/state/events.jsonl             # 이벤트
sudo ls -t /var/lib/signet/state/deploy-logs | head      # 배포 로그
```

뭔가 이상할 때 먼저 볼 곳입니다.

| 증상 | 볼 곳 |
|---|---|
| 새 커밋이 안 잡힌다 | `journalctl -u signet-watch -u signet-verify`. 배포 키와 `known_hosts`를 확인합니다 |
| `signature.status`가 `untrusted` | 키를 등록한 뒤 새 커밋을 올립니다. GitHub 병합이었다면 `signature.note`에 이유가 있습니다 ([GitHub에서 병합하기](#github에서-병합하기)) |
| `rejected` · `이력` · "후속 커밋이 아님" | [이력을 다시 썼을 때](#이력을-다시-썼을-때) |
| `rejected` · `이력` · "현재 배포 커밋 확인 불가" | [손으로 한 번 배포](#3-손으로-한-번-배포)합니다 |
| `failed` · `체크아웃` | 저장소의 서브모듈이나 LFS 파일입니다 ([저장소에 다 들어 있어야 합니다](#저장소에-다-들어-있어야-합니다)) |
| 배포는 성공했는데 옛 버전이 돈다 | [이미지를 CI에서 만들 때](#이미지를-ci에서-만들-때)의 `pull_policy` |
| `failed` · `설정` | `deploy_dir`, `require`, [배포 폴더의 소유자](#배포-폴더의-소유자), 배포 스크립트의 소유와 권한 |
| `failed` · `정책 검사` · "`.env`에 없는 이름" | 서버의 배포 폴더 `.env`에 그 이름을 적고 재배포합니다 |
| `failed` · `정책 검사` | `sudo signet check <스택>`이 보여 주는 "바꾸기" ([compose 정책 검사](#compose-정책-검사)) |
| `skipped` · "CI 상태 확인 불가" | GitHub 토큰이 만료됐거나 권한이 모자랍니다. 새로 넣은 뒤 재배포합니다 |
| 배포가 시작되지 않는다 | 스택의 `mode`, 그리고 `/var/lib/signet/state/deploy/<스택>.json`의 `waiting`과 `result` |
| `승인 대기`나 `일시정지`에서 넘어가지 않는다 | `sudo signet list-approvals`로 보고 승인하거나, `sudo signet resume-stack <스택>`으로 재개합니다 |
| 앱의 요청이 `403 forbidden` | 계정의 역할이 모자랍니다. `sudo signet list-accounts`, `set-role` |
| 웹 화면이 404 | `[ops] web = true`를 적고 API 서버를 다시 시작했는지, 프록시가 `/ops/ui/*`를 넘기는지 |
| 앱 밖 알림이 오지 않는다 | `sudo signet notify-test`, `/etc/signet/notify-url`의 주소와 권한 |
| API 서버가 응답하지 않는다 | `systemctl status signet-ops`, `[ops] listen`, `IPAddressAllow`, 서버 방화벽 |

### 갱신

올리기 전에 [UPGRADING.md](UPGRADING.md)에서 그 버전의 "올릴 때 할 일"을 확인하세요. 설정(`/etc/signet`)은 그대로 남습니다.

```bash
cd /opt/signet && sudo git pull
cd signet-server && sudo ./install.sh      # 바뀌는 코드를 보여 주고 묻습니다
sudo signet doctor
```

소스 저장소는 root가 받은 것이어야 합니다.

`--require-signed`를 붙이면 마지막 커밋이 **이 서버에 등록한 키**로 서명됐을 때만 설치합니다. signet을 직접 고쳐서 자기 키로 서명해 올리는 서버에 맞는 옵션입니다. 남이 만든 signet을 그대로 받아 쓰면 등록한 키가 아니라서 항상 거절되고, 마지막 커밋이 GitHub의 병합 커밋일 때도 그렇습니다. 통과시키려고 signet을 만든 사람의 키를 등록하지는 마세요. 등록한 키는 내 프로젝트의 배포도 허용합니다.

## 파일 위치

| 위치 | 내용 |
|---|---|
| `/opt/signet/` | 받은 저장소 (갱신할 때 씁니다) |
| `/usr/local/lib/signet/`, `/usr/local/bin/signet` | 설치된 코드와 관리 명령 |
| `/etc/signet/projects.toml`, `stacks.d/` | 서버 설정과 스택별 설정. `<이름>.allow`는 앱에서 추가한 스택에 허용한 것 |
| `/etc/signet/allowed_signers`, `pending_signers.json`, `revoked_signers` | 허용된 키, 승인을 기다리는 키, 폐기한 키 |
| `/etc/signet/watch/` | 저장소별 읽기 전용 배포 키, `known_hosts` |
| `/etc/signet/deploy/<스택>.sh` | 서버 스크립트 방식의 배포 절차 |
| `/etc/signet/accounts.json`, `ops-tokens` | 계정, 조회 토큰의 해시 |
| `/etc/signet/gh-token`, `gh-owner`, `owners.json` | GitHub 토큰과 그 소유자, 앱에서 더한 저장소 소유자 |
| `/etc/signet/settings.json`, `server-id`, `notify-url` | 앱에서 고른 설정, 이 서버의 식별자, 앱 밖 알림의 주소 |
| `/var/lib/signet/state/` | API 서버가 내보내는 기록: 상태, 이벤트, 배포 목록과 로그 |
| `/var/lib/signet/deploy-home/`, `deploy-private/` | 검사를 통과한 compose 설정, 실패한 배포의 컨테이너 로그 (root만 읽음) |
| `/var/lib/signet/`의 나머지 | 프로세스끼리 주고받는 자리(`mirror`, `pending`, `intake`, `pub`, `stage`, `enroll`, `notify`) |

백업해 둘 것은 `/etc/signet`과 `signet-ops.service.d/local.conf`입니다. 비밀 값이 들어 있으니 저장소에는 올리지 마세요.

## 보안 설계

설계하면서 지킨 원칙입니다.

- **GitHub를 믿지 않습니다.** 감시가 받아 온 것은 서명을 확인하기 전까지 신뢰하지 않는 입력으로 다룹니다. 감시는 권한 없는 계정으로 돕니다.
- **서명을 대신하는 것은 없습니다.** 어떤 계정, 역할, 승인도 서명 없는 내용을 배포시키지 못합니다. 서버에 들어온 root의 손 배포만 예외입니다.
- **밖에서 닿는 프로세스에는 권한을 주지 않습니다.** API 서버는 요청을 파일로 내려놓기만 하고, root 프로세스가 처음부터 다시 검사합니다.
- **믿는 범위를 넓히는 일에는 서명을 요구합니다.** 첫 키를 등록한 뒤로는 API 서버가 뚫려도 새 키나 관리 계정을 만들 수 없습니다.
- **서명된 커밋도 할 수 있는 일을 제한합니다.** 컨테이너가 호스트에 접근하는 설정은 서버가 허용한 것만 통과합니다.
- **서버로 들어오는 길을 늘리지 않습니다.** 웹훅을 받지 않고, 웹 화면은 보기만 하고, 앱 밖 알림은 서버가 밖으로 겁니다.
- **배포를 바꿀 수 있는 파일은 서버에서만 씁니다.** `.env`와 허용 목록을 원격으로 고치는 길은 없습니다.

왜 이렇게 정했고 각각 장단점이 무엇인지는 [HANDOVER.md](HANDOVER.md)에 있습니다.
