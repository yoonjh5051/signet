# signet-server

GitHub에 올라온 커밋 가운데 **등록해 둔 키로 서명된 것만** 서버에 배포하는 프로그램입니다. 배포 결과와 서버 상태는 HTTP 창구로 볼 수 있습니다. 창구는 기본이 읽기 전용이고, 계정을 만들어 두면 앱에서 보내는 요청(키 등록, 스택 관리, 일시정지, 승인, 되돌리기)도 받습니다. 웹 화면은 보기만 합니다. 계정과 웹 화면까지 signet이 직접 가지고 있어서 다른 프로그램이나 웹 서비스에 기대지 않습니다.

Python 표준 라이브러리만 써서 따로 설치할 패키지가 없고, systemd 유닛으로 돕니다. 웹훅은 쓰지 않습니다. 서버가 1분마다 GitHub를 조회하는 방식이라 GitHub에서 서버로 들어오는 연결이 없습니다. GitHub 계정이나 저장소가 뚫리더라도 서명 키가 없으면 서버에는 아무것도 배포되지 않습니다.

왜 이렇게 만들었는지와 무엇을 막고 무엇을 막지 못하는지는 [저장소 첫 문서](../README.md)에 적었습니다. 이 문서는 설치하고 운영하는 사람이 보는 설명서입니다.

문서가 길어서 차례를 적어 둡니다. 처음 설치한다면 "설치 따라 하기"부터 "보안 설정"까지 순서대로 읽으면 됩니다. 나머지는 필요할 때 찾아보면 됩니다.

| 묶음 | 절 |
|---|---|
| 어떤 프로그램인지 | [동작 흐름](#동작-흐름) · [구성 요소](#구성-요소) |
| 서버에 올리기 | [설치 따라 하기](#설치-따라-하기) → [배포 켜기](#배포-켜기) → [보안 설정](#보안-설정) |
| 배포 | [배포가 처리되는 과정](#배포가-처리되는-과정) · [프로젝트 저장소에서 일하는 방식](#프로젝트-저장소에서-일하는-방식) · [저장소의 signet.config.toml](#저장소의-signetconfigtoml) · [주소 열기 (리버스 프록시)](#주소-열기-리버스-프록시) |
| 밖과 잇기 | [GitHub 토큰](#github-토큰) · [조회 창구 열기](#조회-창구-열기) · [웹 화면](#웹-화면-선택) · [앱 밖 알림](#앱-밖-알림-선택) |
| 계정과 권한 | [계정과 원격 요청](#계정과-원격-요청-선택) · [계정 역할](#계정-역할) · [서명 키 등록](#서명-키-등록) · [스택 추가·제외·재배포](#스택-추가제외재배포) · [한도](#한도) |
| 배포 다루기 | [스택별 서명자](#스택별-서명자) · [일시정지와 재개](#일시정지와-재개) · [승인](#관리자의-승인을-받도록-하기-선택) · [되돌리기](#이전-배포본으로-되돌리기) · [서버 이름과 묶음](#서버-이름과-묶음) |
| 돌리기 | [운영](#운영) · [파일 위치](#파일-위치) · [보안 설계](#보안-설계) |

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
 │                                    창구 serve (signet-ops 계정)            │
 └───────────────────────────────────────────────┼─────────────────────────────┘
                                                  ▼
                              리버스 프록시 ──▶ 앱 (조회와 요청) · 웹 화면 (조회)
```

커밋이 배포되려면 세 가지가 모두 맞아야 합니다.

1. 브랜치 끝 커밋이 `/etc/signet/allowed_signers`에 있는 키로 서명돼 있습니다.
2. 끝 커밋이 지금 배포본의 후속 커밋입니다. 되돌리거나 갈라진 이력은 거부합니다. 강제 푸시가 의도한 것이면 앱에서 서명해 [이어 받습니다](#이력을-다시-썼을-때).
3. 스택에 `ci_workflow`를 적었다면 그 GitHub Actions 워크플로가 통과했습니다.

스택에 적어 두면 조건이 더 붙습니다. [그 스택에 허락한 서명자](#스택별-서명자)의 커밋인지, [승인자가 승인했는지](#관리자의-승인을-받도록-하기-선택), [멈춰 둔 스택](#일시정지와-재개)이 아닌지를 봅니다. 어느 것도 서명을 대신하지 못합니다.

## 구성 요소

일을 부품 여러 개로 나눠 두었습니다. 부품끼리는 파일로만 주고받고, 권한이 필요 없는 일은 권한 없는 계정이 맡습니다.

| 부품 | 실행 | 계정 | 하는 일 |
|---|---|---|---|
| 감시 `watch` | 1분 타이머 | `signet` | GitHub 브랜치를 조회하고, 새 커밋을 묶음(bundle)으로 넘깁니다 |
| 검증 `verify` | 감시가 넘기면 | root | 묶음을 root 보관소로 옮기고 서명을 판정해 사건으로 기록합니다 |
| 배포 `deploy` | 30초 타이머 | root | `enforce` 스택에서 조건을 확인하고, 파일을 반영하고, 배포 절차를 실행합니다 |
| 수집 `collect` | 1분 타이머 | root | 컨테이너·디스크·UPS·백업·인증서 상태를 모읍니다. 달라진 것은 사건으로 남깁니다 |
| 창구 `serve` | 상주 | `signet-ops` | 기록 파일을 읽어 HTTP로 응답합니다. 계정을 만들어 두면 앱의 로그인·요청도 받아 요청 파일로 넘깁니다. 웹 화면(보기 전용)의 정적 파일과 로그인도 여기서 맡습니다 |
| 등록 `enroll` | 요청 파일이 놓이면 | root | 창구가 넘긴 요청(서명 키 등록, 스택 추가·제외·재배포, 일시정지, 승인, 되돌리기, 앱의 관리)을 계정과 역할부터 다시 검사해서 반영합니다 (선택 기능) |
| 저장소 목록 `repos` | 요청이 있을 때 | root | 토큰 주인과 허락한 소유자의 저장소·브랜치를 조회합니다 (선택 기능) |
| 알림 `notify` | 1분 타이머 | `signet-notify` | 새 사건을 읽어 정해 둔 주소로 보냅니다. 주소 파일이 없으면 아무것도 보내지 않습니다 (선택 기능) |

## 설치 따라 하기

빈 서버에서 시작해서 "서명을 판정해 기록하는" 상태까지 갑니다. 이 상태에서는 아직 배포하지 않습니다. 배포는 그다음 절인 [배포 켜기](#배포-켜기)에서 켭니다.

| 순서 | 하는 일 | 끝나면 |
|---|---|---|
| 1 | 필요한 것 확인 | 버전이 맞습니다 |
| 2 | 저장소 받기 | `/opt/signet`에 소스가 있습니다 |
| 3 | `install.sh` 실행 | 계정·폴더·유닛이 생기고 타이머가 돕니다 |
| 4 | 저장소마다 배포 키 등록 | 서버가 GitHub 저장소를 읽을 수 있습니다 |
| 5 | `projects.toml`에 스택 적기 | 서버가 무엇을 볼지 압니다 |
| 6 | 서명 키 등록 | 서버가 누구의 서명을 믿을지 압니다 |
| 7 | 확인 | 끝 커밋의 서명 판정이 기록됩니다 |

아래 예시는 저장소 `octocat/myapp`의 `main` 브랜치를 `/srv/myapp`에 배포하는 경우입니다. 이름은 자기 것으로 바꿔서 따라 하세요.

### 빠른 길: 명령으로 하기

아래 일곱 단계를 손으로 하는 대신 명령으로 할 수 있습니다. 하는 일은 같고, 각 단계가 무엇을 하는지 알고 싶으면 이어지는 설명을 읽으면 됩니다.

```bash
sudo ./install.sh                                   # 3단계. 받은 커밋의 서명도 확인해 보여 줍니다
sudo signet init                                    # 전용 계정, 관리 계정, 창구 주소, 프록시에 붙여 넣을 설정 안내
sudo signet add-stack myapp octocat/myapp --url https://myapp.example.com
                                                    # 4·5단계. 배포 키·배포 폴더·설정 파일을 만들고 남은 일을 알려 줍니다
sudo signet check myapp                             # 배포하지 않고 미리 봅니다
sudo signet doctor                                  # 서버 전체 점검
```

| 명령 | 하는 일 | 건드리지 않는 것 |
|---|---|---|
| `signet init` | 배포 전용 계정 `signet-deploy`를 만들고, `[ops] listen`·`trusted_proxies`와 systemd의 허용 주소를 맞춥니다. 프록시가 컨테이너면 그 네트워크의 게이트웨이 주소를 찾아 줍니다. 계정이 하나도 없는 서버라면 첫 관리 계정을 만듭니다(아이디와 비밀번호를 묻고, 물을 수 없는 환경이면 `admin`과 만든 비밀번호를 한 번 보여 줍니다) | 프록시 설정, 방화벽 (넣을 내용만 보여 줍니다) |
| `signet add-stack <이름> <소유자/저장소>` | 읽기 전용 배포 키, 배포 폴더(전용 계정 소유), 빈 `.env`(root 600), `/etc/signet/stacks.d/<이름>.toml`을 만듭니다. `--branch`, `--dir`, `--url`, `--ci`, `--enforce` | GitHub (등록할 공개 키와 주소를 보여 줍니다) |
| `signet check <이름>` | 설정·권한, 끝 커밋의 서명과 이력, compose 정책, `.env.example`에는 있는데 서버의 `.env`에 없는 이름을 봅니다. 정책에 걸리면 **그대로 붙여 넣을 허락 목록**을 보여 줍니다 | 아무것도 바꾸지 않습니다 |
| `signet doctor` | 유닛, 창구 주소와 허용 주소·믿을 프록시의 짝, 배포 키로 GitHub에 닿는지, 토큰, docker, 계정, 스택별 권한을 한 화면에 보여 줍니다. 문제가 있으면 종료 코드가 1입니다 | 아무것도 바꾸지 않습니다 |
| `signet remove-stack <이름> [--down \| --purge]` | 스택을 설정에서 뺍니다(`<이름>.toml.off`로 옮김). 앱에서 추가한 스택은 제외 표시를 남기고, `projects.toml`에 적은 스택은 그 파일에서 직접 지우라고 알려 줍니다. `--down`은 컨테이너도 내리고, `--purge`는 배포 폴더까지 지웁니다. 이미 뺀 스택에 붙이면 정리만 마저 합니다 | 붙이지 않으면 폴더와 컨테이너. `--down`이면 폴더 |

`add-stack`으로 더한 스택은 배포 폴더가 비어 있으므로, `mode = "enforce"`로 두면 서명한 첫 커밋부터 바로 배포됩니다. 이미 파일이 든 폴더를 가리키게 했다면 [손으로 한 번 배포](#3-손으로-한-번-배포)가 필요합니다.


### 1. 필요한 것

| 무엇 | 왜 |
|---|---|
| systemd가 있는 Linux | 부품이 전부 systemd 유닛과 타이머입니다 |
| Python 3.11 이상 | 설정을 `tomllib`로 읽습니다 |
| git 2.34 이상 | SSH 서명 검증(`gpg.format=ssh`)이 이 버전부터 됩니다. 병합 받기(`accept_merges`)를 쓰려면 2.38 이상(`git merge-tree --write-tree`) |
| OpenSSH (`ssh`, `ssh-keygen`) | GitHub 접속, 서명 검증, 키 지문 계산 |
| rsync, tar, `setpriv`(util-linux) | 배포 폴더에 파일을 반영할 때 씁니다 |
| docker와 compose 플러그인 | 정해진 배포 절차(`template = "compose"`)를 쓸 때 |

있으면 쓰고 없어도 되는 것도 있습니다. `upsc`(UPS), `fail2ban-client`(차단 IP), `apt-check`(업데이트 수)가 그렇습니다. 없으면 그 항목만 비어서 나옵니다.

```bash
# Debian·Ubuntu 기준
sudo apt install git rsync openssh-client python3 curl util-linux
python3 --version    # 3.11 이상
git --version        # 2.34 이상
```

`install.sh`가 설치하기 전에 이것들을 확인하고, 빠진 것이 있으면 아무것도 바꾸지 않고 무엇이 필요한지 알려 줍니다. Python 3.11은 Ubuntu 24.04·Debian 12부터 기본으로 들어 있습니다. Ubuntu 22.04(3.10)에서는 그대로는 쓸 수 없습니다. docker는 배포판 꾸러미든 공식 저장소든 snap이든 상관없습니다.

### 2. 저장소 받기

서버의 `/opt/signet`에 root 소유로 받습니다.

```bash
sudo git clone https://github.com/<소유자>/signet.git /opt/signet
cd /opt/signet/signet-server
```

위치는 다른 곳이어도 되지만 **root만 쓸 수 있는 곳**이어야 합니다. `install.sh`를 root로 실행하기 때문에, 다른 계정이 이 폴더를 고칠 수 있으면 그 계정이 root 권한을 얻는 길이 됩니다.

받은 폴더는 지우지 말고 두세요. 나중에 갱신할 때 여기서 `git pull`을 하고 다시 설치합니다.

한 가지 헷갈리기 쉬운 점이 있습니다. 실제로 도는 코드는 이 폴더가 아니라, 설치할 때 복사해 둔 `/usr/local/lib/signet`입니다. 이 폴더의 소스를 고쳐도 다시 설치하기 전에는 반영되지 않습니다.

### 3. 설치

```bash
sudo python3 -I -m unittest discover -s tests   # 시험 (선택). root 가 아니면 권한을 보는 시험은 건너뜁니다
sudo ./install.sh                            # 설치본과의 차이를 보여 주고 물어본 뒤 설치합니다. --yes 를 붙이면 묻지 않습니다
```

| 옵션 | 뜻 |
|---|---|
| `--yes` | 묻지 않고 설치합니다 |
| `--require-signed` | 받은 커밋(HEAD)이 이 서버가 허락한 키(`/etc/signet/allowed_signers`)로 서명돼 있을 때만 설치합니다. 그 파일이 없거나, 커밋하지 않은 변경이 있어도 멈춥니다. 저장소에 든 키로는 확인하지 않습니다(받은 코드가 자기 자신을 보증하는 셈이라서) |
| `--no-start` | 코드만 바꾸고 유닛을 켜거나 다시 띄우지 않습니다. 꺼 둔 서버를 갱신할 때 씁니다 |

옵션 없이도 서명 확인 결과는 늘 보여 주고, `VERSION.json`의 `signed`에 남깁니다.

`install.sh`가 만드는 것은 이렇습니다.

| 무엇 | 내용 |
|---|---|
| 계정 | `signet`(감시), `signet-ops`(조회 창구), `signet-notify`(앱 밖 알림). 셋 다 로그인할 수 없는 시스템 계정입니다 |
| `/usr/local/lib/signet/` | 코드, `templates/compose.sh`, 웹 화면의 파일(`web/`), 설치한 커밋을 적은 `VERSION.json` |
| `/etc/signet/` | 설정. `projects.toml`, `allowed_signers`, `ops-tokens`는 **없을 때만** 예시로 만듭니다. 이미 있으면 건드리지 않습니다 |
| `/etc/signet/watch/` | 배포 키를 둘 곳 (root:signet 750). `known_hosts`는 없을 때만 GitHub의 호스트 키로 만들어 둡니다 |
| `/etc/signet/deploy/` | 서버 스크립트 방식의 배포 절차를 둘 곳 (root 700) |
| `/var/lib/signet/` | 받은 커밋, 기록 파일, 배포 로그 |
| systemd 유닛 | `signet-watch`·`signet-collect`·`signet-deploy`·`signet-notify` 타이머, `signet-verify`·`signet-enroll`·`signet-repos` 경로 유닛, `signet-ops` 서비스. 설치하면서 켭니다 |

설치 직후의 `projects.toml`은 스택이 하나도 없는 관찰 모드입니다. 타이머는 돌지만 아무 일도 하지 않으니 안심하고 다음 단계로 넘어가면 됩니다.

```bash
systemctl list-timers 'signet-*'      # 타이머 네 개가 보이면 정상입니다
systemctl status signet-ops           # active (running)
```

### 4. 배포 키: 서버가 저장소를 읽는 열쇠

서버는 저장소를 **읽기 전용 배포 키**(SSH)로 읽습니다. 키는 저장소마다 하나씩 만듭니다. GitHub가 같은 배포 키를 두 저장소에 등록해 주지 않기 때문입니다. 비공개 저장소도 방법은 같습니다.

```bash
REPO=octocat/myapp
KEY=/etc/signet/watch/${REPO/\//__}_ed25519          # → /etc/signet/watch/octocat__myapp_ed25519
sudo ssh-keygen -t ed25519 -N "" -C signet-watch -f $KEY
sudo chown signet:signet $KEY $KEY.pub && sudo chmod 600 $KEY
sudo cat $KEY.pub
```

파일 이름은 정해져 있습니다. 저장소 이름의 `/`를 `__`로 바꾸고 뒤에 `_ed25519`를 붙입니다. 다른 이름으로 만들면 감시가 찾지 못합니다.

마지막 명령이 출력한 공개 키 한 줄을 GitHub 저장소의 **Settings → Deploy keys → Add deploy key**에 붙여 넣습니다. **Allow write access는 체크하지 마세요.** 서버는 읽기만 하면 됩니다.

한 저장소의 브랜치 여러 개를 스택으로 쓰더라도 키는 하나면 됩니다.

GitHub의 호스트 키는 설치할 때 `/etc/signet/watch/known_hosts`에 넣어 두었습니다(저장소의 `etc/github_known_hosts`에 고정해 둔 값입니다). 믿고 쓰기 전에 지문을 한 번 확인해 두면 좋습니다.

```bash
ssh-keygen -lf /etc/signet/watch/known_hosts      # SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU
```

GitHub 문서의 "GitHub's SSH key fingerprints"에 나온 ED25519 지문과 같아야 합니다. 감시는 이 파일에 없는 호스트에는 접속하지 않습니다. GitHub가 키를 바꾸면 이 파일을 새 키로 바꿔 줘야 합니다.

#### 저장소가 GitHub 밖에 있을 때

서명 확인과 배포는 git과 SSH만 쓰므로 저장소가 어디에 있든 똑같이 됩니다. Gitea, Forgejo, GitLab처럼 `git@<호스트>:<소유자>/<저장소>.git`로 읽을 수 있는 곳이면 스택에 `host`를 적어서 씁니다.

```bash
sudo signet add-stack wiki me/wiki --host git.example.com          # SSH 포트가 22가 아니면 git.example.com:2222
```

손으로 적는다면 스택에 `host = "git.example.com"` 한 줄입니다. 적지 않은 스택은 전처럼 GitHub에서 읽습니다.

- 명령이 출력한 공개 키를 그 저장소의 읽기 전용 배포 키로 등록합니다.
- **그 호스트의 SSH 호스트 키를 직접 확인해서** `/etc/signet/watch/known_hosts`에 더합니다. 명령이 `ssh-keyscan` 줄을 보여 주는데, 받아 온 키의 지문을 그 호스트의 관리 화면이나 관리자에게서 받은 값과 맞춰 본 뒤에 믿으세요. 감시는 이 파일에 없는 호스트에는 접속하지 않습니다.
- GitHub의 기능에 기대는 것은 이런 스택에서 되지 않습니다. CI 기다리기(`ci_workflow`)는 적을 수 없고, 앱에서 스택을 추가하는 기능(저장소 목록)과 GitHub 토큰 점검은 GitHub 저장소만 다룹니다.
- `host`는 서버에서만 정합니다. 앱의 요청으로는 정하지 못합니다.
- 같은 이름(`소유자/저장소`)의 저장소를 두 호스트에서 읽을 수는 없습니다. 보관소와 배포 키를 저장소 이름으로 나누기 때문입니다.

### 5. `projects.toml` 처음 채우기

서버 설정은 `/etc/signet/projects.toml`에 있습니다(root 소유). 설치가 넣어 둔 예시를 고쳐서 스택을 적습니다.

```bash
sudoedit /etc/signet/projects.toml
```

```toml
# "observe": 서명을 판정해 기록만 합니다.  "enforce": 조건이 맞는 커밋을 배포합니다.
# 처음에는 observe 로 둡니다. 스택마다 mode 를 따로 적을 수도 있습니다.
mode = "observe"

[ops]
listen = "127.0.0.1:3300"        # 조회 창구가 듣는 주소

[host]
disks = ["/"]                    # 사용량을 볼 마운트 지점

[stacks.myapp]                   # myapp 이 스택 이름입니다
repo = "octocat/myapp"
branch = "main"
deploy_dir = "/srv/myapp"        # 파일을 반영할 폴더
template = "compose"             # 배포 절차. 아래 "배포 켜기" 참고
```

여기서 "스택"은 저장소의 브랜치 하나와 그것이 배포되는 폴더 하나를 묶은 것입니다. 같은 저장소의 `dev` 브랜치를 다른 폴더에 배포하고 싶으면 스택을 하나 더 적으면 됩니다.

`[stacks.<이름>]`에 적을 수 있는 항목입니다.

| 항목 | 필수 | 뜻 |
|---|---|---|
| `repo` | ○ | GitHub 저장소 `소유자/이름` |
| `branch` | | 볼 브랜치. 적지 않으면 `main`입니다 |
| `deploy_dir` | 배포할 때 | 파일을 반영할 폴더. 미리 만들어 두어야 합니다. 이 폴더 **주인의 권한**으로 파일을 씁니다 |
| `mode` | | 이 스택만 `observe`/`enforce`를 다르게 둘 때 |
| `template` | | `"compose"`면 정해진 절차를 씁니다. 없으면 `/etc/signet/deploy/<이름>.sh`를 씁니다 |
| `require` | | 배포 전에 있어야 하는 파일·폴더. 예: `[".env", "/srv/data/myapp"]`. 없으면 배포하지 않습니다 |
| `ci_workflow` | | 예: `"ci.yml"`. 이 워크플로가 통과할 때까지 기다립니다. [GitHub 토큰](#github-토큰)이 필요합니다 |
| `deploy_user` | | 파일을 쓸 계정을 폴더 주인과 다르게 할 때 |
| `signers` | | 이 스택에 배포를 일으킬 수 있는 서명자 ([스택별 서명자](#스택별-서명자)) |
| `approval`, `approvers` | | 승인을 받은 뒤에 배포합니다. `"merges"`면 GitHub 병합으로 받은 배포만 승인을 받습니다 ([승인](#관리자의-승인을-받도록-하기-선택)) |
| `require_signed` | | `"all"`이면 끝 커밋만이 아니라 이전 배포본 뒤의 모든 커밋에 서명을 요구합니다 |
| `accept_merges` | | 기본은 GitHub 병합 단추로 만든 병합 커밋을 서버가 다시 계산해 같을 때 받습니다. `false`면 받지 않습니다 ([GitHub에서 병합하기](#github에서-병합하기)) |
| `rollback` | | `true`면 배포가 실패했을 때 컨테이너도 이전 이미지로 되돌립니다. `template = "compose"`인 스택에서만 됩니다 ([실패한 배포는 되돌립니다](#실패한-배포는-되돌립니다)) |
| `trust_deploy_owner` | | 배포 폴더의 주인이 로그인 계정이어도 배포합니다 ([배포 폴더의 주인](#배포-폴더의-주인)) |
| `group`, `url` | | 화면에 보일 묶음 표시와 주소. 표시만 합니다. `url`은 `https://` 주소만 보입니다 |
| `deployed_git_dir`, `deployed_commit_file` | | signet을 쓰기 전부터 돌던 스택에서 지금 배포본이 무엇인지 알려 주는 방법. 둘 중 하나만 씁니다 |

스택 말고 적을 수 있는 표는 이렇습니다.

| 표 | 뜻 |
|---|---|
| `[ops] listen`, `trusted_proxies` | 조회 창구의 주소와 믿을 프록시 ([창구에 닿는 길](#창구에-닿는-길)) |
| `[ops] web`, `web_session_minutes`, `web_require_otp` | [웹 화면](#웹-화면-선택). `web_require_otp`는 앱에서 고른 OTP 필수 값이 없을 때 앱의 로그인에도 쓰입니다 |
| `[ops] remote_admin` | [앱에서 하는 관리](#앱에서-하는-관리) |
| `[ops] remote_rollback`, `rollback_depth` | [이전 배포본으로 되돌리기](#이전-배포본으로-되돌리기) |
| `[ops] expose_container_logs` | [배포 기록에 담기는 것](#배포-기록에-담기는-것) |
| `[host] name`, `disks`, `ups`, `cert_host` | 서버 이름과 수집할 것. `ups = "이름@localhost"`(NUT), `cert_host = "example.com"`(이 서버 443의 인증서 만료일) |
| `[backups.<이름>]` | `dir`, `pattern`, `max_age_hours`. 그 폴더의 최신 파일이 기한 안에 만들어졌는지 봅니다 |
| `[accounts]` | 0.13부터 읽지 않습니다. 예전의 `signer_requires`, `web_requests`, `default_role`, `web_roles`는 적어 두어도 쓰이지 않습니다. 새 서명 키는 늘 승인을 받고, 계정은 서버 명령과 앱으로 만듭니다 ([계정과 원격 요청](#계정과-원격-요청-선택), [UPGRADING.md](UPGRADING.md#0130)) |
| `[remote_stacks]` | 앱에서 스택을 추가하게 합니다 ([스택 추가·제외·재배포](#스택-추가제외재배포)) |
| `[limits]` | 개수 한도 ([한도](#한도)) |
| `[approval] timeout_hours` | 승인을 기다리는 시간 |
| `[notify]` | [앱 밖 알림](#앱-밖-알림-선택) |
| `[retention]` | 배포 로그와 기록을 남기는 기간 ([배포 기록에 담기는 것](#배포-기록에-담기는-것)) |
| `[deploy] parallel` | 함께 배포할 스택 수 ([언제 도나](#언제-도나)) |

전체 예시는 [etc/projects.example.toml](etc/projects.example.toml)에 있습니다.

**스택마다 파일 하나로 적을 수도 있습니다.** `/etc/signet/stacks.d/<이름>.toml`에 그 스택의 항목을 머리글(`[stacks.myapp]`) 없이 적습니다. 표는 `[allow]` 하나뿐입니다. `signet add-stack`이 만드는 것이 이 파일입니다. 스택을 더하고 빼는 일이 파일 하나를 놓고 지우는 일이 되고, 한 스택을 고치다 다른 스택의 설정을 건드릴 일이 없습니다. 같은 이름을 `projects.toml`과 양쪽에 적으면 설정 오류입니다.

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

고친 내용은 다음 주기에 바로 읽으니 서비스를 다시 시작할 필요가 없습니다. 예외는 창구입니다. `[ops]` 표와 `[limits]`는 창구가 시작할 때 한 번 읽으므로, 바꿨으면 `sudo systemctl restart signet-ops`를 합니다.

다만 문법이 틀리면 모든 부품이 멈춥니다. 저장한 뒤에 한 번 읽혀 보는 습관을 들이면 좋습니다.

```bash
python3 -c 'import tomllib; tomllib.load(open("/etc/signet/projects.toml","rb")); print("ok")'
```

### 6. 서명 키 등록

**커밋을 올리기 전에 키부터 등록하세요.** 서명은 감시가 그 커밋을 처음 볼 때와 배포할 때 한 번씩 판정합니다. 키가 없어서 `untrusted`나 `rejected`가 된 커밋은 나중에 키를 넣어도 다시 판정하지 않습니다. 그럴 때는 새 커밋을 하나 올립니다(`git commit --allow-empty`도 됩니다).

커밋에 서명하는 PC의 **공개 키**를 `/etc/signet/allowed_signers`에 한 줄 넣습니다.

```bash
sudoedit /etc/signet/allowed_signers
```

```
alice namespaces="git" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA… desk-pc
```

형식은 `<이름> namespaces="git" <키 종류> <공개 키> [설명]`입니다. `<이름>`은 기록에 서명한 사람으로 남습니다.

PC에서는 git에 SSH 서명을 켜 두어야 합니다(`gpg.format ssh`, `user.signingkey`, `commit.gpgsign true`). [signet-client](../signet-client/)를 쓰면 키 보관과 이 설정을 앱이 맡아 줍니다. 앱에서 계정으로 키를 등록하게 하는 방법은 [아래](#서명-키-등록)에 따로 적었습니다.

### 7. 확인

```bash
sudo systemctl start signet-watch && sleep 5
sudo cat /var/lib/signet/state/stacks/myapp.json
journalctl -u signet-watch -u signet-verify -n 20
```

`stacks/myapp.json`에 `tip`(끝 커밋)과 `signature.status`가 보이면 제대로 된 것입니다.

| `signature.status` | 뜻 |
|---|---|
| `valid` | `allowed_signers`의 키로 서명됐습니다 |
| `untrusted` | 서명은 있지만 등록되지 않은 키입니다. GitHub 웹에서 만든 커밋도 여기에 듭니다 |
| `none` | 서명이 없습니다 |

파일이 생기지 않으면 `journalctl -u signet-watch`를 보세요. "조회 실패"가 나온다면 배포 키를 GitHub에 등록하지 않았거나, 키 파일의 이름이나 권한이 다르거나, `known_hosts`가 없는 경우입니다.

여기까지가 관찰 모드입니다. 서명을 판정해서 기록하고 사건을 낼 뿐, 배포는 하지 않습니다.

## 배포 켜기

관찰 모드에서 서명이 `valid`로 나오는 것을 확인한 다음에 하세요.

### 1. 배포 폴더 준비

`deploy_dir`은 미리 만들어 두어야 합니다. signet은 이 폴더 **주인의 권한**으로 파일을 씁니다. root로 쓰지 않습니다.

```bash
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin deploy   # 쓸 계정이 없을 때
sudo install -d -o deploy -g deploy -m 755 /srv/myapp
```

파일은 그 계정과 그 계정의 기본 그룹으로 씁니다. 그룹 이름이 계정 이름과 달라도 됩니다. `signet init`을 했다면 전용 계정 `signet-deploy`가 이미 있으니 그것을 쓰면 됩니다. 폴더의 주인이 지켜야 하는 조건은 [배포 폴더의 주인](#배포-폴더의-주인)에 있습니다.

저장소에 올리지 않는 파일은 이 폴더에 직접 만들어 둡니다. `.env`와 compose override 파일(`docker-compose.override.yml` 등)이 그런 것들인데, 이 파일들은 저장소에 같은 이름이 있더라도 덮어쓰지 않습니다. 이런 파일이 없을 때는 아예 배포하지 않게 하고 싶다면 스택에 `require = [".env"]`를 적어 두세요.

### 2. 배포 절차 고르기

배포 절차는 두 가지 가운데 하나를 고릅니다.

| 방식 | 스택 설정 | 절차의 위치 | 어울리는 경우 |
|---|---|---|---|
| 정해진 절차 (권장) | `template = "compose"` | signet의 `templates/compose.sh`와 저장소의 `signet.config.toml [deploy]` | 저장소에 compose 파일이 있고 `docker compose up`으로 뜨는 프로젝트 |
| 서버 스크립트 | `template` 없음 | `/etc/signet/deploy/<스택>.sh` | 호스트에서 직접 해야 하는 일이 있을 때 |

**정해진 절차**는 따로 준비할 것이 없습니다. 저장소 최상위에 `compose.yaml`(또는 `compose.yml`, `docker-compose.yaml`, `docker-compose.yml`)이 있으면 됩니다. 무슨 일을 하는지는 [아래](#정해진-절차-compose)에 적었습니다.

**서버 스크립트**는 root 소유로, 다른 사람이 쓸 수 없게 만들어야 합니다. 권한이 다르면 배포하지 않습니다.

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

스크립트를 쓸 때 알아 둘 것들입니다.

- root로 실행되고, 현재 폴더는 배포 폴더입니다. 환경 변수로 `DEPLOY_DIR`, `SIGNET_STACK`, `SIGNET_COMMIT`을 받습니다.
- `::step:: 이름`을 출력한 줄이 단계의 경계가 됩니다. 기록의 `steps`와 `failed_step`에 이 이름이 남습니다. 단계는 60개까지 기록하고, 그 뒤의 줄은 로그에만 남습니다.
- 종료 코드가 0이 아니면 실패입니다. 제한 시간은 40분입니다.
- 이 파일은 서버 설정입니다. 프로젝트 저장소에 무엇을 push하든 이 파일은 바뀌지 않습니다.
- 타이머로 돌 때는 `/usr`, `/boot`, `/etc`가 읽기 전용이고 `/tmp`도 따로 씁니다(유닛의 `ProtectSystem=full`, `PrivateTmp`). 손으로 돌릴 때는 이 제한이 없습니다. 손으로는 되는데 자동으로는 실패한다면 이것부터 의심해 보세요.

### 3. 손으로 한 번 배포

```bash
sudo python3 -I -B /usr/local/lib/signet/run.py deploy --stack myapp --force
```

`succeeded: <배포 번호>  (기록 …/deploy-logs/<배포 번호>.log)`가 나오면 된 것입니다. 실패하면 그 로그를 보세요.

**이미 파일이 든 폴더라면 이 단계를 건너뛸 수 없습니다.** 자동 배포는 "새 커밋이 지금 배포본의 후속 커밋인가"를 확인하는데, 한 번도 배포한 적이 없는 스택은 지금 배포본이 무엇인지 모릅니다. 그 상태로 `enforce`를 켜면 `rejected`(`이력`, "현재 배포 커밋 확인 불가 · 수동 배포 필요")로 끝납니다. 손으로 한 번 배포해 두면 그 커밋이 기준이 됩니다. 배포 폴더가 비어 있는 새 스택은 이 단계가 필요 없습니다. 서명한 첫 커밋이 그대로 첫 배포가 됩니다.

이미 다른 방법으로 배포해 온 폴더라면 손으로 배포하는 대신 `deployed_git_dir`이나 `deployed_commit_file`로 지금 배포본을 알려 줄 수도 있습니다.

`--force`는 서명·이력·CI 확인 없이 배포합니다. 서버에서 root가 직접 판단하고 책임지는 길입니다. 감시가 이미 받아 둔 커밋만 배포할 수 있습니다.

### 4. `enforce`로 바꾸기

```toml
[stacks.myapp]
mode = "enforce"
ci_workflow = "ci.yml"     # 선택. 이 워크플로 통과를 기다립니다
```

이때부터 서명된 새 커밋이 올라오면 보통 2분 안쪽으로 배포가 시작됩니다(감시 1분, 배포 30초 주기). 서명 없는 커밋은 배포되지 않고 `deploy_rejected` 사건이 납니다.

기존에 쓰던 배포 수단(GitHub Actions 러너 등)이 있으면 꼭 끄세요. 둘이 같이 배포하면 안 됩니다.

## 보안 설정

스택을 `enforce`로 바꾸기 전에 한 번 읽어 두세요. 여기 적은 것들은 기본으로 조여 있고, 풀려면 서버 설정에 적어야 합니다. 무엇이 걸릴지는 `sudo signet check <스택>`으로 배포하지 않고 미리 볼 수 있습니다.

### 배포 폴더의 주인

signet은 배포 폴더에서 `docker compose`를 root로 돌립니다. 그 폴더의 주인은 compose 파일과 `.env`를 바꿔치기할 수 있으므로, 서명을 확인하는 의미가 있으려면 폴더의 주인이 아무나여서는 안 됩니다. 배포 전에 아래를 확인하고, 어긋나면 컨테이너를 건드리기 전에 `설정` 단계에서 실패합니다.

- 배포 폴더의 주인은 root이거나 **로그인할 수 없는 계정**(셸이 `nologin`·`false`)입니다.
- 배포 폴더, compose 파일, `.env`, compose override를 그룹이나 다른 계정이 쓸 수 없습니다.
- compose 파일, `.env`, override의 주인은 root이거나 배포 폴더의 주인입니다.

전용 계정을 만들어 쓰는 것을 권합니다.

```bash
sudo useradd --system --shell /usr/sbin/nologin --home-dir /nonexistent --no-create-home signet-deploy
sudo chown -R signet-deploy: /srv/myapp && sudo chmod 755 /srv/myapp    # 앞서 든 파일까지. 볼륨 자료가 이 안에 있으면 그 폴더는 빼고 하세요
sudo chown root:root /srv/myapp/.env && sudo chmod 600 /srv/myapp/.env
```

앱에서 추가하는 스택의 폴더 주인은 `[remote_stacks] deploy_user = "signet-deploy"`로 정합니다. 적지 않으면 `deploy_root`의 주인을 따릅니다. 폴더 주인을 믿을 수 있어서 이 검사가 필요 없다면 스택에 `trust_deploy_owner = true`를 적습니다.

### compose 정책 검사

정해진 절차(`template = "compose"`)를 쓰는 스택은 빌드하기 전에 `정책 검사` 단계를 거칩니다. `docker compose config`의 결과, 곧 저장소의 파일과 서버의 override·`.env`를 합친 값을 보고 호스트에 손을 뻗는 설정을 막습니다. 서명한 커밋이라도 마찬가지입니다. `profiles`로 꺼 둔 서비스도 전부 봅니다.

검사는 **signet이 아는 항목만 받습니다.** compose에 새 항목이 생기거나 signet이 아직 모르는 항목을 쓰면, 값이 비어 있지 않은 한 `signet 이 검사하지 않는 항목이라 받지 않음`으로 걸립니다. 빠뜨린 항목이 조용히 통과하지 않게 하려는 것입니다. 이름이 `x-`로 시작하는 확장 항목은 compose가 쓰지 않으므로 그냥 둡니다.

| 기본으로 막는 것 | 허락하는 곳 |
|---|---|
| 배포 폴더 밖의 호스트 경로 (`docker.sock` 같은 마운트, `driver_opts`로 묶은 볼륨, `secrets`·`configs`의 `file`, `env_file`·`label_file`, `build.ssh`의 키 파일, `build.cache_from`·`cache_to`의 `type=local`) | `binds` |
| compose 파일이 합치며 읽는 배포 폴더 밖의 파일 (`include`와 그 `env_file`·`project_directory`, `extends`의 `file`, `label_file`, `.env`의 `COMPOSE_FILE`). 서버에만 있는 override 파일이 읽는 것도 같습니다. 이 파일들은 보통 파일이어야 합니다(FIFO나 장치 파일은 받지 않습니다) | `binds` |
| `include`·`extends`에 적은 원격 파일(git·OCI 주소), 이 항목들의 경로에 쓴 변수(`$`)와 `~` | 허락하지 않습니다 |
| 영문·숫자로 시작하고 영문·숫자·`_`·`.`·`-`만 쓴 이름이 아닌 볼륨과 네트워크의 `name` (`/etc` 같은 이름은 docker가 호스트 경로로 읽습니다) | 허락하지 않습니다 |
| `cap_add` | `cap_add` |
| `devices`. 적은 폴더 아래도 허락되지만, 경로에 `..`이 있으면 받지 않습니다 | `devices` |
| `security_opt` (`no-new-privileges` 말고 전부) | `security_opt` |
| `privileged`, `device_cgroup_rules`, `use_api_socket`, `post_start`·`pre_stop`의 `privileged`, `build.privileged`·`build.entitlements`, `cgroup_parent`, `runc`이 아닌 `runtime`, `gpus`와 `deploy.resources`의 `devices` | `privileged` (서비스 이름) |
| 루프백·사설 주소가 아닌 곳에 여는 포트 (주소를 적지 않았거나 `0.0.0.0`·`::`처럼 모든 주소를 뜻하는 표기, 공인 주소). docker가 연 포트는 ufw 같은 방화벽보다 앞에서 열립니다. `127.0.0.1:8080:80`, `10.0.0.5:8080:80`처럼 루프백·사설 주소를 적은 포트는 받습니다. 호스트 포트를 적지 않은 포트(`"80"`)는 docker가 고른 포트로 열리므로 `"*"`로만 허락됩니다 | `ports` (호스트 쪽 포트 번호, 전부는 `"*"`) |
| `external`로 붙이거나 `network_mode`에 이름을 적은 바깥 네트워크, `name`이 이 프로젝트의 것(`<프로젝트>_<네트워크>`)이 아닌 네트워크. 그 네트워크의 다른 컨테이너(리버스 프록시 등)에 닿게 됩니다 | `networks` (네트워크 이름) |
| `oom_score_adj` 음수, `oom_kill_disable` (메모리가 모자랄 때 호스트 프로세스보다 오래 살아남습니다) | `privileged` (서비스 이름) |
| `json-file`·`local`·`journald`·`none`이 아닌 로그 드라이버, 로그를 다른 곳으로 보내는 주소 옵션(`syslog-address` 등) | `host` (서비스 이름) |
| `scale`·`deploy.replicas`가 20을 넘는 것 | 허락하지 않습니다 |
| 쓰기로 물린(`driver_opts`로 묶은 볼륨도 같습니다) 폴더 안의 경로를 다른 서비스나 빌드가 다시 쓰는 것. `binds`로 허락한 폴더와, 앞 배포의 컨테이너가 지금 물고 있는 폴더도 봅니다. 그 컨테이너가 경로 중간을 심볼릭 링크로 바꿔 두면 다음에 docker가 호스트의 다른 곳을 읽습니다. 따로 두거나 쓰는 쪽을 `:ro`로 물리세요 | 허락하지 않습니다 |
| 다른 스택이나 signet 밖에서 쓰는 compose 프로젝트 이름(`name`). 그 프로젝트의 컨테이너를 덮어쓰게 됩니다 | 허락하지 않습니다 |
| 호스트의 `network_mode`·`pid`·`ipc`·`userns_mode`·`cgroup`·`uts`, 이름이 `host`인 네트워크, 다른 컨테이너에 붙기(`container:`, `external_links`), `build.network = "host"` | `host` (서비스 이름) |
| 배포 폴더 밖의 빌드 컨텍스트·`additional_contexts`·`dockerfile`(원격 컨텍스트에 적은 절대 경로도 같습니다), `cwd://`처럼 signet이 모르는 주소 | 허락하지 않습니다 |
| 네트워크의 `ipam`에 적은 사설 대역(10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, fc00::/7)이 아닌 `subnet`, `ipam`의 `driver`·`options`. 대역을 적은 네트워크는 호스트가 그 주소로 보내는 것을 받게 됩니다 | 허락하지 않습니다. 서버에서 직접 만들어 `external`로 붙이세요 |
| `provider` 서비스 (호스트에서 프로그램을 실행합니다) | 허락하지 않습니다 |
| `bridge`·`overlay`·`none`(`null`) 말고 네트워크 드라이버, `mtu`·`enable_icc` 말고 네트워크의 `driver_opts`, `local`이 아닌 볼륨 드라이버, `registry`·`inline`·`gha`·`local` 말고 빌드 캐시 | 허락하지 않습니다. 서버에서 직접 만들어 `external`로 붙이세요 |
| 모르는 항목 (`models`, 옛 표기 `net`·`volume_driver` 등) | 허락하지 않습니다 |

```toml
[stacks.myapp.allow]
binds = ["/srv/myapp-data"]         # 이 경로와 그 아래
cap_add = ["NET_BIND_SERVICE"]
ports = [80, 443]                   # 모든 주소에 여는 포트
networks = ["proxy"]                # external 로 붙이는 네트워크
```

걸리면 배포 기록에 무엇이 어느 서비스에서 걸렸는지 나옵니다. 앱에서 추가한 스택에는 허락 목록이 없습니다. 필요하면 그 스택을 `projects.toml`로 옮겨 적으세요. Dockerfile의 `RUN`은 빌드 샌드박스 안에서 돌므로 검사하지 않습니다.

알아 둘 것이 몇 가지 있습니다.

- 검사를 통과한 설정은 `/var/lib/signet/deploy-home/<스택>.compose.json`(root만 읽음)에 그대로 적어 두고, 빌드부터 배포 후 단계까지 compose는 이 파일만 읽습니다. 검사한 뒤에 배포 폴더의 compose 파일이나 `.env`가 바뀌어도(배포 폴더를 물고 있는 컨테이너가 고쳐 써도) 올라가는 것은 검사한 설정입니다. `.env`도 검사할 때 한 번만 읽어 그 사본(`<스택>.env`, root만 읽음)을 쓰므로, 나중에 `COMPOSE_PROJECT_NAME`이 바뀌어도 다른 스택의 컨테이너를 건드리지 않습니다. 그래서 `.env`는 심볼릭 링크가 아닌 보통 파일이어야 합니다. 설정 파일에는 `.env` 값이 풀려 들어가 있고, `env_file`은 경로로 남아 올릴 때 compose가 읽습니다.
- compose 파일에서 쓸 수 있는 변수는 서버의 `.env`에 적은 것뿐입니다. `SIGNET_COMMIT` 같은 배포 변수는 compose에 넘기지 않습니다. 검사할 때와 올릴 때 파일의 내용이 달라지지 않게 하려는 것입니다.
- `signet.config.toml`의 `[deploy] before`·`after`에 적은 서비스는 compose 파일에 있는 서비스여야 합니다.
- `env_file`이 읽는 경로는 `docker compose config --no-env-resolution`을 아는 compose에서만 검사합니다. 모르는 옛 버전이면 배포 기록에 검사하지 못했다고 남깁니다.
- 스택끼리는 가르지 않습니다. 다른 스택의 볼륨이나 네트워크를 `external`로 붙이는 것, 다른 스택이 쓰는 이미지 이름으로 빌드하는 것은 막지 않습니다. 서로 믿지 못하는 프로젝트라면 서버를 나누세요.

### 실패한 배포는 되돌립니다

배포가 실패하면 반영했던 파일을 이전 배포본으로 되돌립니다(`파일 되돌림` 단계). 새 커밋이 더한 파일도 지워서, 배포 폴더는 마지막으로 성공한 커밋과 같아집니다. 이전 배포본이 없는 첫 배포는 되돌릴 것이 없어 새 커밋의 파일이 그대로 남습니다. 원인을 고쳐 다시 올리거나 재배포를 요청하면 그 폴더에서 이어서 배포하고, 앞 커밋에만 있던 파일은 지웁니다. 되돌리기가 실패하면 기록에 `되돌리지 못함`이 남습니다.

컨테이너까지 되돌리려면 스택에 `rollback = true`를 적습니다. 배포 전에 도는 컨테이너들의 이미지를 붙잡아 두었다가, 실패하면 그 이미지로 다시 올립니다(`컨테이너 되돌림` 단계). 기본은 꺼져 있습니다. `[deploy] before`의 마이그레이션이 이미 돌았다면 옛 코드가 새 스키마와 맞지 않을 수 있기 때문입니다. 되돌릴 수 있는 마이그레이션만 쓰는 프로젝트에서 켜세요.

### 서명 키와 계정

- **새 서명 키는 전부 관리자가 승인합니다.** 이 서버의 첫 키 말고는 예외가 없고, 끌 수 없습니다. 요청한 키는 대기 목록에 들어가고 `signer_pending` 알림이 옵니다. 앱에서 [서명한 승인](#서명한-승인)을 하거나 서버의 `sudo signet approve-signer <이름>`으로 승인해야 그 키로 서명한 커밋이 배포됩니다.
- **키를 빼려면** `sudo signet remove-signer <이름 또는 지문>`입니다. 이름이 같은 키가 둘이면(PC를 바꾸며 같은 이름으로 등록한 경우) 지문으로 골라야 합니다. 뺀 키는 `/etc/signet/revoked_signers`에 올라가고, 허용 목록에 다시 들어가더라도 그 키의 서명은 받지 않고, 다시 등록할 수도 없습니다. 앱의 관리 화면에서 관리 계정이 뺄 수도 있습니다. 조회 토큰만 빼려면 `sudo signet revoke-token <기기>`, 지금 상태는 `sudo signet list-signers`로 봅니다.
- **앱의 요청은 계정의 역할이 정합니다.** 재배포와 일시정지는 `deployer` 이상, 스택 추가·제외와 되돌리기는 `admin`입니다([계정 역할](#계정-역할)). 관리 계정(`admin`)은 늘 OTP를 확인한 세션이어야 하고, 다른 계정은 OTP를 켠 계정에만 묻습니다(OTP 필수인 서버에서는 모두 필요합니다). 원격으로 제외할 수 있는 것은 원격으로 추가한 스택뿐이고, 서버에서 적은 스택까지 다루려면 `[remote_stacks] manage_all = true`를 적습니다.
- **모든 커밋의 서명을 요구하려면** 스택에 `require_signed = "all"`을 적습니다. 기본은 끝 커밋만 봅니다. 끝 커밋에 서명한 사람이 그 안의 변경 전체를 보증한다는 뜻입니다. 남의 서명 없는 커밋을 병합하면 그 내용도 보증한 것이 됩니다.

### 로그인 시도

- 틀린 시도는 주소당 10분에 5번, 계정당 20번까지입니다. 이미 등록한 PC의 앱은 자기 조회 토큰을 같이 보내므로 계정 단위 제한에 걸리지 않습니다. 남이 틀린 비밀번호를 계속 보내도 주인의 PC에서는 로그인됩니다.
- 틀린 시도가 3번 쌓이면 `login_failed` 알림이 옵니다(같은 대상은 10분에 한 번).
- 비밀번호는 맞았는데 OTP가 3번 이어서 틀리면 `otp_failed`(긴급) 알림이 옵니다. 비밀번호가 새어 나갔다는 뜻일 수 있습니다. 5번 이어지면 그 계정의 OTP 확인을 10분 잠그고, 잠글 때마다 두 배로 늘려 하루까지 갑니다.

### 창구에 닿는 길

- 창구는 IPv4로만 듣습니다. `listen`과 `signet init`의 `--listen`, `--proxy-ip`에는 IPv4 주소를 적습니다.
- 창구는 `X-Forwarded-For`를 **이 서버 자신과 `[ops] trusted_proxies`에 적은 주소**가 붙였을 때만 믿습니다. 프록시가 컨테이너라면 그 주소를 꼭 적으세요. 적지 않으면 모든 요청이 프록시 주소 하나로 세어져 시도 제한이 한꺼번에 걸립니다.
- systemd의 `IPAddressAllow`와 방화벽도 그 프록시 주소 하나로 좁히세요. 대역 전체를 열면 같은 docker 네트워크의 다른 컨테이너가 프록시의 제한을 건너뛰고 창구에 직접 닿습니다.

```toml
[ops]
listen = "172.17.0.1:3300"
trusted_proxies = ["172.17.0.5"]    # 리버스 프록시 컨테이너의 고정 주소
```

### 배포 기록에 담기는 것

- 배포 폴더 `.env`의 값(8자 이상)과 같은 문자열은 배포 기록에서 `***`로 가립니다. 값 뒤에 ` # 주석`이 있으면 주석을 뗀 값도 가립니다.
- 배포가 실패했을 때 붙이는 컨테이너 로그는 앱의 출력이라 무엇이 찍힐지 모릅니다. 그래서 창구로 나가는 배포 기록에 싣지 않고 `/var/lib/signet/deploy-private/<배포 id>.log`(root만 읽음)에 둡니다. 앱에서도 보고 싶으면 `[ops] expose_container_logs = true`를 적습니다.
- 배포 로그는 90일, 배포 기록은 1000건을 남깁니다. `[retention] deploy_logs_days`(1~3650), `deploys_keep`(20~100000)으로 바꿉니다.

## 배포가 처리되는 과정

배포를 켜 둔 뒤 서버 안에서 무슨 일이 일어나는지 적은 절입니다. 설치만 할 때는 건너뛰어도 되지만, 배포가 생각대로 되지 않을 때 여기를 보면 대개 까닭이 나옵니다.

### 언제 도나

`signet-deploy.timer`가 앞의 실행이 끝나고 30초 뒤에 다시 돕니다. 한 번 돌 때 스택을 차례로 하나씩 봅니다. 그래서 한 스택의 배포가 길어지면 다른 스택은 그동안 기다립니다.

기다리지 않게 하려면 `projects.toml`에 함께 돌릴 수를 적습니다.

```toml
[deploy]
parallel = 2        # 스택 2개까지 함께 배포합니다 (1~8, 기본 1)
```

- 스택마다 프로세스를 따로 띄워 그 수만큼 함께 돌립니다. 배포가 도는 동안에도 다른 스택을 30초마다 다시 살피므로, 긴 배포 중에 올라온 다른 스택의 커밋이 그 배포가 끝나기를 기다리지 않습니다.
- 어느 쪽이든 한 스택은 한 번에 하나만 배포됩니다. 손으로 돌리는 배포(`run.py deploy --stack … --force`)는 그 스택이 배포 중이면 끝나기를 기다렸다가 돕니다.
- 빌드가 겹치면 그만큼 메모리와 CPU를 더 씁니다. 작은 서버에서는 1로 두는 편이 낫습니다. 기본을 1로 둔 까닭입니다.
- 서명, 이력, CI, 승인, 정책 검사는 스택마다 전과 똑같이 합니다. 달라지는 것은 순서뿐입니다.
- 이름 없는 이미지 정리(`docker image prune`, compose가 빌드한 것만)는 배포마다 하지 않고, 그 주기의 배포가 모두 끝난 뒤 한 번 합니다. 다른 스택이 빌드하는 도중의 이미지를 지우지 않게 하려는 것입니다. 손으로 돌리는 배포가 남아 있으면 다음 주기로 미룹니다.

### 판정 순서

스택마다 아래 순서로 확인하고, 걸리는 곳에서 멈춥니다.

| 순서 | 보는 것 | 걸리면 |
|---|---|---|
| 1 | 스택이 `enforce`인가 | 아무 일도 하지 않습니다 |
| 2 | [멈춰 둔 스택](#일시정지와-재개)인가 | 아무 일도 하지 않습니다. 재개하면 그때의 끝 커밋부터 봅니다 |
| 3 | 끝 커밋이 지금 배포본과 같거나, 이미 결론을 낸 커밋인가 | 아무 일도 하지 않습니다 |
| 4 | `deploy_dir`이 있는가, `require`의 파일이 있는가, 배포 절차 파일이 root 소유이고 남이 쓸 수 없는가 | `failed` · `설정` |
| 5 | 끝 커밋의 서명을 **지금 다시** 확인합니다. 검증 부품이 내린 판정을 그대로 믿지 않습니다. 스택에 `signers`를 적었으면 그 서명자인지도 봅니다 | `rejected` · `서명` |
| 6 | 끝 커밋이 지금 배포본의 후속 커밋인가 | `rejected` · `이력` |
| 7 | `ci_workflow`가 통과했는가 | 기다리거나 `skipped` · `CI` |
| 8 | `approval = "required"`인 스택이면(`"merges"`면 GitHub 병합으로 받은 커밋만) 승인됐는가 | 기다리거나 `skipped` · `승인` |
| 9 | 실행 | |

두 가지는 따로 짚어 둡니다.

서명은 **브랜치 끝 커밋**만 봅니다. 서명 없는 커밋 여러 개 위에 서명한 커밋(병합 커밋 포함)을 올리면, 끝 커밋의 서명으로 전체가 배포됩니다.

그리고 **한 커밋에는 결론을 한 번만 냅니다.** 실패, 거부, 건너뜀으로 끝난 커밋을 자동으로 다시 시도하지 않습니다. 새 커밋이 올라오면 그 커밋을 봅니다.

### CI 기다리기

`ci_workflow`를 적은 스택은 그 커밋의 push로 돈 워크플로 실행 결과를 GitHub에 물어봅니다.

| CI 상태 | 처리 |
|---|---|
| 통과 | 배포합니다 |
| 실패 | `skipped` (`CI 실패 (ci.yml)`) |
| 도는 중 | 다음 주기에 다시 묻습니다. 60분이 지나면 `skipped` (`CI 대기 시간 초과`) |
| 실행이 없음 | 15분이 지나면 `skipped` (`CI 실행 없음`). 그 워크플로가 돌지 않는 변경으로 봅니다 |
| 알 수 없음 (토큰 없음·만료) | 도는 중과 같이 기다리다가 60분 뒤 `skipped` (`CI 상태 확인 불가`) |

CI 결과는 품질을 확인하는 용도입니다. 배포를 허락하는 것은 어디까지나 서명입니다.

### 실행 단계

배포 번호(`<시각>-<스택>`)를 정하고 `deploy_started` 사건을 낸 다음, 아래를 차례로 합니다. 하나라도 실패하면 거기서 멈추고 결과는 `failed`가 됩니다.

| 단계 | 하는 일 |
|---|---|
| `체크아웃` | root 보관소에서 그 커밋의 파일을 `/var/lib/signet/stage/<스택>`에 풉니다. `export-subst`를 적은 파일의 `$Format:…$`은 채우지 않습니다. 병합 커밋의 제목과 작성자는 서명된 내용이 아니기 때문입니다 |
| `프로젝트 설정` | 푼 파일의 `signet.config.toml`을 읽어 검사합니다. 틀렸을 때만 기록에 나옵니다 |
| `파일 동기화` | 푼 파일을 배포 폴더에 반영합니다 ([아래](#파일이-반영되는-방식)) |
| 배포 절차의 단계들 | 정해진 절차 또는 서버 스크립트. `::step::` 줄마다 단계 하나입니다 |

다 끝나면 `deploy_succeeded` 사건을 내고 그 커밋을 지금 배포본으로 적습니다.

### 정해진 절차 (compose)

`template = "compose"`인 스택은 `templates/compose.sh`가 배포 폴더에서 아래 일을 합니다.

| 단계 | 명령 | 비고 |
|---|---|---|
| `Compose 설정 확인` | compose 파일이 있는지 보고 `docker compose config --services` | 없으면 실패 |
| `이미지 빌드` | `docker compose build` | |
| `배포 전: <이름>` | `docker compose run --rm -T <서비스> <명령>` | 저장소의 `[deploy] before`. 새 이미지로 한 번 실행합니다. DB 마이그레이션을 넣는 자리입니다 |
| `컨테이너 교체·확인` | `docker compose up -d` → 옛 이미지로 남은 컨테이너 다시 만들기 → `docker compose up -d --wait` | 모든 컨테이너가 실행되고, `healthcheck`가 있는 서비스는 `healthy`가 될 때까지 기다립니다(기본 180초). 안 되면 `docker compose ps -a`를 기록에 남기고 실패합니다. 컨테이너마다 로그 끝 200줄은 root만 읽는 파일(`deploy-private/<배포 번호>.log`)에 두고 기록에는 그 경로만 적습니다. `[ops] expose_container_logs = true`면 끝 60줄을 기록에 바로 싣습니다([배포 기록에 담기는 것](#배포-기록에-담기는-것)) |
| `배포 후: <이름>` | `docker compose exec -T <서비스> <명령>` | 저장소의 `[deploy] after`. 올라온 컨테이너 안에서 실행합니다 |
| `이미지 정리` | `docker image prune -f --filter label=com.docker.compose.project=<프로젝트>` | 성공하든 실패하든 마지막에 돕니다. 그 스택이 빌드하다 남긴 이름 없는 이미지만 지웁니다. `projects.toml`에 `[deploy] prune_images = false`를 적으면 돌지 않습니다(저장소의 `signet.config.toml`이 아닙니다) |

헬스체크는 저장소의 compose 파일이나 Dockerfile이 정합니다. signet은 docker의 판정을 따를 뿐입니다.

`[deploy]`의 단계는 **그 스택의 컨테이너 안에서만** 돕니다. 저장소에 든 스크립트를 서버에서 직접 실행하는 일은 없습니다. 호스트에서 해야 하는 일이 있으면 서버 스크립트 방식을 쓰세요. 반대로 서버 스크립트를 쓰는 스택에서는 저장소의 `[deploy]`를 쓰지 않고, 기록에 그렇게 남깁니다.

`Compose 설정 확인` 앞에는 `정책 검사` 단계가 있습니다. compose가 호스트에 손을 뻗는 설정(특권, 배포 폴더 밖의 경로 마운트 등)을 서버가 허락한 것만 통과시킵니다([보안 설정](#compose-정책-검사)). 실패한 배포는 반영한 파일을 이전 배포본으로 되돌립니다.

### 파일이 반영되는 방식

root 소유 보관소에서 커밋을 꺼내 임시 폴더에 풀고, 배포 폴더에는 **그 폴더 주인의 권한**으로 덮어씁니다(`rsync`, 내용이 다른 파일만). 배포 폴더 안에서 git을 실행하지 않습니다.

지우는 것은 **이전 배포본에 있었고 새 커밋에서 없어진 파일**뿐입니다. 이름을 바꾼 파일의 옛 이름도 지웁니다. 배포 폴더에만 있는 자료(업로드된 파일, 백업 등)는 그대로 둡니다.

폴더였던 경로가 새 커밋에서 파일로 바뀌면 옛 폴더를 비우고 바꿉니다. 그 폴더에 저장소에 없는 자료가 있으면 지우지 않고 `파일 동기화`에서 실패합니다. 서버에서 그 자료를 옮긴 뒤 다시 배포하세요.

`.env`, compose override 파일, `.git`, `.github`는 저장소에 있더라도 반영하지 않습니다.

### 결과와 기록

| 결과 | 뜻 | 사건 |
|---|---|---|
| `succeeded` | 모든 단계를 통과했습니다 | `deploy_started`, `deploy_succeeded` |
| `failed` | 단계 하나가 실패했습니다. 파일을 반영한 뒤였다면 이전 배포본으로 되돌립니다. 첫 배포였거나 되돌리지 못했으면 새 커밋의 파일이 남습니다 | `deploy_failed` (critical) |
| `rejected` | 서명 또는 이력 조건에 걸렸습니다. 파일에는 손대지 않았습니다 | `deploy_rejected` (critical) |
| `skipped` | CI 실패, 시간 초과, 실행 없음. 승인이 거부됐거나 기한 안에 승인받지 못했을 때도 여기에 듭니다 | `deploy_skipped` |

기록은 아래 파일들에 남습니다.

| 기록 | 위치 |
|---|---|
| 배포 목록 (한 줄에 하나) | `/var/lib/signet/state/deploys.jsonl`. 창구의 `GET /deploys` |
| 배포 로그 (명령의 출력 전체) | `/var/lib/signet/state/deploy-logs/<배포 번호>.log`. 창구의 `GET /deploys/{id}` |
| 스택의 지금 상태 | `/var/lib/signet/state/deploy/<스택>.json` (`deployed_commit`, `attempt`, `result`, `waiting`) |
| 사건 | `/var/lib/signet/state/events.jsonl`. 창구의 `GET /events` |

### 실패했을 때

실패한 커밋은 다시 시도하지 않습니다. 지금 배포본은 **마지막으로 성공한 커밋**으로 남습니다. 다시 배포하는 방법은 둘입니다.

- 고쳐서 다시 올립니다. 고친 커밋을 서명해서 push하면 그 커밋을 새로 판정합니다. 보통은 이 방법을 씁니다.
- 같은 커밋을 다시 돌립니다. 서버에서 `run.py deploy --stack <이름> --force`를 실행합니다. 커밋이 아니라 서버 쪽 문제(빠진 `.env`, 디스크 부족 등)였을 때, 그것을 고친 뒤에 씁니다. 앱의 재배포 요청도 같은 용도인데, 이쪽은 실패나 건너뜀으로 끝난 끝 커밋을 서명·이력·CI 확인부터 한 번 더 시도하게 합니다.

배포 도중에 서버가 꺼졌다면 다음 주기에 그 배포를 실패(`중단`)로 기록하고 `배포 중단` 사건(critical)을 냅니다. 저절로 다시 돌리지는 않습니다. 앱의 재배포, 또는 위의 `--force`로 다시 배포해 주세요. 그 사이에 새 커밋이 올라왔다면 그 커밋은 평소대로 배포됩니다. 꺼진 배포가 더한 파일이 새 커밋에 없으면 다음 배포가 지웁니다.

### 되돌리기

배포는 성공했는데 서비스가 이상하다면 `sudo signet rollback-stack <스택>`을 씁니다. 성공한 적이 있는 최근 배포본 가운데서 고르고, 서명을 다시 확인한 뒤 되돌리고, 그 스택을 같이 멈춥니다([이전 배포본으로 되돌리기](#이전-배포본으로-되돌리기)).

그 목록에 없는 커밋으로 가야 할 때는 손 배포를 씁니다. 서명·이력·CI를 보지 않는, root가 직접 판단하는 길입니다.

```bash
sudo python3 -I -B /usr/local/lib/signet/run.py deploy --stack myapp --force --commit <40자 커밋 번호> --pause
```

그 브랜치에 push된 적이 있는 커밋만 됩니다.

`--pause`는 배포한 뒤 그 스택을 멈춥니다. 붙이지 않으면 **`enforce`인 스택은 다음 주기에 브랜치 끝 커밋을 다시 배포합니다.** 끝 커밋이 되돌린 커밋의 후속 커밋이라 조건에 맞기 때문입니다. 고친 커밋이나 되돌리는 커밋(revert)을 서명해서 올린 뒤 `sudo signet resume-stack <스택>`으로 재개하세요.

## 프로젝트 저장소에서 일하는 방식

배포되는 프로젝트 쪽에서 알아 둘 것을 모았습니다.

### 저장소가 갖출 것

- 정해진 절차를 쓰려면 저장소 최상위에 compose 파일이 있어야 합니다.
- 서버마다 다른 값은 compose 파일에 변수로 적고, 값은 서버 배포 폴더의 `.env`에 둡니다. `.env`는 저장소에 있더라도 반영하지 않습니다.
- "떴다"고 말할 수 있는 조건은 compose의 `healthcheck`에 적습니다. signet은 그것이 통과할 때까지 기다립니다.
- 배포 전후에 돌릴 단계(마이그레이션 등)가 있으면 [signet.config.toml](#저장소의-signetconfigtoml)에 적습니다.
- 호스트에 손을 뻗는 설정은 서버에서 허락해 두어야 통과합니다([compose 정책 검사](#compose-정책-검사)).

### 브랜치 끝은 서명한 커밋으로

서버는 브랜치 끝 커밋의 서명을 봅니다. 그래서 감시하는 브랜치에 마지막으로 올라가는 커밋은 등록된 키로 서명한 것이어야 합니다.

**PR은 GitHub의 병합 단추(merge commit)나 로컬에서 병합합니다.** GitHub가 만든 병합 커밋은 등록된 키로 서명한 것이 아니지만, 서버가 병합을 다시 계산해 같으면 받습니다([GitHub에서 병합하기](#github에서-병합하기)). squash와 rebase 병합은 GitHub가 내용을 새로 만들어 `untrusted`나 `none`으로 판정되고 거부됩니다. 병합 받기를 끈 스택(`accept_merges = false`)은 로컬에서 병합해서 올리세요.

```bash
git switch main && git pull --ff-only
git merge --no-ff feature        # 병합 커밋이 내 키로 서명됩니다
git push origin main
```

PR의 커밋이 대상 브랜치에 들어오면 GitHub가 그 PR을 병합된 것으로 닫아 줍니다. 앞으로 감기(fast-forward)로 끝나는 병합이라면 끝 커밋이 이미 서명돼 있는지만 보면 됩니다.

**거부된 뒤에는 서명한 커밋을 하나 더 올립니다.** 한 커밋에는 결론을 한 번만 내므로, 거부된 커밋을 그대로 두고 기다려도 달라지지 않습니다. 내용을 바꿀 것이 없으면 빈 커밋(`git commit --allow-empty`)이어도 됩니다.

끝 커밋에 서명하는 것은 그 아래의 변경 전체를 보증한다는 뜻입니다. 모든 커밋에 서명을 요구하려면 스택에 `require_signed = "all"`을 적습니다([서명 키와 계정](#서명-키와-계정)).

### GitHub에서 병합하기

GitHub의 병합 단추(Create a merge commit)로 만든 병합 커밋도 받습니다. 기본으로 켜져 있고, 스택에 `accept_merges = false`를 적으면 끕니다. 서버는 GitHub를 믿지 않고 병합을 직접 다시 계산합니다.

- 병합 커밋의 부모가 정확히 둘이어야 합니다.
- 부모 둘이 모두 믿을 수 있는 커밋이어야 합니다. 허용된 키로 서명한 커밋, 이미 배포된 내용(지금 배포본이나 그 조상), 또는 같은 규칙으로 받을 수 있는 병합 커밋입니다. PR의 "Update branch" 단추가 만든 병합도 이렇게 풀립니다.
- 둘 가운데 적어도 하나는 서명으로 믿게 된 커밋이어야 합니다.
- `git merge-tree`로 두 부모를 다시 합친 결과가 그 병합 커밋의 내용과 똑같아야 합니다. 충돌을 손으로 푼 병합이나 다른 변경을 섞은 병합은 받지 않습니다.

받으면 서명 칸에 "GitHub 병합"이 표시되고, 서명자는 합친 커밋(보통 PR의 끝 커밋)에 서명한 사람입니다. squash와 rebase 병합은 새 커밋을 만들어 다시 계산할 수 없으므로 받지 않습니다. GitHub 저장소 설정에서 "Allow merge commits"만 켜 두세요. git 2.38 이상이 필요하고, 그보다 낮으면 병합 커밋은 전처럼 거부됩니다.

`require_signed = "all"`과 같이 쓰면 범위 안의 병합 커밋은 이 규칙으로, 나머지(PR의 커밋들)는 서명으로 봅니다.

GitHub에 쓸 수 있는 사람은 서명은 됐지만 아직 내보낼 생각이 없던 커밋을 병합 단추로 합칠 수 있습니다. 앱의 "커밋 자동 서명"은 git 전역 설정이라, 켜 두면 작업 중인 브랜치의 커밋도 서명돼 있습니다. 그래서 병합으로 받은 커밋은 `병합 확인` 사건(`commit_seen`)을 주의(warning)로 내고, 병합 커밋 제목에서 읽은 PR 번호를 붙입니다. 앱에는 Windows 알림으로 뜹니다. 걱정되는 스택은 `approval = "merges"`로 병합으로 받은 배포만 [승인](#관리자의-승인을-받도록-하기-선택)을 받게 하거나 `accept_merges = false`로 끕니다.

### 이력을 다시 썼을 때

강제 푸시(rebase, amend, 이력 정리)로 브랜치의 이력을 바꾸면 `강제 푸시 감지` 사건(critical)이 나고, 새 끝 커밋은 `rejected` · `이력`("배포본(…)의 후속 커밋이 아님")으로 거부됩니다. 서버가 기억하는 배포본이 새 이력에 없기 때문에, 그 뒤에 무엇을 올려도 같은 까닭으로 거부됩니다.

의도한 것이 맞다면 앱의 스택 화면에서 "이력 이어 받기…"를 누릅니다. 이 PC의 서명 키로 "이 스택의 이 커밋을 새 기준으로 받는다"는 승인에 서명해 보내면, 다음 배포 주기에 그 커밋이 배포되고 새 기준이 됩니다. `deployer` 이상의 계정이 할 수 있고, 스택에 `signers`가 있으면 그 안의 키여야 합니다. 서명, `require_signed`, CI, 배포 승인은 평소처럼 봅니다. 승인은 그 커밋 하나에 24시간 동안만 쓰입니다.

앱을 쓸 수 없으면 서버에서 그 스택을 한 번 손으로 배포합니다. 이쪽은 서명 확인까지 건너뛰는 root의 판단입니다.

```bash
sudo python3 -I -B /usr/local/lib/signet/run.py deploy --stack myapp --force
```

앱의 "재배포…"는 실패하거나 건너뛴 배포만 다시 시도하므로 이 경우에는 쓸 수 없습니다. 의도하지 않은 강제 푸시였다면 이어 받지 말고 저장소부터 살펴보세요. 누군가 옛 버전으로 되돌려 놓으려 한 것일 수 있습니다.

### 브랜치 여러 개

한 저장소의 `main`과 `dev`를 다른 폴더에 올리려면 스택을 둘 적습니다. 배포 키는 저장소에 하나면 됩니다. 배포 전후 단계가 브랜치마다 다르면 `signet.config.toml`의 `[branch.<브랜치>.deploy]`에 다른 항목만 다시 적습니다.

## 저장소의 signet.config.toml

정해진 배포 절차 사이에 끼울 단계는 프로젝트 저장소 최상위의 `signet.config.toml`에 둡니다. 없어도 됩니다. 없으면 compose 파일을 그대로 빌드해 올립니다. signet이 저장소에서 읽는 설정은 이 `[deploy]`가 전부입니다. 이 파일은 **서명한 커밋에 든 값만** 적용됩니다.

```toml
[deploy]                    # 정해진 절차에 끼울 단계
before = [ { service = "api", run = "node dist/migrate.js", name = "마이그레이션" } ]
after  = [ { service = "api", run = "node dist/warm.js" } ]
optional = ["mailer"]       # 끝나도 되는 서비스. 준비 대기에서 뺍니다
wait_timeout = 180          # 컨테이너가 준비되기를 기다리는 한도(초, 30~900)

[branch.dev.deploy]         # 브랜치마다 다르면 그 항목만 다시 적습니다
after = []
```

- `run`은 셸을 거치지 않습니다. 셸이 필요하면 `run = ["sh", "-c", "…"]`처럼 목록으로 적습니다.
- `before`와 `after`는 각각 8개까지 적을 수 있습니다. `name`을 적지 않으면 `<서비스>: <명령 이름>`이 단계 이름이 됩니다.
- 형식이 틀리면 그 배포는 `failed`(`프로젝트 설정`)로 끝납니다. 이때는 파일을 아직 반영하지 않은 상태입니다.
- `[deploy]`와 `[branch.<브랜치>.deploy]` 밖의 표는 읽지 않습니다. 주소와 헬스체크는 여기에 적지 않습니다. 주소는 [서버의 프록시](#주소-열기-리버스-프록시)에, 헬스체크는 compose 파일에 적습니다.

전체 규칙은 [명세 6.7](../docs/ops-api-spec.md)에 있습니다. 새 프로젝트를 시작할 때는 [docs/examples/shop/](../docs/examples/shop/)의 틀(`compose.yaml`, `.env.example`, `signet.config.toml`)을 가져다 쓰세요. 서버마다 다른 값이 전부 `.env`로 빠져 있어서, 같은 저장소가 어느 서버에서나 고치지 않고 올라갑니다.

## 주소 열기 (리버스 프록시)

**signet은 주소를 열지 않습니다.** 도메인, HTTPS 인증서, 경로 규칙은 서버의 리버스 프록시(Caddy, nginx, Traefik 등)가 맡고, 그 설정은 서버 주인이 직접 관리합니다. signet은 프록시가 무엇인지 모르고, 프록시의 설정을 읽거나 쓰지 않습니다. 프록시가 없는 서버에서도 그대로 동작합니다.

이렇게 나눈 이유는 이렇습니다.

- 서명 확인과 배포는 프록시가 죽어 있어도, 인증서가 만료돼도 돌아야 합니다.
- 어느 주소를 누구에게 열지는 서버의 정책입니다. 저장소의 커밋으로 바뀌지 않게, 서버에 들어온 사람만 바꾸게 둡니다.
- 프록시를 바꾸거나 여러 서버에 같은 저장소를 올려도 signet과 저장소는 손댈 것이 없습니다.

### 프로젝트를 프록시에 붙이는 방법

프록시가 docker 컨테이너라면, 프로젝트의 compose 파일에서 주소를 열 서비스를 프록시와 같은 네트워크에 붙입니다. 네트워크 이름은 서버마다 다르므로 변수로 적고, 값은 배포 폴더의 `.env`에 둡니다(`.env`는 서버에만 있는 파일입니다).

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

바깥 네트워크는 서버가 허락한 것만 [정책 검사](#compose-정책-검사)를 지납니다. 스택 설정에 실제 네트워크 이름을 적습니다. 적지 않으면 배포가 `정책 검사`에서 멈춥니다.

```toml
# /etc/signet/stacks.d/blog.toml
[allow]
networks = ["edge-net"]
```

그다음 프록시 설정에 블록을 더하고 프록시가 다시 읽게 합니다. Caddy라면 이렇습니다.

```
blog.example.com {
	reverse_proxy blog-web:8080
}
```

```bash
docker exec <caddy 컨테이너> caddy validate --config /etc/caddy/Caddyfile   # 먼저 검사
docker exec <caddy 컨테이너> caddy reload   --config /etc/caddy/Caddyfile
```

프록시를 호스트에 직접 설치했다면 서비스의 포트를 `127.0.0.1:<포트>`로 내어 놓고 그 주소로 넘기면 됩니다. 주소를 적지 않고 모든 주소에 여는 포트는 `[allow] ports`에 그 번호를 적어야 지나갑니다. DNS 레코드도 직접 추가합니다.

### 프록시 설정도 서명한 커밋으로 바꾸고 싶다면

프록시 설정을 저장소 하나에 두고 그 저장소를 signet의 스택으로 등록하면 됩니다. 프록시가 compose로 돌고 있으면 정해진 절차로 그대로 배포됩니다. 설정만 바뀐 커밋은 컨테이너를 다시 만들지 않으므로, 다시 읽히는 단계를 저장소에 적어 둡니다.

```toml
# 프록시 저장소의 signet.config.toml
[deploy]
before = [ { service = "caddy", run = "caddy validate --config /etc/caddy/Caddyfile", name = "설정 검사" } ]
after  = [ { service = "caddy", run = "caddy reload --config /etc/caddy/Caddyfile", name = "다시 읽기" } ]
```

`before`는 새 설정 파일을 반영한 뒤, 도는 프록시를 건드리기 전에 새 컨테이너에서 한 번 실행됩니다. 여기서 실패하면 배포가 멈추고 도는 프록시는 옛 설정 그대로입니다. 배포 폴더의 파일도 이전 배포본으로 되돌립니다([실패한 배포는 되돌립니다](#실패한-배포는-되돌립니다)). 다만 첫 배포였거나 되돌리지 못했으면 새 설정 파일이 남으므로, 고친 커밋을 올리기 전에 프록시를 다시 시작하면 뜨지 않을 수 있습니다.

### 배포가 잘 됐는지는 컨테이너가 답합니다

signet은 프록시를 거쳐 주소를 확인하지 않습니다. 배포의 성공·실패는 compose의 `healthcheck`로 판정합니다([정해진 절차](#정해진-절차-compose)). 그러니 "떴다"고 말할 수 있는 조건을 헬스체크에 적어 두세요. 헬스체크가 없는 서비스는 실행만 되면 통과합니다.

주소가 밖에서 열리는지(DNS, 인증서, 경로 규칙)는 배포와 별개로 감시해야 합니다. 인증서 만료일은 `[host] cert_host`를 적으면 signet이 같이 봅니다.

### 앱에 주소 보이기

스택에 `url`을 적으면 앱의 스택 화면에 그 주소가 링크로 나옵니다. 표시만 합니다.

```toml
[stacks.blog]
repo = "you/blog"
deploy_dir = "/srv/blog"
url = "https://blog.example.com"
```

## GitHub 토큰

먼저 오해하기 쉬운 것부터 적습니다. **저장소 내용을 받는 데는 토큰을 쓰지 않습니다.** 그 일은 위에서 만든 배포 키가 합니다. 토큰(fine-grained PAT)은 GitHub API를 읽는 데만 쓰고, 아래 기능을 쓸 때만 필요합니다.

| 기능 | 읽는 것 | 필요한 권한 |
|---|---|---|
| 스택의 `ci_workflow` (CI 통과를 기다림) | 그 커밋의 워크플로 실행 결과 | **Actions: Read-only** |
| 앱의 저장소 목록과 원격 스택 추가 | 토큰 주인의 아이디, 저장소 목록 | Metadata: Read-only (자동으로 붙습니다) |
| 앱에서 브랜치 고르기 | 저장소의 브랜치 목록 | **Contents: Read-only** |

이 기능들을 쓰지 않는다면 이 절은 건너뛰어도 됩니다.

### 발급

1. GitHub 오른쪽 위 프로필 → **Settings** → 왼쪽 맨 아래 **Developer settings** → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**으로 들어갑니다.
2. **Token name**에는 나중에 알아볼 이름을 적습니다(예: `signet-server`). **Expiration**에서 만료일을 정합니다.
3. **Resource owner**는 저장소를 가진 자기 계정으로 둡니다.
4. **Repository access**는 **Only select repositories**를 고르고, 배포할 저장소만 고릅니다.
5. **Permissions → Repository permissions**에서 위 표의 권한만 **Read-only**로 줍니다. 쓰기 권한은 하나도 주지 않습니다. Account permissions는 건드리지 않습니다.
6. **Generate token**을 누르고 나온 값(`github_pat_…`)을 복사합니다. 이 화면을 벗어나면 다시 볼 수 없습니다.

**signet이 토큰의 권한을 점검합니다.** 저장소 목록을 새로 받을 때 쓰기 권한이 섞여 있는지 보고, 있으면 `GitHub 토큰 권한 과다` 알림을 내고 앱 관리 화면의 GitHub 탭에 무엇이 과한지 보여 줍니다. 토큰은 그대로 쓰이니, 알림이 오면 읽기 권한만 있는 토큰으로 바꾸세요. 저장소 목록은 관리 계정이 앱에 로그인할 때와 앱에서 토큰이나 저장소 소유자를 바꿨을 때 새로 받습니다. 같은 토큰은 하루에 한 번까지만 점검하고, 토큰 파일이 바뀌면 다음에 목록을 받을 때 다시 봅니다. 그래서 관리 계정이 로그인하지 않는 동안에는 점검하지 않습니다.

- fine-grained 토큰은 권한을 알려 주는 API가 없어서, 저장소 하나에 내용이 빈 쓰기 요청을 보내 거절되는지로 판단합니다. 요청은 본문이 비어 있어 아무것도 만들지 못합니다. 보는 권한은 Contents, Administration, Actions, Pull requests, Issues, Webhooks, Commit statuses, Deployments의 쓰기입니다. 그 밖의 권한(예: Secrets)과 읽기 권한이 과한지는 알 수 없습니다. 점검은 되도록 비공개 저장소로 합니다. 공개 저장소뿐이면 Issues는 보지 않습니다(자기 공개 저장소에는 권한이 없는 토큰도 빈 이슈 요청이 거절되지 않아 가릴 수 없습니다).
- classic 토큰(`ghp_…`)은 읽기 전용으로 만들 수 없어서 늘 과다로 표시합니다.

GitHub 화면의 메뉴 이름은 가끔 바뀝니다. 위와 조금 다르더라도 fine-grained 토큰을 만들고, 고른 저장소에 읽기 권한만 준다는 점만 맞추면 됩니다.

### 두는 곳

`/etc/signet/gh-token`에 토큰 한 줄만 넣습니다. root만 읽을 수 있게(600) 만듭니다.

```bash
sudo install -o root -g root -m 600 /dev/null /etc/signet/gh-token
sudoedit /etc/signet/gh-token          # 토큰을 붙여 넣고 저장합니다
```

`echo <토큰> > …`처럼 명령줄에 토큰을 직접 적지 마세요. 셸 기록에 남습니다.

관리 계정은 앱의 관리 화면(GitHub 탭)에서 토큰을 바꿀 수도 있습니다. 그때는 `gh_token_changed` 사건이 남습니다.

### 확인

```bash
sudo systemctl start signet-collect
cat /etc/signet/gh-owner               # 토큰 주인의 GitHub 아이디가 나오면 정상입니다
```

수집 부품이 토큰 주인의 아이디를 조회해서 `gh-owner`에 적어 둡니다. 토큰 파일이 바뀌면 다시 조회합니다.

처음 받은 토큰의 주인은 저장소 소유자로 믿습니다. 그 뒤에 **다른 계정의 토큰으로 바꾸면** 새 주인은 믿지 않고 `GitHub 토큰 주인 바뀜`(긴급) 사건을 냅니다. 앱에서 토큰을 바꾸는 데에는 서명이 없기 때문에, 토큰 교체가 서명 없는 소유자 추가가 되지 않게 하려는 것입니다. 새 주인을 믿으려면 앱에서 서명해 소유자로 더하거나, 서버에서 `sudo truncate -s 0 /etc/signet/gh-owner`로 그 파일을 비웁니다(다음 수집이 지금 토큰의 주인을 처음 것으로 적습니다). 파일을 지우지는 마세요. 수집 부품은 이 파일을 새로 만들 권한이 없습니다. 이미 지웠다면 같은 명령이 빈 파일을 다시 만듭니다. 같은 주인의 새 토큰(만료 갱신)은 그대로 됩니다.

토큰이 만료되면 CI 상태가 `unknown`이 됩니다. 그러면 `ci_workflow`를 적은 스택은 60분을 기다린 뒤 배포를 건너뜁니다. 새 토큰을 같은 파일에 덮어쓰면 해결됩니다.

만료는 따로 알려 줍니다. GitHub이 토큰을 거부하면(만료·폐기) `GitHub 토큰 거부됨` 사건(warning)을 한 번 내고, `/status`의 `github.token`이 `rejected`로 바뀝니다. 수집 부품이 6시간에 한 번씩 토큰이 통하는지 물어보므로, 다음 push를 기다리지 않고 알 수 있습니다. 새 토큰을 넣어 다시 통하면 `GitHub 토큰 정상` 사건이 납니다.

저장소 목록에는 이 토큰이 볼 수 있는 저장소만 나옵니다. 그리고 원격 스택 추가는 토큰 주인의 저장소와, 따로 허락한 소유자의 저장소만 받습니다([스택 추가·제외·재배포](#스택-추가제외재배포)).

## 조회 창구 열기

창구는 서버 상태와 배포 기록을 HTTP로 보여 줍니다. 계정을 만들기 전에는 GET만 받습니다. 기본으로는 `127.0.0.1:3300`에서만 듣고, 주소는 `/ops/v1/…`입니다.

### 1. 조회 토큰 발급

창구에 접속할 때 쓰는 토큰입니다. 앞 절의 GitHub 토큰과는 전혀 다른 것이니 섞지 마세요.

```bash
cd /opt/signet/signet-server
sudo ./token.sh add my-pc              # sgt_… 가 한 번만 출력됩니다. 서버에는 해시만 남습니다
sudo ./token.sh list
sudo ./token.sh revoke my-pc
```

앱으로 등록한 기기의 토큰도 같은 파일에 있어 `list`와 `revoke`에 함께 나옵니다. `sudo signet revoke-token <기기>`도 같은 일을 하고, `조회 토큰 폐기` 사건을 남깁니다.

### 2. 서버 안에서 확인

```bash
curl -H "Authorization: Bearer <토큰>" http://127.0.0.1:3300/ops/v1/status
```

### 3. 밖에서 보게 하기

리버스 프록시(HTTPS)에서 `/ops/*`를 창구로 넘깁니다. Caddy라면 이렇게 씁니다.

```
@ops path /ops/*
handle @ops {
	reverse_proxy 127.0.0.1:3300
}
```

조회만 쓸 거라면 `GET`·`HEAD`가 아닌 요청을 프록시에서 끊어 두어도 됩니다(`@write not method GET HEAD` / `respond @write 405`). [계정으로 보내는 요청](#계정과-원격-요청-선택)과 [웹 화면](#웹-화면-선택)을 쓰려면 `POST`도 창구까지 가야 합니다.

조회와 창구가 받는 POST 경로만 넘기고 나머지는 프록시에서 끊어 두기를 권합니다. 어느 기능에 어느 경로가 필요한지는 `sudo signet init`이 보여 주고, 전체 목록은 [명세](../docs/ops-api-spec.md)에 있습니다. 이 블록은 signet이 써 주지 않습니다. 직접 적습니다.

프록시가 컨테이너 안에 있으면 `127.0.0.1`로는 붙을 수 없습니다. 이럴 때는 창구가 그 docker 네트워크의 게이트웨이 주소에서 듣게 하고, 프록시 컨테이너의 주소를 허용해 줍니다. `sudo signet init`이 이 값들을 찾아서 맞춰 줍니다. 손으로 한다면 아래처럼 적습니다. 주소는 docker 기본 브리지의 예이니 자기 네트워크의 값으로 바꿔서 쓰세요(`docker network inspect <네트워크>`로 볼 수 있습니다).

```toml
# /etc/signet/projects.toml
[ops]
listen = "172.17.0.1:3300"
trusted_proxies = ["172.17.0.5"]     # 프록시 컨테이너의 고정 주소
```

```ini
# /etc/systemd/system/signet-ops.service.d/local.conf
[Service]
IPAddressAllow=172.17.0.5
```

대역 전체가 아니라 프록시 주소 하나만 엽니다. 까닭은 [창구에 닿는 길](#창구에-닿는-길)에 있습니다.

```bash
sudo systemctl daemon-reload && sudo systemctl restart signet-ops
curl -H "Authorization: Bearer <토큰>" https://example.com/ops/v1/status
```

응답 형식은 [../docs/ops-api-spec.md](../docs/ops-api-spec.md)에, 응답 예시는 [../docs/examples](../docs/examples/)에 있습니다.

## 계정과 원격 요청 (선택)

[앱](../signet-client/)에서 서명 키를 등록하거나 스택을 다루려면(추가·제외·재배포·일시정지·승인·되돌리기) 요청한 사람이 누구인지 확인할 **계정**이 있어야 합니다. 계정은 signet이 직접 가지고 확인합니다. 다른 프로그램이나 웹 서비스가 필요하지 않습니다.

계정이 없어도 서버는 잘 동작합니다. 그때는 서명 키를 `allowed_signers`에 직접 넣고, 창구는 `token.sh`로 낸 토큰으로 보면 됩니다. 다만 앱은 서명 도구로만 쓰게 됩니다. 앱이 조회 토큰을 받는 길이 계정 등록뿐이기 때문입니다.

### signet에 계정 만들기

`sudo signet init`은 계정이 하나도 없는 서버에 관리 계정 `admin`을 만들어 줍니다. 그 뒤로는 아래 명령으로 만들거나, 관리 계정이 앱의 관리 화면(계정 탭)에서 만듭니다. 명령은 서버에서 root로 실행합니다. 계정은 16개까지 만들 수 있습니다([한도](#한도)).

```sh
sudo signet add-account alice      # 비밀번호를 두 번 묻습니다 (10자 이상)
sudo signet set-otp alice          # 인증 앱에 넣을 키와 주소를 보여 주고, 6자리 코드를 한 번 확인한 뒤 저장합니다
sudo signet list-accounts
```

| 명령 | 하는 일 |
|---|---|
| `signet add-account <이름> [--role <역할>]` | 계정을 만듭니다. 이름은 소문자로 시작, 소문자·숫자·`._-`, 32자까지 |
| `signet set-role <이름> <역할>` | 역할을 바꿉니다 ([계정 역할](#계정-역할)) |
| `signet passwd <이름>` | 비밀번호를 바꿉니다 |
| `signet set-otp <이름>` | OTP를 켭니다. 다시 실행하면 새 키로 바뀝니다 (폰을 바꿨을 때) |
| `signet clear-otp <이름>` | OTP를 끕니다 |
| `signet remove-account <이름>` | 계정과, 그 계정이 등록한 기기의 조회 토큰, 승인을 기다리는 키 등록 요청을 지웁니다 |
| `signet list-accounts` | 계정과 역할, OTP 상태를 보여 줍니다 |

- 계정이 하나라도 있으면 창구가 앱의 요청(`POST /ops/v1/signers`, `/session`, `/stacks`, `/manage/*` …)과 웹 화면의 로그인을 직접 받습니다. 하나도 없으면 창구는 조회(GET)만 받고 나머지에는 404로 답합니다. 창구를 다시 시작할 필요는 없습니다.
- **관리 계정(`admin`)은 OTP가 필수입니다.** 서버 설정과 상관없습니다. OTP를 켜지 않은 관리 계정은 앱에 로그인해 자기 OTP를 켜고 비밀번호를 바꾸는 것만 할 수 있고, 관리 일과 키 등록은 OTP를 켠 뒤에 됩니다. 서버 명령(`sudo signet …`)은 그대로 됩니다. `sudo signet doctor`가 OTP를 켜지 않은 관리 계정을 알려 줍니다.
- 다른 역할에게 OTP는 선택입니다. 켜지 않은 계정은 비밀번호만으로 로그인해서 역할이 허락하는 요청을 보낼 수 있습니다. 켠 계정은 그때마다 6자리 코드도 확인합니다. 새 서명 키는 OTP와 상관없이 늘 승인을 받습니다.
- `set-otp`가 보여 주는 키는 그 화면에서만 볼 수 있습니다. `qrencode`가 설치돼 있으면 QR도 함께 그립니다. 코드가 맞지 않으면 저장하지 않으므로, 잘못 등록해 잠기는 일은 없습니다.
- 비밀번호를 스크립트로 넣으려면 표준 입력으로 한 줄을 줍니다: `echo '…' | sudo signet add-account alice`
- 계정을 만들거나 바꾸면 사건(`account_added` 등)으로 남아 앱에 알림이 갑니다.
- 계정을 만들고 바꾸는 길은 서버의 명령과 앱뿐입니다. 첫 관리 계정은 서버에서 만듭니다. 앱에서는 관리 계정이 계정을 만들고 지우고 역할과 비밀번호를 바꾸며, 누구나 자기 비밀번호를 바꾸고 자기 OTP를 켭니다. [웹 화면](#웹-화면-선택)은 보기만 합니다.
- 앱에서 계정을 만들거나 `admin`으로 올릴 때는 [서명한 승인](#서명한-승인)이 필요합니다. 관리 계정이 남의 비밀번호를 바꾸거나 OTP를 지울 때도, 그 사람이 다른 관리 계정이거나 어느 스택의 배포 승인자면 마찬가지입니다. 그 사람으로 로그인해 그 사람의 일(승인 등)을 하는 길이 되기 때문입니다. 자기 비밀번호와 OTP는 이 길로 바꾸지 못하고, 현재 비밀번호를 확인하는 내 계정 화면에서만 바꿉니다.
- 계정을 지우면 그 계정으로 등록한 기기의 조회 토큰과, 승인을 기다리는 키 등록 요청도 함께 없앱니다.
- 관리 계정의 요청과 OTP가 필수인 서버의 요청은 root 부품도 OTP를 확인한 세션에서 왔는지 다시 봅니다. OTP 필수 여부는 창구와 root 부품이 같은 값(앱에서 고른 값, 없으면 `[ops] web_require_otp`)으로 봅니다.

창구 앞의 프록시는 `/ops/v1/` 아래를 통째로 창구(`[ops] listen`)로 보내면 됩니다. 창구는 믿기로 한 프록시(이 서버 자신과 `[ops] trusted_proxies`에 적은 주소)가 붙인 `X-Forwarded-For`의 마지막 값을 요청한 쪽 주소로 봅니다(기록과 시도 횟수 제한에 씁니다). 그 밖의 상대가 적어 보낸 값은 쓰지 않고, 붙은 주소를 그대로 봅니다. 프록시가 컨테이너라면 그 주소를 적어 두어야 합니다([창구에 닿는 길](#창구에-닿는-길)). 헤더가 여러 줄이면 모두 이어서 마지막 값을 봅니다.

지키는 것은 이렇습니다.

- 비밀번호는 scrypt 해시로, OTP 키는 그대로 `/etc/signet/accounts.json`에 둡니다(root 소유, `signet-ops` 읽기). 창구 프로세스는 이 파일을 읽기만 합니다.
- 틀린 시도는 10분 동안 주소당 5번, 계정당 20번까지입니다. 넘으면 429로 답합니다. IPv6는 주소 하나가 아니라 `/64` 단위로 셉니다. 세는 표(주소 4096개)가 가득 차면 마지막으로 틀린 지 가장 오래된 주소부터 비웁니다. 주소를 많이 가진 쪽이 표를 채워 모든 사람의 로그인을 막지 못하게 하려는 것입니다. 계정마다 세는 한도는 그대로 남습니다. 앱에서 현재 비밀번호를 다시 묻는 곳(비밀번호 바꾸기, OTP 켜기)에서 틀린 것도 같은 표에 셉니다.
- 앱의 관리 세션은 한 계정이 표(기본 8개)의 4분의 1까지만 씁니다. 넘으면 그 계정의 오래된 세션부터 끊깁니다.
- 한 번 받은 OTP 코드는 다시 받지 않습니다. 관리 세션은 10분이고 메모리에만 있습니다.
- 창구가 하는 일은 계정을 확인하고 **요청 파일을 내려놓는 데까지**입니다. 허용 키 목록과 설정은 root 부품(`enroll`)이 요청을 다시 검사해서 고칩니다. 창구 프로세스가 뚫려도 정해진 범위(허락한 소유자의 저장소, 정해진 배포 폴더·절차) 밖의 일은 시킬 수 없고, 서명 없는 커밋은 여전히 배포되지 않습니다. 계정을 만들거나 `admin`으로 올리는 일, 새 키를 허락하는 일은 서명이 있어야 하므로 창구가 뚫려도 되지 않습니다. 자기 비밀번호와 OTP를 바꾸는 일은 root 부품이 현재 비밀번호를 직접 확인하므로, 창구가 남의 계정을 "자기 것"이라며 바꿀 수 없습니다. 뚫린 동안 그 사람이 로그인하면 비밀번호가 새는 것까지는 막지 못합니다. 다만 서명이 필요 없는 관리 요청(관리 계정이나 승인자가 아닌 사람의 비밀번호 재설정, `admin` 밑의 역할 바꾸기 등)은 꾸밀 수 있습니다. 그래서 계정과 키의 변경은 사건으로 알리고, 거부된 요청이 쏟아지면 `requests_flood`(긴급)로 한 번 알립니다. 원격 관리를 꺼 둔 서버(`[ops] remote_admin = false`)에서는 root 부품이 그런 관리 요청을 받지 않습니다.

### 계정 역할

계정마다 할 수 있는 일을 역할로 정합니다. 혼자 쓰는 서버라면 건드릴 것이 없습니다. 역할을 적지 않고 만든 계정과 이 기능이 생기기 전에 만든 계정은 전부 `admin`입니다.

| 역할 | 조회 | 자기 서명 키 등록 | 재배포, 일시정지·재개 | 배포 승인 | 스택 추가·제외, 되돌리기, 앱의 관리 |
|---|---|---|---|---|---|
| `viewer` | ○ | × | × | × | × |
| `deployer` | ○ | ○ | ○ | 승인자로 적힌 스택 | × |
| `admin` | ○ | ○ | ○ | 승인자로 적힌 스택, 승인자를 적지 않은 스택 | ○ |

되돌리기는 `[ops] remote_rollback = true`를 적은 서버에서만, 앱의 관리(계정, GitHub, 서명 키, 설정)는 `[ops] remote_admin = false`로 끄지 않은 서버에서만 됩니다.

```sh
sudo signet add-account bob --role deployer
sudo signet set-role bob viewer
```

- 역할을 바꾸거나 계정을 지우면 **로그인해 있던 세션에도 바로** 반영됩니다. 창구는 세션을 쓸 때마다 계정과 역할을 다시 봅니다.
- 비밀번호나 OTP를 바꾸면 그 계정이 **그 전에 로그인한 앱과 웹의 세션은 모두 끝납니다.** 서버 명령으로 바꿔도 같습니다. 앱에서 자기 것을 바꾼 그 세션만 이어집니다. 기기의 조회 토큰은 그대로이므로, 잃어버린 PC는 토큰과 서명 키를 따로 폐기합니다.
- 역할이 모자란 요청에는 창구가 `403 forbidden`으로 답합니다. 창구를 지난 요청도 root 부품(`enroll`)이 계정 파일을 직접 읽어 한 번 더 확인하고, 모자라면 `stack_rejected`·`signer_rejected`·`approval_rejected`·`admin_rejected` 사건을 냅니다.
- 앱에서 계정을 만들 때는 역할을 꼭 고릅니다. 서버 명령으로 만들 때 역할을 적지 않으면 `admin`입니다.
- 서버 명령으로 마지막 `admin`의 역할을 내리려 하면 한 번 더 묻습니다. 막지는 않습니다. 서버에서 `signet set-role`로 언제든 되돌릴 수 있기 때문입니다. 앱의 관리 화면에서는 마지막 `admin`을 내리거나 지울 수 없습니다.
- `viewer`는 서명 키를 등록할 수 없으므로 앱의 조회 토큰도 받지 못합니다. 웹 화면으로 보게 하거나, 조회 토큰을 따로 발급해 줍니다(`token.sh`).
- 스택 요청, 승인, 서명 키의 등록·승인·거부·제거, 앱의 관리가 낸 사건에는 요청한 계정의 이름(`account`)이 함께 남습니다. 이 이름은 창구가 적어 넘긴 값이라, 창구가 뚫리면 꾸밀 수 있습니다.
- 역할은 서명 위에 더하는 조건입니다. 어떤 역할도 서명 없는 커밋을 배포시키지 못합니다.

### 서명 키 등록

앱이 계정으로 공개 키를 보내면 창구가 계정을 확인하고 요청을 넘깁니다. root 부품은 값을 전부 다시 검사하고, 지문은 직접 계산합니다. 등록할 때마다 `signer_added`(critical) 사건을 냅니다. 허용 키는 8개까지입니다([한도](#한도)에서 바꿉니다).

`viewer` 계정은 등록할 수 없습니다. 이 서버의 첫 키(허용된 키, 승인을 기다리는 키, 폐기한 키가 모두 없는 서버에 `admin` 계정이 보낸 키)가 아니면 새 키는 늘 승인 대기로 들어갑니다([서명 키와 계정](#서명-키와-계정)). 이미 허용된 키로 조회 토큰을 다시 받을 때는 앱이 그 키로 서명한 승인을 붙입니다. 공개 키는 비밀이 아니어서, 키를 가졌다는 증명 없이 토큰을 내주지 않으려는 것입니다. 웹 화면에서는 키를 등록하거나 승인할 수 없습니다. 이 서버의 첫 키와 둘째 키부터의 승인은 [서명한 승인](#서명한-승인)에 적었습니다. 거부했거나 계정을 지워 버려진 요청의 키는 12분 동안 같은 이름과 계정으로만 다시 받습니다. 승인은 지문에 서명하므로, 그 요청에 낸 승인이 다른 이름에 쓰이지 않게 하려는 것입니다.

### 스택 추가·제외·재배포

`projects.toml`에 배포 폴더들의 상위 폴더를 적으면 켜집니다. [GitHub 토큰](#github-토큰)이 있어야 합니다.

```toml
[remote_stacks]
deploy_root = "/srv"
```

- 앱에서 로그인한 뒤에만 됩니다. 추가와 제외는 `admin`, 재배포는 `deployer` 이상입니다. 웹 화면에서는 요청을 보내지 못합니다.
- 추가할 수 있는 저장소는 기본으로 `/etc/signet/gh-token` 주인의 것입니다. 조직이나 다른 계정의 저장소도 받으려면 `[remote_stacks] owners = ["my-org"]`처럼 조직 이름을 적습니다(토큰이 그 조직의 저장소를 읽을 수 있어야 합니다). 앱의 관리 화면에서 관리 계정이 소유자를 더할 수도 있습니다(이 PC의 서명 키로 서명한 승인이 붙습니다). 그렇게 더한 것은 `/etc/signet/owners.json`에 남고 `owners_changed` 사건이 납니다.
- 추가된 스택은 `/etc/signet/stacks.d/<이름>.json`에 생깁니다. 배포 폴더는 `<deploy_root>/<이름>`, 모드는 `enforce`, 배포 절차는 정해진 절차(`compose`)입니다. 16개까지 됩니다.
- 서버가 그 저장소의 배포 키를 만들고, 공개 키를 `stack_added` 사건과 `/status`로 알려 줍니다. 그것을 GitHub에 등록하면 첫 배포가 시작됩니다. 첫 배포는 폴더가 없거나 비어 있을 때만 됩니다(실패한 첫 배포를 다시 할 때는 풀어 둔 폴더에서 이어 갑니다).
- 추가와 제외에는 [서명한 승인](#서명한-승인)이 필요합니다. 제외가 서비스를 내릴 수 있어서, 창구가 뚫려도 올리거나 내리지 못하게 합니다.
- 제외는 `/etc/signet/stacks.d/<이름>.removed`라는 표시 파일로 합니다. 이 파일을 지우면 복구됩니다.
- 제외할 때 무엇을 치울지 고릅니다. 앱의 제외 창은 "컨테이너도 내리기"가 켜진 채로, "배포 폴더도 지우기"가 꺼진 채로 열립니다.
  - **둘 다 끔:** 자동 배포만 멈춥니다. 폴더와 컨테이너는 건드리지 않습니다.
  - **컨테이너도 내리기:** 그 스택이 올린 컨테이너와 네트워크를 내립니다. 이름 붙은 볼륨과 폴더는 그대로입니다. 같은 이름·저장소·브랜치로 다시 등록하면 같은 배포본으로 컨테이너를 다시 올립니다.
  - **배포 폴더도 지우기:** 컨테이너를 내린 뒤 배포 폴더를 통째로 지웁니다. 서버에서 직접 만든 `.env`와 폴더 안의 데이터도 같이 지워지고 되돌릴 수 없습니다. 서버가 그 스택에 대해 남겨 둔 것도 치우므로 그 이름을 다른 저장소가 쓸 수 있습니다. 시스템 폴더, 다른 스택이나 signet의 폴더와 겹치는 폴더, 심볼릭 링크는 지우지 않습니다.
- 정리는 배포 부품이 30초 안에 하고 `stack_cleaned` 사건으로 알립니다. 못 하면 `stack_cleanup_failed`가 오고 다시 하지 않습니다. 서버에서 `sudo signet remove-stack <이름> --down`이나 `--purge`로 마저 합니다.
- 제외해도 저장소를 읽는 배포 키(`/etc/signet/watch/`)와 서버의 저장소 사본은 남습니다. 더 쓰지 않을 저장소면 GitHub의 저장소 설정에서 배포 키를 지우세요.
- 제외하면 그 스택에 남아 있던 처리 전 요청(재배포, 되돌리기, 배포 승인, 이력 이어 받기 승인)은 버립니다. 일시정지는 남아서, 멈춰 둔 스택은 되살려도 멈춰 있습니다.
- 관리 계정이 로그인하면 `repos` 부품이 토큰 주인과 허락한 소유자의 저장소·브랜치를 조회해서 `state/repos.json`에 쓰고, 창구가 `GET /repos`로 관리 계정에게만 내보냅니다. 계정이 적혀 있지 않은 조회 토큰(`token.sh`로 낸 토큰, 계정을 적어 두기 전에 등록한 기기)도 관리 계정처럼 받습니다. 새로 받아 달라는 부탁은 1분에 한 번까지만 합니다.
- `.env`나 서버 전용 compose override가 필요한 프로젝트는 이 방법만으로는 뜨지 않습니다. 그런 파일은 서버에서 직접 만들어 줘야 합니다.

### 한도

여럿이 쓰는 서버에서 개수 한도가 모자라면 `projects.toml`에서 바꿉니다. 1에서 256 사이의 값만 받고, 벗어난 값은 기본값으로 읽습니다(`signet doctor`가 알려 줍니다).

```toml
[limits]
signers = 8            # 허용 키
pending_signers = 8    # 승인을 기다리는 키
accounts = 16          # 계정
remote_stacks = 16     # 앱에서 추가한 스택
sessions = 8           # 앱의 로그인 세션
web_sessions = 16      # 웹 화면의 세션
```

## 배포 다루기 (선택)

스택마다 배포에 조건을 더하거나, 배포를 멈추고 되돌리는 기능입니다. 조건은 적어 둔 스택에만 붙고, 아무것도 적지 않은 서버는 전과 똑같이 돕니다. 서버 명령으로는 계정 없이도 쓸 수 있습니다.

### 스택별 서명자

허용 키가 여럿인 서버에서, 스택마다 배포를 일으킬 수 있는 사람을 좁힐 수 있습니다. 스택 설정에 서명자 이름(`sudo signet list-signers`가 보여 주는 이름)을 적습니다.

```toml
# /etc/signet/stacks.d/shop.toml
repo = "octocat/shop"
signers = ["alice"]
```

- 적지 않으면 지금처럼 서버에 허용된 모든 키가 통합니다.
- 다른 사람의 키로 서명한 커밋은 `서명` 단계에서 거부되고, 까닭이 `이 스택에 허락되지 않은 서명자 (bob)`으로 남습니다.
- `require_signed = "all"`과 같이 쓰면 사이에 낀 커밋에도 같은 기준이 적용됩니다.
- 앱에서 추가한 스택은 스스로 서명자를 정하지 못합니다. 그런 스택 전체에 적용할 값은 `[remote_stacks] signers = ["alice"]`로 적습니다.
- `sudo signet check <스택>`이 그 스택에 허락된 서명자를 보여 줍니다.

### 일시정지와 재개

점검하는 동안 한 스택의 배포만 멈출 수 있습니다. 감시와 서명 판정, 알림은 계속 돕니다.

```bash
sudo signet pause-stack shop "DB 점검"
sudo signet resume-stack shop
```

- 멈춘 동안 올라온 커밋은 배포하지 않습니다. 재개하면 그때의 끝 커밋 하나를 평소 순서(서명 → 이력 → CI)대로 판정해서 배포합니다.
- 앱에서도 됩니다. `deployer` 이상인 계정만 할 수 있고, 누가 왜 멈췄는지가 `stack_paused`·`stack_resumed` 사건과 `/status`에 남습니다.
- 서버를 다시 켜도 멈춘 상태는 유지됩니다.

### 관리자의 승인을 받도록 하기 (선택)

스택에 적으면, 서명·이력·CI를 통과한 커밋도 승인자가 눌러 줘야 배포됩니다. 막으려는 장치라기보다 **누가 올리기로 했는지를 남기는** 장치입니다. 기본은 꺼져 있습니다.

```toml
# /etc/signet/stacks.d/shop.toml
approval = "required"
approvers = ["alice"]      # 승인할 계정. 적지 않으면 admin 계정 누구나
```

- 승인을 기다리는 스택은 `승인 대기`로 보이고 `deploy_approval_pending` 사건이 한 번 나옵니다.
- 승인자는 앱에서 승인·거부를 누릅니다(웹 화면은 보기만 합니다). 서버에서는 `sudo signet approve-deploy <스택>`, `reject-deploy`, `list-approvals`입니다.
- 승인자로 적은 계정은 `deployer` 이상이어야 합니다. 커밋에 서명한 사람이 스스로 승인해도 됩니다.
- 승인은 커밋 하나에 대한 것입니다. 기다리는 동안 새 커밋이 올라오면 그 커밋을 새로 승인받습니다.
- 72시간 안에 승인이 없으면 건너뜁니다(`[approval] timeout_hours`, 1~720). 건너뛰거나 거부된 커밋은 재배포 요청으로 다시 열 수 있고, 그때 승인도 새로 받습니다.
- 배포 기록에 `approved_by`가 남습니다.
- `--force`로 하는 손 배포는 승인을 보지 않습니다.
- 앱에서 추가한 스택 전체에 적용하려면 `[remote_stacks] approval = "required"`를 적습니다. 승인할 계정은 `[remote_stacks] approvers = ["alice"]`로 정하고, 적지 않으면 `admin` 계정 누구나입니다.
- `approval = "merges"`로 적으면 [GitHub 병합](#github에서-병합하기)으로 받은 배포만 승인을 기다리고, 직접 서명해서 올린 커밋은 바로 배포합니다. 병합 단추는 GitHub에 쓸 수 있는 사람이면 누구나 누를 수 있어서, 그 배포만 사람이 한 번 더 확인하게 하는 설정입니다.

### 이전 배포본으로 되돌리기

배포는 성공했는데 서비스가 이상할 때 씁니다(실패한 배포는 [저절로 되돌립니다](#실패한-배포는-되돌립니다)).

```bash
sudo signet rollback-stack shop            # 되돌릴 수 있는 배포본
sudo signet rollback-stack shop 9f2c1ab
```

- 되돌릴 수 있는 것은 그 스택에서 성공한 적이 있는 최근 배포본 5개입니다(`[ops] rollback_depth`, 1~20).
- 그 커밋의 서명을 지금 다시 확인합니다. 그 뒤에 폐기한 키로 서명한 커밋으로는 되돌리지 못합니다. [GitHub 병합](#github에서-병합하기)으로 받은 배포본은 합친 두 커밋을 봅니다. 둘 가운데 지금 받지 않는 키로 서명한 것이 있으면 되돌리지 못합니다.
- 되돌린 스택은 같이 일시정지합니다. 그러지 않으면 다음 주기에 끝 커밋이 다시 올라갑니다. `resume-stack`을 하면 끝 커밋으로 돌아갑니다.
- 앱에서도 하게 하려면 `[ops] remote_rollback = true`를 적습니다. `admin` 계정만 할 수 있고, 앱의 스택 상세에 "되돌리기…" 단추가 나옵니다. 서명한 승인 없이 이력 확인을 건너뛰는 유일한 원격 기능이라 기본은 꺼 두었습니다.
- 사건 `deploy_rollback`(critical)이 나고, 배포 기록에 `rollback: true`로 남습니다.

### 서버 이름과 묶음

서버가 여럿이면 `[host] name = "home"`으로 이름을 붙입니다. 앱과 웹 화면, 앱 밖 알림에 그 이름이 보입니다. 스택에 `group = "prod"`를 적으면 화면에서 묶음 표시가 붙습니다(표시만 하고, 동작은 바뀌지 않습니다).

## 웹 화면 (선택)

브라우저에서 서버를 **보기만 하는** 화면입니다. 스택 상태, 배포 기록과 로그, 알림, 서명 키 목록이 보입니다. 요청은 여기서 하나도 보내지 못합니다. 재배포, 일시정지, 승인, 계정, GitHub 토큰, 스택, 서명 키, 설정은 전부 앱에서 합니다([앱에서 하는 관리](#앱에서-하는-관리)). 기본은 꺼져 있습니다. 탭은 개요, 배포, 알림, 서명 키 넷입니다(아래 사진은 예전에 찍은 것이라 단추가 보입니다).

![개요 화면](../docs/images/web-overview.png)

```toml
[ops]
web = true
# web_session_minutes = 60     # 5~720
# web_require_otp = true       # OTP 필수. 앱의 서버 설정 탭에서 고른 값이 없을 때만 쓰고, 웹과 앱 모두에 걸린다
# web_keep_sessions = false    # 창구를 다시 시작하면 웹 로그인을 전부 끊는다. 기본은 이어 준다
```

`sudo systemctl restart signet-ops` 뒤에 `https://<도메인>/ops/ui/`로 엽니다.

- 브라우저가 보내는 요청은 로그인과 로그아웃뿐입니다. 웹 세션으로 온 그 밖의 요청은 창구가 받지 않습니다. 화면이 뚫리거나 세션 쿠키가 새도 할 수 있는 일은 조회입니다.
- 상단의 계정 이름을 누르면 계정 화면이 열립니다. 역할, OTP를 켰는지, 보이는 저장소가 나옵니다. 비밀번호와 OTP는 앱에서 바꿉니다.
- **이 브라우저에서 OTP 요구 안 함.** OTP 코드를 넣어 로그인할 때 고르면, 그 브라우저는 30일 동안 그 계정의 코드를 다시 묻지 않습니다. 비밀번호는 매번 묻습니다. 계정의 비밀번호나 OTP가 바뀌면 그 표시는 바로 못 쓰게 됩니다. 앱의 로그인과 키 등록에는 통하지 않습니다.
- **OTP 필수**인 서버에서 OTP가 없는 계정은 로그인해도 아무것도 보이지 않고, 앱에서 OTP를 설정하라는 안내만 나옵니다.
- 저장소 범위를 정한 계정에는 그 저장소의 스택만 보입니다. 계정·로그인·GitHub 토큰 같은 관리 알림과 요청한 주소(IP)는 `admin`에게만 나갑니다.
- HTTPS에서만 됩니다. 세션은 `HttpOnly`·`Secure`·`SameSite=Strict` 쿠키에 담기고, 스크립트가 읽지 못합니다.
- **창구를 다시 시작해도 웹 로그인은 이어집니다.** 창구가 세션 표를 `/run/signet-ops/web-sessions.json`에 적어 두기 때문입니다(세션 값이 아니라 그 sha256만, 창구 계정만 읽는 폴더). 길어져도 `web_session_minutes`까지이고, 서버를 다시 켜면 사라집니다. 웹 로그인을 전부 끊으려면 `sudo systemctl stop signet-ops` 뒤에 `start` 합니다(`restart`로는 끊기지 않습니다). 이어 주지 않게 하려면 `web_keep_sessions = false`를 적습니다. 앱의 관리 세션은 전처럼 메모리에만 있어서 다시 시작하면 사라집니다.
- 화면은 정적 파일 셋(`index.html`·`app.js`·`app.css`)이고 외부 자원을 부르지 않습니다. 커밋 제목과 배포 로그는 글자 그대로만 보여 줍니다.
- 프록시에서 경로를 골라 넘기는 서버라면 `GET /ops/ui/*`와 `POST /ops/v1/web/login`·`/ops/v1/web/logout`을 엽니다.

## 앱에서 하는 관리

서버를 설치할 때 만든 관리자 계정으로 앱에 로그인해서 나머지를 합니다. 앱에서 스택을 추가하려면 먼저 서버의 `projects.toml`에 `[remote_stacks] deploy_root`를 적어 둡니다([스택 추가·제외·재배포](#스택-추가제외재배포)). `.env`처럼 서버에만 두는 파일과 `[allow]` 허락, 리버스 프록시도 서버에서 직접 합니다.

1. `sudo signet init`이 첫 관리자 계정의 아이디와 비밀번호를 묻습니다(물어볼 수 없는 환경에서는 `--proxy host|container|none`을 꼭 적어야 하고, `--admin <아이디>`를 받아 비밀번호를 만들어 한 번 보여 줍니다. `--proxy container`면 `--proxy-ip`도 적습니다. `--domain <이름>`은 보여 주는 프록시 설정의 도메인입니다).
2. 앱에서 그 계정으로 로그인해 OTP를 켭니다. QR 코드가 같이 나옵니다.
3. 앱에서 이 PC의 서명 키를 등록합니다. **허용된 키, 승인을 기다리는 키, 폐기한 키가 모두 없는 서버의 첫 키는 승인 없이 들어갑니다**(`admin` 계정이 보낸 요청일 때). 승인에 서명할 키가 아직 없기 때문입니다. 키를 한 번이라도 폐기한 서버에서는 `sudo signet add-signer`로 넣습니다.
4. 계정, GitHub 토큰과 저장소 소유자, 스택, 설정을 앱에서 합니다.

| 역할 | 앱에서 할 수 있는 것 |
|---|---|
| 조회(`viewer`) | 보기. 자기 비밀번호 바꾸기, 자기 OTP 켜기 |
| 배포(`deployer`) | 위에 더해 재배포 요청, 일시정지·재개, 승인자로 지정된 스택의 승인·거부, 이력 이어 받기(서명한 승인), 서명 키 등록 요청 |
| 관리(`admin`) | 위에 더해 계정 추가·삭제·역할·비밀번호 재설정·OTP 끄기, 계정별 저장소 범위, GitHub 토큰 교체와 저장소 소유자, 스택 추가·제외, 서명 키 제거와 대기 중인 키의 승인·거부, 설정, (켠 서버에서) 되돌리기 |

- 앱의 요청은 창구가 세션과 역할, 형식만 보고 내려놓고, root 부품이 계정과 역할을 다시 확인한 뒤 반영합니다. 결과는 알림으로 옵니다.
- 비밀번호는 해시로만 넘깁니다. 계정 만들기와 남의 비밀번호 재설정은 앱이 계산한 scrypt 해시가 오고(승인이 그 해시에 묶입니다), 자기 비밀번호는 창구가 해시로 바꿉니다. 원문은 파일에 남지 않습니다.
- 자기 계정을 지우거나 자기 역할을 바꿀 수 없고, 마지막 `admin` 계정은 지우거나 내릴 수 없습니다.
- 설정은 "OTP 필수"(기본 꺼짐) 하나입니다. 고른 값은 `/etc/signet/settings.json`에 적히고 `projects.toml`의 `[ops] web_require_otp`보다 먼저 읽습니다. 앱에서 고른 적이 없으면 `web_require_otp`가 웹과 앱 모두의 OTP 필수 값이 됩니다. 새 서명 키의 관리자 승인은 설정이 아니라 늘 켜져 있습니다.
- **OTP 필수**를 켜면 OTP가 없는 계정은 키 등록과 스택 요청이 `otp_setup_required`로 거절됩니다. 관리 계정은 이 설정과 상관없이 늘 이렇습니다. 앱의 관리 화면에는 로그인되지만 내 계정 탭만 열리고, 거기서 OTP를 켜고 비밀번호를 바꾸는 것만 됩니다. OTP를 켠 뒤 코드를 넣어 다시 로그인하면 나머지가 됩니다. 서버에서 `sudo signet set-otp <계정>`으로 켜도 됩니다(명세 6.1, 6.14).
- `[ops] remote_admin = false`를 적으면 앱의 관리(계정, GitHub, 서명 키, 설정)를 받지 않습니다. root 부품도 이 값을 다시 보므로 창구가 요청을 내려놓았더라도 반영하지 않습니다. 자기 비밀번호와 자기 OTP는 그대로 됩니다. 예전 이름 `web_admin`도 읽습니다. `projects.toml`에 오타가 있어 읽지 못할 때도 관리를 받지 않습니다.
- **같은 이름으로 새 키가 오면 `이름 중복`으로 표시합니다.** 조회 토큰은 기기 이름마다 하나라서, 승인하면 같은 이름의 기존 기기는 조회가 끊기고 다시 등록해야 합니다.

### 서명한 승인

믿는 범위를 넓히거나 무언가를 새로 내주는 일은 계정과 OTP만으로는 되지 않습니다. **이미 허용된 서명 키로 서명한 승인**이 붙어야 합니다.

| 일 | 왜 |
|---|---|
| 대기 중인 서명 키 승인 | 그 키로 서명한 커밋이 배포됩니다 |
| 계정 만들기, `admin`으로 올리기 | 새 사람이 요청을 보낼 수 있게 됩니다. 승인에는 이름과 역할, 비밀번호 해시의 앞부분이 묶여서 창구가 바꿔 넣지 못합니다 |
| 관리 계정·승인자의 비밀번호 재설정, OTP 끄기 | 그 사람으로 로그인할 수 있게 됩니다 |
| 이미 허용된 키로 조회 토큰 다시 받기 | 그 키로 서명합니다(키를 가졌다는 증명) |
| 저장소 소유자 추가 | 그 소유자의 저장소를 스택으로 넣을 수 있게 됩니다 |
| 스택 추가, 스택 제외 | 서비스가 올라가거나 내려갑니다. 제외의 승인에는 무엇을 치울지(그대로, 컨테이너, 배포 폴더까지)도 들어갑니다 |
| OTP 필수 끄기 | 로그인 문턱이 낮아집니다 |

- 앱이 "이 서버에서, 이 일을, 이 대상에" 승인한다는 문장을 PC의 서명 키로 서명해 보냅니다(`ssh-keygen -Y sign -n signet-approve`). 커밋 서명에 쓰는 그 키이고 용도만 다릅니다.
- 서명은 root 부품이 확인합니다. 허용 목록에 있고 폐기하지 않은 키의 서명이어야 하고, 서버 식별자와 일, 대상이 요청과 같아야 하며, 10분 안에 한 번만 쓸 수 있습니다.
- 창구는 이 서명을 만들 수 없습니다. 그래서 창구 프로세스가 뚫리거나 관리자 계정의 비밀번호와 OTP가 새도 이 일들은 되지 않습니다.
- 서명할 키가 없는 PC에서는 할 수 없습니다. 첫 키는 위에 적은 대로 승인 없이 들어가고, 키를 전부 잃었으면 서버에서 넣습니다.

```bash
sudo signet add-signer alice-pc ~/alice.pub        # 공개 키 파일
sudo signet add-signer alice-pc ssh-ed25519 AAAA…  # 또는 한 줄 그대로
sudo signet approve-signer alice-pc                # 대기 중인 요청을 서버에서 승인
```

`add-signer`는 조회 토큰을 만들지 않습니다. 그 PC의 앱에서 같은 키로 등록하면 이미 허용된 키라서, 그 키로 서명해 토큰만 받습니다. 기기 이름은 여기서 넣은 이름과 같아야 합니다. 다르면 앱이 맞는 이름을 알려 줍니다.

### 역할별 알림

알림은 그것을 받고 할 수 있는 일이 있는 역할에만 갑니다. 앱과 웹 화면 둘 다 같습니다.

| 알림 | 조회 | 배포 | 관리 |
|---|---|---|---|
| 배포(서명·병합 확인, 시작, 재시도, 성공, 실패, 자동 되돌림, 서명 거부, 강제 푸시 감지) | ○ | ○ | ○ |
| 배포 조작(일시정지, 재개, 승인 대기·승인·거부, 요청 거부, 이력 이어 받음) | ○ | ○ | ○ |
| 이력 이어 받기 요청 | | ○ | ○ |
| 스택 추가·제외, 컨테이너 비정상·정상화, 새 커밋을 받지 못함·다시 받음 | ○ | ○ | ○ |
| 서명 키 등록·제거 | | ○ | ○ |
| 서명 키 승인 대기·요청 거부, 조회 토큰 | | | ○ |
| 서버(인증서 만료, 재부팅 필요, UPS, 백업, 일일 요약) | | | ○ |
| 계정, 로그인·OTP 실패, SSH 차단, 설정, GitHub 토큰, 저장소 소유자 | | | ○ |

- **자기 계정의 일은 본인에게 갑니다.** 내 비밀번호·OTP·역할이 바뀌었거나 내 계정으로 로그인·OTP 실패가 이어지면 역할이나 저장소 범위와 무관하게 받습니다.
- **배포 승인 대기**는 그 스택의 승인자로 적힌 계정과 `admin`에게 경고로 가고, 나머지에게는 정보로 갑니다. `admin`은 승인자를 따로 적은 스택이어도 경고로 받습니다. 계정이 적혀 있지 않은 조회 토큰도 `admin`과 같습니다.
- 요청한 주소(IP)는 `admin`에게만 보입니다. 앱 밖 알림(Discord, Slack, ntfy)에는 주소와 키 지문을 싣지 않습니다. `json` 형식만 사건을 그대로 보냅니다.
- 기록이 넘쳐 알림으로 나가기 전에 사건이 밀려나면, 몇 건이 빠졌는지 먼저 알립니다. 긴급 사건은 기록을 자를 때도 따로 남깁니다.
- 표에 없는 새 알림은 `admin`에게만 갑니다.
- 저장소 범위를 정한 계정은 여기에 더해 자기 저장소의 스택 알림만 받습니다. 컨테이너 알림에는 스택 이름이 붙어서 범위를 정한 계정에도 갑니다.
- 조회 토큰에 계정이 적혀 있지 않은 기기(계정을 적어 두기 전에 등록한 기기)는 전부 받습니다. 그 기기에서 다시 등록하면 계정의 역할을 따릅니다.
- 앱 밖 알림(Discord 등)은 채널 하나로 나가므로 역할을 가리지 않습니다.

### 계정별 저장소 범위

계정마다 보이는 저장소를 정할 수 있습니다. 앱에서 고르거나 서버에서 정합니다.

```bash
sudo signet set-repos alice octocat/shop octocat/blog   # 이 둘만
sudo signet set-repos alice --all                        # 전부(기본)
```

- 범위를 정한 계정에는 그 저장소의 스택과 그 스택의 배포 기록·알림만 보입니다. 다른 스택에는 재배포·일시정지·승인 요청도 받지 않습니다(창구와 root 부품 둘 다 확인합니다).
- `admin`은 늘 전부 봅니다.
- 앱의 조회 토큰은 등록한 계정의 범위를 따릅니다. 계정을 적어 두기 전에 등록한 기기는 계정이 적혀 있지 않아 전부 보입니다. 범위를 걸려면 그 기기에서 다시 등록합니다.

## 앱 밖 알림 (선택)

PC가 꺼져 있을 때도 중요한 사건을 받도록 Discord·Slack·ntfy나 자기 서버로 보낼 수 있습니다. signet이 밖으로 거는 연결이고, 들어오는 길은 늘지 않습니다.

```bash
sudo install -o root -g signet-notify -m 640 /dev/null /etc/signet/notify-url
sudoedit /etc/signet/notify-url      # 주소 한 줄. 명령줄에 적으면 셸 기록에 남습니다
sudoedit /etc/signet/projects.toml   # 아래 [notify] 를 적습니다
sudo signet notify-test              # 형식을 적은 뒤에 시험합니다
```

`format`을 적지 않으면 `json`으로 보내는데, Discord와 Slack은 그 형식을 받지 않습니다.

```toml
[notify]
format = "discord"         # discord · slack · ntfy · json(기본)
min_severity = "critical"  # critical(기본) · warning · info
```

- 주소는 비밀입니다. 설정 파일이 아니라 `/etc/signet/notify-url`에 한 줄로 두고, `https://`만 받습니다.
- `signet-notify` 계정이 1분마다 새 사건을 읽어 보냅니다. 유닛이 `/etc/signet`과 `/var/lib/signet`을 빈 것으로 덮고 사건 기록, 설정, 주소 파일만 얹어 주므로, 이 부품은 계정 파일이나 토큰을 읽지 못합니다.
- 보내지 못하면 다음 번에 그 사건부터 다시 보냅니다. 하루가 지난 사건은 버립니다. 실패와 복구는 `notify_failed`·`notify_ok` 사건으로 앱에 보이고, `signet doctor`에도 나옵니다.
- `json` 형식은 `{"server": "<이름>", "event": {…}}`을 그대로 보냅니다. 나머지 형식은 제목과 설명만 보냅니다(주소 같은 값은 싣지 않습니다).

## 운영

자주 쓰는 명령을 모아 둡니다.

```bash
systemctl list-timers 'signet-*'                         # 타이머 상태
journalctl -u 'signet-*' -n 50                           # 부품 로그
sudo cat /var/lib/signet/state/status.json               # 창구의 /status 와 같은 내용
sudo tail /var/lib/signet/state/events.jsonl             # 사건
sudo ls -t /var/lib/signet/state/deploy-logs | head      # 배포 로그

# 다시 배포 / 특정 커밋으로 되돌리기 (서명·이력·CI 확인 없음, root 의 판단)
sudo python3 -I -B /usr/local/lib/signet/run.py deploy --stack myapp --force
sudo python3 -I -B /usr/local/lib/signet/run.py deploy --stack myapp --force --commit <40자> --pause
                                                         # --pause 가 없으면 다음 주기에 끝 커밋이 다시 올라갑니다

sudo signet doctor                                       # 서버 전체 점검
sudo signet check myapp                                  # 스택 하나를 배포 없이 미리 확인
signet version                                           # 설치된 버전

sudo signet pause-stack myapp "DB 점검"                  # 배포 멈추기. 재개는 resume-stack
sudo signet list-approvals                               # 승인을 기다리는 배포
sudo signet rollback-stack myapp                         # 되돌릴 수 있는 배포본
sudo signet list-accounts                                # 계정과 역할
sudo signet list-signers                                 # 서명 키와 조회 토큰

sudo ./token.sh list                                     # 조회 토큰
sudo signet revoke-token <기기>                          # 그 기기의 조회를 끊기 (사건으로 남습니다)
```

뭔가 이상할 때 먼저 볼 곳입니다.

| 증상 | 볼 곳 |
|---|---|
| 새 커밋이 안 잡힌다 | 10분 넘게 받지 못하면 앱과 웹 화면에 까닭이 나오고 `새 커밋을 받지 못함` 알림이 옵니다. 자세한 기록은 `journalctl -u signet-watch -u signet-verify`. 배포 키와 `known_hosts`를 확인합니다 |
| `signature.status`가 `untrusted` | 그 커밋을 볼 때 `allowed_signers`에 그 키가 없었습니다. 키를 등록한 뒤 새 커밋을 올립니다(이미 본 커밋은 다시 판정하지 않습니다). GitHub의 병합 단추로 만든 커밋을 받지 못했을 때도 이렇게 나오고, 그때는 `signature.note`에 까닭이 있습니다 ([GitHub에서 병합하기](#github에서-병합하기)) |
| `rejected` · `이력` · "배포본(…)의 후속 커밋이 아님" | 브랜치의 이력이 다시 쓰였습니다. 의도한 것이면 앱에서 이어 받습니다 ([이력을 다시 썼을 때](#이력을-다시-썼을-때)) |
| 배포가 시작되지 않는다 | 스택의 `mode`, 그리고 `/var/lib/signet/state/deploy/<스택>.json`의 `waiting`과 `result` |
| `rejected` · `이력` · "현재 배포 커밋 확인 불가" | 손으로 한 번 배포합니다 ([배포 켜기 3](#3-손으로-한-번-배포)) |
| `failed` · `설정` | `deploy_dir`, `require`, 배포 스크립트의 소유와 권한 |
| CI 상태가 `unknown` | `/etc/signet/gh-token`이 만료됐거나 권한이 모자랍니다. 만료·폐기는 `GitHub 토큰 거부됨` 사건으로 알리고 `/status`의 `github.token`이 `rejected`가 됩니다 |
| `skipped` · "CI 상태 확인 불가" | 60분 동안 GitHub에 CI 결과를 묻지 못했습니다. 토큰을 새로 넣은 뒤 다시 배포합니다 |
| `failed` · `중단` | 배포 도중에 서버가 꺼졌습니다. 다시 배포합니다 ([실패했을 때](#실패했을-때)) |
| 스택이 `승인 대기`에서 넘어가지 않는다 | 승인자가 아직 누르지 않았습니다. `sudo signet list-approvals`로 보고, 서버에서는 `sudo signet approve-deploy <스택>`으로 승인합니다 |
| 새 커밋을 올렸는데 `일시정지`로만 보인다 | 누군가 멈췄거나 되돌린 뒤입니다. 누가 왜 멈췄는지는 `/status`의 `paused`에 있습니다. `sudo signet resume-stack <스택>`으로 재개합니다 |
| 앱의 요청이 `403 forbidden` | 그 계정의 역할이 모자랍니다. `sudo signet list-accounts`로 보고 `sudo signet set-role`로 바꿉니다 |
| 웹 화면이 열리지 않는다 (404) | `[ops] web = true`를 적고 `signet-ops`를 다시 시작했는지, 프록시가 `/ops/ui/*`를 넘기는지 봅니다 |
| 앱 밖 알림이 오지 않는다 | `sudo signet notify-test`, `sudo signet doctor`. `/etc/signet/notify-url`의 주소와 권한을 봅니다 |
| 창구가 응답하지 않는다 | `systemctl status signet-ops`, `[ops] listen`, `IPAddressAllow`, 서버 방화벽 |

### 갱신

signet 자신은 자동으로 배포하지 않습니다. 서버에서 직접 받아서 다시 설치합니다. 설정(`/etc/signet`)은 그대로 남습니다.

```bash
cd /opt/signet && sudo git pull
cd signet-server && sudo ./install.sh --require-signed
sudo signet doctor
```

- 버전은 `signet-server/VERSION`에 있고, 설치하면 `VERSION.json`과 `/status`의 `server_version`에 `version`·`tag`·`commit`·`signed`가 남습니다. 서버가 여러 대일 때 어느 서버가 어느 코드인지 여기서 봅니다.
- `--require-signed`를 붙이면 signet 자신도 서명한 커밋일 때만 설치됩니다. signet이 프로젝트에 요구하는 것과 같은 기준입니다.
- 소스 저장소는 root가 받아야 합니다(`sudo git clone`). `.git`의 주인이 root가 아니면 설치하지 않습니다. 남의 저장소 설정(`core.fsmonitor` 같은)이 root로 프로그램을 실행할 수 있기 때문입니다.
- 버전을 올리기 전에 [UPGRADING.md](UPGRADING.md)에서 그 버전의 "올릴 때 할 일"을 확인하세요.

## 파일 위치

| 위치 | 내용 | 소유 |
|---|---|---|
| `/opt/signet/` | 받은 저장소 (갱신할 때 씁니다) | root |
| `/usr/local/lib/signet/` | 설치된 코드, `templates/`, `web/`, `VERSION.json` | root |
| `/etc/signet/projects.toml` | 스택, 창구 주소, 수집 항목 | root |
| `/etc/signet/allowed_signers` | 배포를 허락하는 서명 키 | root |
| `/etc/signet/deploy/<스택>.sh` | 서버 스크립트 방식의 배포 절차 | root 700 |
| `/etc/signet/watch/` | 저장소별 읽기 전용 배포 키, `known_hosts` | 폴더는 root:signet 750, 키는 `signet` 600 |
| `/etc/signet/ops-tokens` | 조회 토큰의 해시 | root, `signet-ops` 읽기 |
| `/etc/signet/accounts.json` | 계정(비밀번호 해시, OTP 키). `signet add-account`가 만듭니다 | root, `signet-ops` 읽기 |
| `/usr/local/bin/signet` | 관리 명령 | root |
| `/etc/signet/gh-token`, `gh-owner` | GitHub 토큰(선택)과 그 주인의 계정 이름 | root 600 / 644 |
| `/etc/signet/owners.json`, `settings.json` | 앱에서 더한 저장소 소유자, 앱에서 고른 설정(OTP 필수) | root |
| `/etc/signet/server-id` | 이 서버의 식별자. 서명한 승인이 이 서버의 것인지 견줍니다 | root |
| `/etc/signet/notify-url` | 앱 밖 알림을 보낼 주소(선택) | root, `signet-notify` 읽기 |
| `/etc/signet/stacks.d/` | 스택별 설정(`<이름>.toml`), 앱에서 추가한 스택(`<이름>.json`), 제외 표시 | root |
| `/etc/signet/pending_signers.json`, `revoked_signers` | 승인을 기다리는 서명 키, 폐기한 키 | root |
| `/var/lib/signet/deploy-private/` | 실패한 배포의 컨테이너 로그 | root 700 |
| `/var/lib/signet/mirror`, `pending` | 감시가 받은 원본과 넘기는 묶음. 신뢰하지 않는 영역입니다 | `signet` |
| `/var/lib/signet/pub` | 검증이 끝난 커밋. 감시가 읽고 새 커밋인지 가립니다 | root |
| `/var/lib/signet/intake` | 검증이 쓰는 저장소 보관소 | root |
| `/var/lib/signet/stage` | 배포할 커밋을 잠깐 풀어 두는 곳 | root |
| `/var/lib/signet/enroll` | 창구가 확인을 마친 요청을 내려놓는 곳. 신뢰하지 않는 영역입니다 | `signet-ops` |
| `/var/lib/signet/notify` | 알림 부품이 어디까지 보냈는지 적어 두는 곳 | `signet-notify` |
| `/var/lib/signet/state` | `status.json`, `events.jsonl`, `deploys.jsonl`, `signers.json`, `stacks/`, `deploy/`, `deploy-logs/` | root 쓰기, `signet-ops` 읽기 |

서버마다 다른 것은 `/etc/signet`과 `signet-ops.service.d/local.conf`뿐입니다. 이 설정의 사본은 저장소에 올리지 않습니다. PC에도 두고 싶으면 `local/`(올라가지 않는 폴더) 아래에 두세요. 위치는 `.signet.env`의 `SIGNET_SITE_DIR`로 정합니다.

## 보안 설계

설계하면서 지킨 원칙을 적어 둡니다.

- GitHub를 믿지 않습니다. 감시가 받아 온 것은 서명을 확인하기 전까지 신뢰하지 않는 입력입니다. 그래서 감시는 권한 없는 계정으로 돕니다. root는 넘겨받은 묶음을 심볼릭 링크를 따라가지 않고 복사하고, 이름과 커밋 번호는 설정과 git이 직접 알려 준 값만 씁니다.
- 허용 키 목록은 GitHub를 거치지 않는 길로만 바뀝니다. root가 파일을 고치거나, 계정 확인을 거친 등록 요청으로만 바뀝니다.
- root는 남이 소유한 폴더에서 git을 실행하지 않습니다. 배포 폴더에는 그 주인의 권한으로 씁니다.
- 창구는 기록 파일을 읽어 보여 줍니다. 계정을 만들지 않았으면 그것이 전부이고, 서버에 무언가를 시키는 길이 없습니다. 계정을 만들었으면 계정을 확인한 요청을 파일로 내려놓는 일까지 합니다. 허용 키 목록과 설정을 고치는 것은 그 요청을 다시 검사하는 root 부품입니다. 웹 화면은 로그인과 로그아웃만 보냅니다. 웹에서 이 길로 내려가는 것은 틀린 로그인이 쌓였다는 알림(사건으로 남깁니다)뿐입니다.
- 역할과 승인은 서명 위에 더하는 조건입니다. 어떤 계정, 어떤 역할, 어떤 승인도 서명 없는 커밋을 배포시키지 못합니다.
- 웹 화면은 보기만 합니다. 관리는 앱이 하고, 믿는 범위를 넓히는 일(서명 키 승인, 저장소 소유자 추가, 보안 설정 끄기)은 PC의 서명 키로 서명한 승인이 있어야 합니다. 비밀번호 하나로 들어온 사람이 자기 키를 넣어 배포까지 가지 못하게 하려는 것입니다.
- 서버로 들어오는 길을 늘리지 않습니다. 웹훅을 받지 않고, 앱 밖 알림도 서버가 밖으로 거는 연결입니다.
- 배포 폴더의 `.env`와 compose 허락 목록은 서버에서 직접 씁니다. 원격으로 쓰는 길은 만들지 않았습니다.
- 서명된 커밋이 할 수 있는 일에도 테두리를 둡니다. 저장소의 Dockerfile을 빌드하고 컨테이너로 실행하는 것까지는 믿지만, 그 컨테이너가 호스트에 손을 뻗는 설정은 서버가 허락한 것만 통과합니다([정책 검사](#compose-정책-검사)). 서버 스크립트 방식(`/etc/signet/deploy/<스택>.sh`)은 root가 직접 쓴 절차라 이 검사를 거치지 않습니다.
- 배포 폴더의 주인은 서명 없이도 배포 내용을 바꿀 수 있는 자리입니다. 그래서 로그인할 수 없는 계정이나 root여야 합니다.
- GitHub 토큰에는 읽기 권한만 줍니다. 새더라도 저장소를 바꿀 수 없습니다. CI 결과는 품질 확인용이고 보안 판단에는 쓰지 않습니다.
