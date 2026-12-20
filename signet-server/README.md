# signet-server

GitHub에 올라온 커밋 가운데 **등록해 둔 키로 서명된 것만** 서버에 배포하는 프로그램입니다. 배포 결과와 서버 상태는 HTTP 창구로 볼 수 있습니다. 창구는 기본이 읽기 전용이고, 계정을 만들어 두면 앱에서 키 등록과 스택 관리 요청도 받습니다. 계정까지 signet이 직접 가지고 있어서 다른 프로그램이나 웹 서비스에 기대지 않습니다.

Python 표준 라이브러리만 써서 따로 설치할 패키지가 없고, systemd 유닛으로 돕니다. 웹훅은 쓰지 않습니다. 서버가 1분마다 GitHub를 조회하는 방식이라 GitHub에서 서버로 들어오는 연결이 없습니다. GitHub 계정이나 저장소가 뚫리더라도 서명 키가 없으면 서버에는 아무것도 배포되지 않습니다.

문서가 길어서 차례를 적어 둡니다. 처음 설치한다면 "설치 따라 하기"부터 "배포 켜기"까지 순서대로 읽으면 됩니다.

- [동작 흐름](#동작-흐름)과 [구성 요소](#구성-요소): 어떻게 생긴 프로그램인지
- [설치 따라 하기](#설치-따라-하기): 받기, 설치, 배포 키, `projects.toml`, 서명 키, 확인
- [GitHub 토큰](#github-토큰): 언제 필요하고, 어떻게 발급해서 어디에 두는지
- [조회 창구 열기](#조회-창구-열기)
- [배포 켜기](#배포-켜기): 배포 폴더, 배포 절차, 첫 배포, `enforce`
- [배포가 처리되는 과정](#배포가-처리되는-과정): 판정 순서, 단계, 파일 반영, 기록, 실패와 되돌리기
- [저장소의 signet.config.toml](#저장소의-signetconfigtoml)과 [도메인 연결](#도메인-연결-선택)
- [앱에서 등록하고 스택 관리하기](#앱에서-등록하고-스택-관리하기-선택)
- [운영](#운영), [파일 위치](#파일-위치), [보안 설계](#보안-설계)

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
                              리버스 프록시 ──▶ 클라이언트 앱 (상태·알림 조회)
```

커밋이 배포되려면 세 가지가 모두 맞아야 합니다.

1. 브랜치 끝 커밋이 `/etc/signet/allowed_signers`에 있는 키로 서명돼 있습니다.
2. 끝 커밋이 지금 배포본의 후속 커밋입니다. 되돌리거나 갈라진 이력은 거부합니다.
3. 스택에 `ci_workflow`를 적었다면 그 GitHub Actions 워크플로가 통과했습니다.

## 구성 요소

일을 부품 여러 개로 나눠 두었습니다. 부품끼리는 파일로만 주고받고, 권한이 필요 없는 일은 권한 없는 계정이 맡습니다.

| 부품 | 실행 | 계정 | 하는 일 |
|---|---|---|---|
| 감시 `watch` | 1분 타이머 | `signet` | GitHub 브랜치를 조회하고, 새 커밋을 묶음(bundle)으로 넘깁니다 |
| 검증 `verify` | 감시가 넘기면 | root | 묶음을 root 보관소로 옮기고 서명을 판정해 사건으로 기록합니다 |
| 배포 `deploy` | 30초 타이머 | root | `enforce` 스택에서 조건을 확인하고, 파일을 반영하고, 배포 절차를 실행합니다 |
| 수집 `collect` | 1분 타이머 | root | 컨테이너·디스크·UPS·백업·인증서 상태를 모읍니다. 달라진 것은 사건으로 남깁니다 |
| 창구 `serve` | 상주 | `signet-ops` | 기록 파일을 읽어 HTTP로 응답합니다. 계정을 만들어 두면 앱의 등록·로그인 요청도 받아 요청 파일로 넘깁니다 |
| 등록 `enroll` | 요청 파일이 놓이면 | root | 서명 키 등록, 스택 추가·제외 요청을 다시 검사해서 반영합니다 (선택 기능) |
| 저장소 목록 `repos` | 요청이 있을 때 | root | 토큰 주인의 저장소와 브랜치를 조회합니다 (선택 기능) |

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

### 1. 필요한 것

| 무엇 | 왜 |
|---|---|
| systemd가 있는 Linux | 부품이 전부 systemd 유닛과 타이머입니다 |
| Python 3.11 이상 | 설정을 `tomllib`로 읽습니다 |
| git 2.34 이상 | SSH 서명 검증(`gpg.format=ssh`)이 이 버전부터 됩니다 |
| OpenSSH (`ssh`, `ssh-keygen`) | GitHub 접속, 서명 검증, 키 지문 계산 |
| rsync, tar, `setpriv`(util-linux) | 배포 폴더에 파일을 반영할 때 씁니다 |
| docker와 compose 플러그인 | 정해진 배포 절차(`template = "compose"`)를 쓸 때 |
| curl | 도메인 연결을 쓸 때 (주소 확인) |

있으면 쓰고 없어도 되는 것도 있습니다. `upsc`(UPS), `fail2ban-client`(차단 IP), `apt-check`(업데이트 수)가 그렇습니다. 없으면 그 항목만 비어서 나옵니다.

```bash
# Debian·Ubuntu 기준
sudo apt install git rsync openssh-client python3 curl
python3 --version    # 3.11 이상
git --version        # 2.34 이상
```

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
python3 -I -m unittest discover -s tests     # 시험 (선택)
sudo ./install.sh                            # 설치본과의 차이를 보여 주고 물어본 뒤 설치합니다. --yes 를 붙이면 묻지 않습니다
```

`install.sh`가 만드는 것은 이렇습니다.

| 무엇 | 내용 |
|---|---|
| 계정 | `signet`(감시), `signet-ops`(조회 창구). 둘 다 로그인할 수 없는 시스템 계정입니다 |
| `/usr/local/lib/signet/` | 코드, `templates/compose.sh`, 설치한 커밋을 적은 `VERSION.json` |
| `/etc/signet/` | 설정. `projects.toml`, `allowed_signers`, `ops-tokens`는 **없을 때만** 예시로 만듭니다. 이미 있으면 건드리지 않습니다 |
| `/etc/signet/watch/` | 배포 키와 `known_hosts`를 둘 곳 (root:signet 750) |
| `/etc/signet/deploy/` | 서버 스크립트 방식의 배포 절차를 둘 곳 (root 700) |
| `/var/lib/signet/` | 받은 커밋, 기록 파일, 배포 로그 |
| systemd 유닛 | `signet-watch`·`signet-collect`·`signet-deploy` 타이머, `signet-verify`·`signet-enroll`·`signet-repos` 경로 유닛, `signet-ops` 서비스. 설치하면서 켭니다 |

설치 직후의 `projects.toml`은 스택이 하나도 없는 관찰 모드입니다. 타이머는 돌지만 아무 일도 하지 않으니 안심하고 다음 단계로 넘어가면 됩니다.

```bash
systemctl list-timers 'signet-*'      # 타이머 세 개가 보이면 정상입니다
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

GitHub의 호스트 키도 등록합니다. 이것은 처음 한 번만 하면 됩니다.

```bash
ssh-keyscan -t ed25519 github.com | sudo tee /etc/signet/watch/known_hosts
ssh-keygen -lf /etc/signet/watch/known_hosts
```

두 번째 명령이 출력한 지문을 GitHub 문서의 "GitHub's SSH key fingerprints"와 꼭 대조해 보세요. 다르면 쓰면 안 됩니다. 감시는 이 파일에 없는 호스트에는 접속하지 않습니다.

### 5. `projects.toml` 처음 채우기

서버 설정은 `/etc/signet/projects.toml` 하나에 다 들어 있습니다(root 소유). 설치가 넣어 둔 예시를 고쳐서 스택을 적습니다.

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
| `branch` | ○ | 볼 브랜치 |
| `deploy_dir` | 배포할 때 | 파일을 반영할 폴더. 미리 만들어 두어야 합니다. 이 폴더 **주인의 권한**으로 파일을 씁니다 |
| `mode` | | 이 스택만 `observe`/`enforce`를 다르게 둘 때 |
| `template` | | `"compose"`면 정해진 절차를 씁니다. 없으면 `/etc/signet/deploy/<이름>.sh`를 씁니다 |
| `require` | | 배포 전에 있어야 하는 파일·폴더. 예: `[".env", "/srv/data/myapp"]`. 없으면 배포하지 않습니다 |
| `ci_workflow` | | 예: `"ci.yml"`. 이 워크플로가 통과할 때까지 기다립니다. [GitHub 토큰](#github-토큰)이 필요합니다 |
| `deploy_user` | | 파일을 쓸 계정을 폴더 주인과 다르게 할 때 |
| `deployed_git_dir`, `deployed_commit_file` | | signet을 쓰기 전부터 돌던 스택에서 지금 배포본이 무엇인지 알려 주는 방법. 둘 중 하나만 씁니다 |

스택 말고 적을 수 있는 표는 이렇습니다.

| 표 | 뜻 |
|---|---|
| `[ops] listen` | 조회 창구의 주소. 바꾸면 `signet-ops`를 다시 시작해야 합니다 |
| `[host] disks`, `ups`, `cert_host` | 수집할 것. `ups = "이름@localhost"`(NUT), `cert_host = "example.com"`(이 서버 443의 인증서 만료일) |
| `[backups.<이름>]` | `dir`, `pattern`, `max_age_hours`. 그 폴더의 최신 파일이 기한 안에 만들어졌는지 봅니다 |
| `[edge]` | [도메인 연결](#도메인-연결-선택) |
| `[remote_stacks]` | [앱에서 스택 관리](#앱에서-등록하고-스택-관리하기-선택) |

전체 예시는 [etc/projects.example.toml](etc/projects.example.toml)에 있습니다.

고친 내용은 다음 주기에 바로 읽으니 서비스를 다시 시작할 필요가 없습니다. 예외는 `[ops] listen`을 바꿨을 때의 `signet-ops` 하나입니다.

다만 문법이 틀리면 모든 부품이 멈춥니다. 저장한 뒤에 한 번 읽혀 보는 습관을 들이면 좋습니다.

```bash
python3 -c 'import tomllib; tomllib.load(open("/etc/signet/projects.toml","rb")); print("ok")'
```

### 6. 서명 키 등록

커밋에 서명하는 PC의 **공개 키**를 `/etc/signet/allowed_signers`에 한 줄 넣습니다.

```bash
sudoedit /etc/signet/allowed_signers
```

```
alice namespaces="git" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA… desk-pc
```

형식은 `<이름> namespaces="git" <키 종류> <공개 키> [설명]`입니다. `<이름>`은 기록에 서명한 사람으로 남습니다.

PC에서는 git에 SSH 서명을 켜 두어야 합니다(`gpg.format ssh`, `user.signingkey`, `commit.gpgsign true`). [signet-client](../signet-client/)를 쓰면 키 보관과 이 설정을 앱이 맡아 줍니다. 앱에서 계정으로 키를 등록하게 하는 방법은 [아래](#앱에서-등록하고-스택-관리하기-선택)에 따로 적었습니다.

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

GitHub 화면의 메뉴 이름은 가끔 바뀝니다. 위와 조금 다르더라도 fine-grained 토큰을 만들고, 고른 저장소에 읽기 권한만 준다는 점만 맞추면 됩니다.

### 두는 곳

`/etc/signet/gh-token`에 토큰 한 줄만 넣습니다. root만 읽을 수 있게(600) 만듭니다.

```bash
sudo install -o root -g root -m 600 /dev/null /etc/signet/gh-token
sudoedit /etc/signet/gh-token          # 토큰을 붙여 넣고 저장합니다
```

`echo <토큰> > …`처럼 명령줄에 토큰을 직접 적지 마세요. 셸 기록에 남습니다.

### 확인

```bash
sudo systemctl start signet-collect
cat /etc/signet/gh-owner               # 토큰 주인의 GitHub 아이디가 나오면 정상입니다
```

수집 부품이 토큰 주인의 아이디를 조회해서 `gh-owner`에 적어 둡니다. 토큰 파일이 바뀌면 다시 조회합니다.

토큰이 만료되면 CI 상태가 `unknown`이 됩니다. 그러면 `ci_workflow`를 적은 스택은 60분을 기다린 뒤 배포를 건너뜁니다. 새 토큰을 같은 파일에 덮어쓰면 해결됩니다.

만료는 따로 알려 줍니다. GitHub이 토큰을 거부하면(만료·폐기) `GitHub 토큰 거부됨` 사건(warning)을 한 번 내고, `/status`의 `github.token`이 `rejected`로 바뀝니다. 수집 부품이 6시간에 한 번씩 토큰이 통하는지 물어보므로, 다음 push를 기다리지 않고 알 수 있습니다. 새 토큰을 넣어 다시 통하면 `GitHub 토큰 정상` 사건이 납니다.

앱의 저장소 목록에는 이 토큰이 볼 수 있는 저장소만 나옵니다. 그리고 원격 스택 추가는 토큰 주인 계정의 저장소만 받습니다.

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

조회만 쓸 거라면 `GET`·`HEAD`가 아닌 요청을 프록시에서 끊어 두어도 됩니다(`@write not method GET HEAD` / `respond @write 405`). [앱에서 등록·스택 관리](#앱에서-등록하고-스택-관리하기-선택)를 쓰려면 `POST`도 창구까지 가야 합니다.

`signet setup-edge`로 Caddy를 띄웠다면 아래 설정은 이미 돼 있으니 이 부분은 건너뛰어도 됩니다([도메인 연결](#도메인-연결-선택)).

프록시가 컨테이너 안에 있으면 `127.0.0.1`로는 붙을 수 없습니다. 이럴 때는 창구가 그 docker 네트워크의 게이트웨이 주소에서 듣게 하고, 그 대역을 허용해 줍니다. 아래 주소는 docker 기본 브리지의 값입니다. 자기 네트워크의 값으로 바꿔서 쓰세요(`docker network inspect <네트워크>`로 볼 수 있습니다).

```toml
# /etc/signet/projects.toml
[ops]
listen = "172.17.0.1:3300"
```

```ini
# /etc/systemd/system/signet-ops.service.d/local.conf
[Service]
IPAddressAllow=172.17.0.0/16
```

```bash
sudo systemctl daemon-reload && sudo systemctl restart signet-ops
curl -H "Authorization: Bearer <토큰>" https://example.com/ops/v1/status
```

응답 형식은 [../docs/ops-api-spec.md](../docs/ops-api-spec.md)에, 응답 예시는 [../docs/examples](../docs/examples/)에 있습니다.

## 배포 켜기

관찰 모드에서 서명이 `valid`로 나오는 것을 확인한 다음에 하세요.

### 1. 배포 폴더 준비

`deploy_dir`은 미리 만들어 두어야 합니다. signet은 이 폴더 **주인의 권한**으로 파일을 씁니다. root로 쓰지 않습니다.

```bash
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin deploy   # 쓸 계정이 없을 때
sudo install -d -o deploy -g deploy -m 755 /srv/myapp
```

계정과 같은 이름의 그룹이 있어야 합니다. 그래서 위 명령에 `--user-group`을 붙였습니다.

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
- `::step:: 이름`을 출력한 줄이 단계의 경계가 됩니다. 기록의 `steps`와 `failed_step`에 이 이름이 남습니다.
- 종료 코드가 0이 아니면 실패입니다. 제한 시간은 40분입니다.
- 이 파일은 서버 설정입니다. 프로젝트 저장소에 무엇을 push하든 이 파일은 바뀌지 않습니다.
- 타이머로 돌 때는 `/usr`, `/boot`, `/etc`가 읽기 전용이고 `/tmp`도 따로 씁니다(유닛의 `ProtectSystem=full`, `PrivateTmp`). 손으로 돌릴 때는 이 제한이 없습니다. 손으로는 되는데 자동으로는 실패한다면 이것부터 의심해 보세요.

### 3. 손으로 한 번 배포

```bash
sudo python3 -I -B /usr/local/lib/signet/run.py deploy --stack myapp --force
```

`succeeded: <배포 번호>  (기록 …/deploy-logs/<배포 번호>.log)`가 나오면 된 것입니다. 실패하면 그 로그를 보세요.

**이 단계는 건너뛸 수 없습니다.** 자동 배포는 "새 커밋이 지금 배포본의 후속 커밋인가"를 확인하는데, 한 번도 배포한 적이 없는 스택은 지금 배포본이 무엇인지 모릅니다. 그 상태로 `enforce`를 켜면 `rejected`(`이력`, "현재 배포 커밋 확인 불가 · 수동 배포 필요")로 끝납니다. 손으로 한 번 배포해 두면 그 커밋이 기준이 됩니다.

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

## 배포가 처리되는 과정

배포를 켜 둔 뒤 서버 안에서 무슨 일이 일어나는지 적은 절입니다. 설치만 할 때는 건너뛰어도 되지만, 배포가 생각대로 되지 않을 때 여기를 보면 대개 까닭이 나옵니다.

### 언제 도나

`signet-deploy.timer`가 앞의 실행이 끝나고 30초 뒤에 다시 돕니다. 한 번 돌 때 스택을 차례로 하나씩 봅니다. 그래서 한 스택의 배포가 길어지면 다른 스택은 그동안 기다립니다.

### 판정 순서

스택마다 아래 순서로 확인하고, 걸리는 곳에서 멈춥니다.

| 순서 | 보는 것 | 걸리면 |
|---|---|---|
| 1 | 스택이 `enforce`인가 | 아무 일도 하지 않습니다 |
| 2 | 끝 커밋이 지금 배포본과 같거나, 이미 결론을 낸 커밋인가 | 아무 일도 하지 않습니다 |
| 3 | `deploy_dir`이 있는가, `require`의 파일이 있는가, 배포 절차 파일이 root 소유이고 남이 쓸 수 없는가 | `failed` · `설정` |
| 4 | 끝 커밋의 서명을 **지금 다시** 확인합니다. 검증 부품이 내린 판정을 그대로 믿지 않습니다 | `rejected` · `서명` |
| 5 | 끝 커밋이 지금 배포본의 후속 커밋인가 | `rejected` · `이력` |
| 6 | `ci_workflow`가 통과했는가 | 기다리거나 `skipped` · `CI` |
| 7 | 실행 | |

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
| `체크아웃` | root 보관소에서 그 커밋의 파일을 `/var/lib/signet/stage/<스택>`에 풉니다 |
| `프로젝트 설정` | 푼 파일의 `signet.config.toml`을 읽어 검사합니다. 틀렸을 때만 기록에 나옵니다 |
| `파일 동기화` | 푼 파일을 배포 폴더에 반영합니다 ([아래](#파일이-반영되는-방식)) |
| 배포 절차의 단계들 | 정해진 절차 또는 서버 스크립트. `::step::` 줄마다 단계 하나입니다 |
| `도메인 연결` | `[edge]`를 쓰는 서버에서, 스택의 블록이 달라졌을 때 ([도메인 연결](#도메인-연결-선택)) |
| `접속 확인` | 저장소가 `[check]`를 적었을 때. 그 주소가 2xx·3xx로 답하는지 인증서까지 봅니다 |

다 끝나면 `deploy_succeeded` 사건을 내고 그 커밋을 지금 배포본으로 적습니다.

### 정해진 절차 (compose)

`template = "compose"`인 스택은 `templates/compose.sh`가 배포 폴더에서 아래 일을 합니다.

| 단계 | 명령 | 비고 |
|---|---|---|
| `Compose 설정 확인` | compose 파일이 있는지 보고 `docker compose config --services` | 없으면 실패 |
| `이미지 빌드` | `docker compose build` | |
| `배포 전: <이름>` | `docker compose run --rm -T <서비스> <명령>` | 저장소의 `[deploy] before`. 새 이미지로 한 번 실행합니다. DB 마이그레이션을 넣는 자리입니다 |
| `컨테이너 교체·확인` | `docker compose up -d` → 옛 이미지로 남은 컨테이너 다시 만들기 → `docker compose up -d --wait` | 모든 컨테이너가 실행되고, `healthcheck`가 있는 서비스는 `healthy`가 될 때까지 기다립니다(기본 180초). 안 되면 `docker compose ps -a`와 로그 끝 60줄을 기록에 남기고 실패합니다 |
| `배포 후: <이름>` | `docker compose exec -T <서비스> <명령>` | 저장소의 `[deploy] after`. 올라온 컨테이너 안에서 실행합니다 |
| `이미지 정리` | `docker image prune -f` | 성공하든 실패하든 마지막에 돕니다 |

헬스체크는 저장소의 compose 파일이나 Dockerfile이 정합니다. signet은 docker의 판정을 따를 뿐입니다.

`[deploy]`의 단계는 **그 스택의 컨테이너 안에서만** 돕니다. 저장소에 든 스크립트를 서버에서 직접 실행하는 일은 없습니다. 호스트에서 해야 하는 일이 있으면 서버 스크립트 방식을 쓰세요. 반대로 서버 스크립트를 쓰는 스택에서는 저장소의 `[deploy]`를 쓰지 않고, 기록에 그렇게 남깁니다.

알려진 문제가 하나 있습니다. 지금은 중간 단계가 실패해도 `이미지 정리`가 뒤따라 돌기 때문에, 기록의 `failed_step`이 `이미지 정리`로 남습니다. 실제로 어느 단계에서 멈췄는지는 배포 로그에서 확인해야 합니다.

### 파일이 반영되는 방식

root 소유 보관소에서 커밋을 꺼내 임시 폴더에 풀고, 배포 폴더에는 **그 폴더 주인의 권한**으로 덮어씁니다(`rsync`, 내용이 다른 파일만). 배포 폴더 안에서 git을 실행하지 않습니다.

지우는 것은 **이전 배포본에 있었고 새 커밋에서 없어진 파일**뿐입니다. 배포 폴더에만 있는 자료(업로드된 파일, 백업 등)는 그대로 둡니다.

`.env`, compose override 파일, `.git`, `.github`는 저장소에 있더라도 반영하지 않습니다.

### 결과와 기록

| 결과 | 뜻 | 사건 |
|---|---|---|
| `succeeded` | 모든 단계를 통과했습니다 | `deploy_started`, `deploy_succeeded` |
| `failed` | 단계 하나가 실패했습니다. 파일은 이미 새 커밋 상태일 수 있습니다 | `deploy_failed` (critical) |
| `rejected` | 서명 또는 이력 조건에 걸렸습니다. 파일에는 손대지 않았습니다 | `deploy_rejected` (critical) |
| `skipped` | CI 실패, 시간 초과, 실행 없음 | `deploy_skipped` |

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

배포 도중에 서버가 꺼졌다면 다음 주기에 그 배포를 실패(`중단`)로 기록하고 `배포 중단` 사건(critical)을 냅니다. 저절로 다시 돌리지는 않습니다. 앱의 "재배포…"나 위의 `--force`로 다시 배포해 주세요. 그 사이에 새 커밋이 올라왔다면 그 커밋은 평소대로 배포됩니다.

### 되돌리기

```bash
sudo python3 -I -B /usr/local/lib/signet/run.py deploy --stack myapp --force --commit <40자 커밋 번호>
```

그 브랜치에 push된 적이 있는 커밋만 됩니다.

주의할 점이 있습니다. **`enforce`인 스택은 되돌린 뒤 다음 주기에 브랜치 끝 커밋을 다시 배포합니다.** 끝 커밋이 되돌린 커밋의 후속 커밋이라 조건에 맞기 때문입니다. 되돌린 상태로 두려면 먼저 그 스택을 `mode = "observe"`로 바꾸거나, 되돌리는 커밋(revert)을 서명해서 push하세요.

## 저장소의 signet.config.toml

마이그레이션, 확인 주소, 도메인처럼 프로젝트가 아는 것은 프로젝트 저장소 최상위의 `signet.config.toml`에 둡니다. 없어도 됩니다. 이 파일은 **서명한 커밋에 든 값만** 적용됩니다.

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
- 도메인(`[expose]` 또는 `[edge]`·`[services]`·`[hosts]`)과 확인 주소(`[check]`)는 바로 아래 절에서 다룹니다.

전체 규칙은 [명세 6.7](../docs/ops-api-spec.md)에, 예시는 [docs/examples/shop/](../docs/examples/shop/)에 있습니다.

## 도메인 연결 (선택)

프로젝트를 배포할 때 `https://blog.example.com` 같은 주소까지 자동으로 열어 주는 기능입니다. 쓰지 않아도 배포는 그대로 됩니다. 주소를 직접 관리하고 싶다면 이 절은 건너뛰어도 됩니다.

### signet은 Caddy를 씁니다

주소 연결과 HTTPS는 signet이 직접 하지 않고 [Caddy](https://caddyserver.com)라는 웹 서버에 맡깁니다. 둘이 맡는 일은 이렇게 나뉩니다.

- Caddy는 80·443 포트에서 방문자의 요청을 받아 프로젝트 컨테이너로 넘겨줍니다. HTTPS 인증서도 Let's Encrypt에서 알아서 받아 오고 갱신합니다.
- signet은 프로젝트마다 Caddy 설정 파일을 하나씩 써 주고, Caddy에게 다시 읽으라고 알립니다. 잘못된 설정이면 반영하지 않고, 반영한 뒤 사이트가 죽으면 되돌립니다.

Caddy는 docker 컨테이너로 돌아야 합니다. signet이 프로젝트 컨테이너를 docker 네트워크 안의 이름으로 연결하기 때문입니다. nginx 같은 다른 웹 서버는 지원하지 않습니다.

### 먼저 서버 상태를 살펴봅니다

어떤 경우에 해당하는지 모르겠다면 이 명령부터 실행하세요. 아무것도 바꾸지 않고 살펴보기만 합니다.

```bash
signet setup-edge --check
```

```
서버를 살펴봤습니다.
  docker                   있음
  Caddy 컨테이너           없음
  서버에 직접 설치된 Caddy 없음
  80번 포트                비어 있음
  443번 포트               비어 있음
  signet 의 도메인 연결    아직 없음

Caddy 를 새로 띄울 수 있는 상태입니다. 진행하려면:  sudo signet setup-edge <도메인>
```

결과에 따라 아래 네 경우 가운데 하나를 따라가면 됩니다. 명령이 어느 경우인지 판단해서 할 일을 알려 줍니다.

| 살펴본 결과 | 해당하는 경우 |
|---|---|
| Caddy가 어디에도 없고 80·443 포트가 비어 있다 | [경우 1](#경우-1-caddy가-없는-서버) |
| Caddy 컨테이너가 "웹 서버로 사용 중"이다 | [경우 2](#경우-2-이미-caddy-컨테이너를-쓰고-있는-서버) |
| 서버에 직접 설치된 Caddy가 "실행 중"이다 | [경우 3](#경우-3-서버에-직접-설치한-caddy가-있는-서버) |
| 80·443 포트를 다른 프로그램(nginx, apache 등)이 쓰고 있다 | [경우 4](#경우-4-다른-웹-서버가-있는-서버) |

### 경우 1: Caddy가 없는 서버

명령 하나로 끝납니다. 도메인은 `https://` 없이 이름만 적습니다.

```bash
sudo signet setup-edge example.com
```

무엇을 할지 먼저 보여 주고 진행할지 묻습니다. `y`를 누르면 이 순서로 진행합니다.

| 단계 | 하는 일 |
|---|---|
| 1 | docker 네트워크 `signet-edge`를 만듭니다. Caddy와 프로젝트 컨테이너가 여기서 만납니다 |
| 2 | `/etc/signet/edge/`에 Caddy 설정(`Caddyfile`)과 `docker-compose.yml`을 만듭니다 |
| 3 | Caddy 컨테이너 `signet-edge`를 띄웁니다. 처음에는 이미지를 내려받느라 1~2분 걸립니다 |
| 4 | `/etc/signet/projects.toml`에 `[edge]`를 더하고, 창구가 Caddy의 요청을 받도록 `[ops] listen`을 바꿉니다. 바꾸기 전 내용은 `projects.toml.before-edge`로 남깁니다 |
| 5 | 창구가 Caddy를 거쳐 응답하는지 확인합니다 |

이미 돌고 있는 프로젝트 컨테이너와 서버 방화벽은 건드리지 않습니다.

끝나면 **직접 해야 할 일 세 가지**를 화면에 알려 줍니다.

1. **DNS에 주소 등록하기.** 도메인을 산 곳이나 Cloudflare 같은 DNS 서비스에서 합니다. signet은 DNS를 건드리지 않습니다.

   | 이름 | 가리킬 곳 | 쓰임 |
   |---|---|---|
   | `signet.example.com` | 이 서버의 공인 IP | Signet 앱이 접속하는 주소 |
   | `*.example.com` 또는 프로젝트마다 쓸 이름 | 이 서버의 공인 IP | 프로젝트 주소 |

2. **밖에서 80·443 포트로 서버에 닿게 하기.** 집이나 사무실이면 공유기의 포트 포워딩에 두 포트를 넣습니다. 서버 방화벽을 쓰고 있으면 두 포트를 엽니다(ufw라면 `sudo ufw allow 80,443/tcp`). 이 두 가지가 돼 있어야 Caddy가 인증서를 받아 올 수 있습니다.

3. **Signet 앱에 서버 주소 넣기.** `https://signet.example.com/ops/v1`입니다. 계정이 아직 없으면 `sudo signet add-account <아이디>`로 먼저 만듭니다.

**서버 방화벽을 쓰고 있을 때.** Caddy 컨테이너에서 창구로 가는 연결을 방화벽이 막으면, 5단계에서 실패하고 넣어야 할 명령을 그대로 알려 줍니다. 예를 들면 이렇습니다.

```
Caddy 는 떴습니다. 다만 서버 방화벽(ufw)이 Caddy 컨테이너에서 창구로 가는 길을 막고 있습니다.
아래 명령으로 그 길 하나만 열어 주세요. 밖으로 여는 것이 아니라 서버 안의 컨테이너에서 오는 연결만 허용합니다.

     sudo ufw allow from 172.22.0.0/16 to 172.22.0.1 port 3300 proto tcp comment 'signet-edge'
```

이 명령을 넣으면 바로 연결됩니다. `setup-edge`를 다시 실행할 필요는 없습니다. signet이 방화벽을 직접 바꾸지 않는 것은, 방화벽 규칙은 서버 주인이 알고 넣어야 한다고 보기 때문입니다.

쓸 수 있는 옵션입니다.

| 옵션 | 뜻 |
|---|---|
| `--ops-host signet.example.com` | 창구를 열 주소. 적지 않으면 `signet.<도메인>`입니다 |
| `--email me@example.com` | 인증서에 문제가 생겼을 때 Let's Encrypt가 알려 줄 메일 주소 |
| `--local-certs` | 공인 인증서 대신 Caddy가 직접 만든 인증서를 씁니다. 인터넷에 열지 않는 내부망이나 시험용입니다. 브라우저와 앱에 인증서 경고가 뜹니다 |
| `--http-port`, `--https-port` | 바깥에 여는 포트. 80·443이 아니면 공인 인증서를 받을 수 없으니 `--local-certs`와 함께 씁니다 |
| `--yes` | 묻지 않고 진행합니다 |

### 경우 2: 이미 Caddy 컨테이너를 쓰고 있는 서버

signet이 Caddy를 하나 더 띄우면 80·443 포트가 겹칩니다. 그래서 새로 띄우지 않고 **지금 쓰는 Caddy에 연결**합니다. 지금 설정에서 지우는 것은 없고 몇 줄을 더합니다. `sudo signet setup-edge example.com`을 실행하면 컨테이너 이름을 채워서 아래 내용을 그대로 보여 줍니다.

1. **Caddyfile 맨 위 전역 블록에 한 줄 더하기.** signet이 사이트를 끊지 않고 설정을 다시 읽히는 통로입니다. 컨테이너 안에서만 열리고 네트워크로는 열리지 않습니다.

   ```
   {
       admin unix//config/admin.sock
   }
   ```

   `admin off`라고 적혀 있었다면 그 줄을 이것으로 바꿉니다.

2. **Caddyfile 맨 끝에 한 줄 더하기.** signet이 프로젝트마다 써 주는 설정을 읽어 들입니다.

   ```
   import sites/*.caddy
   ```

3. **Caddy 컨테이너에 폴더 하나 연결하기.** compose 파일의 `volumes`에 더하고 `docker compose up -d`로 컨테이너를 다시 만듭니다. 이때 사이트가 몇 초 끊깁니다.

   ```yaml
   - /var/lib/signet/edge/sites:/etc/caddy/sites:ro
   ```

4. **`/etc/signet/projects.toml` 끝에 `[edge]` 붙여 넣기.** `<컨테이너>`는 Caddy 컨테이너 이름, `network`는 그 컨테이너가 붙어 있는 docker 네트워크 이름입니다(`docker inspect <컨테이너> --format '{{json .NetworkSettings.Networks}}'`로 볼 수 있습니다).

   ```toml
   [edge]
   domain    = "example.com"
   network   = "여기에-네트워크-이름"
   sites_dir = "/var/lib/signet/edge/sites"
   validate  = ["docker", "exec", "<컨테이너>", "caddy", "validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
   reload    = ["docker", "exec", "<컨테이너>", "caddy", "reload", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile", "--address", "unix//config/admin.sock"]
   adapt     = ["docker", "exec", "<컨테이너>", "caddy", "adapt", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
   check_urls = ["https://example.com/"]
   ```

다 했으면 `signet setup-edge --check`를 실행해서 `signet 의 도메인 연결` 줄에 "설정됨"이 나오는지 봅니다.

두 가지를 더 챙기면 좋습니다.

- Caddyfile과 그 폴더는 root만 고칠 수 있게 둡니다. signet이 root로 그 설정을 검사하고 반영하기 때문에, 다른 계정이 그 파일을 고칠 수 있으면 그 계정이 사이트 전체를 바꿀 수 있게 됩니다.
- 이미 운영 중인 사이트를 signet에 맡기려면, 지금 Caddyfile에 있는 그 사이트의 블록을 `/etc/signet/edge-base/<스택>.caddy`로 옮겨 둡니다. 저장소에 설정이 들어오기 전까지 signet이 그 블록을 그대로 써서, 옮기는 동안 사이트가 끊기지 않습니다.

창구(`/ops/*`)를 밖에서 보게 하는 방법은 [조회 창구 열기](#조회-창구-열기)에 있습니다.

### 경우 3: 서버에 직접 설치한 Caddy가 있는 서버

`apt install caddy`처럼 서버에 직접 설치해서 systemd로 돌리는 Caddy입니다. **이 Caddy는 signet과 연결할 수 없습니다.** signet은 프로젝트 컨테이너를 docker 네트워크 안의 이름(`blog-web` 같은)으로 연결하는데, 컨테이너 밖에서 도는 Caddy는 그 이름을 알 수 없습니다.

둘 중 하나를 고릅니다.

**가) signet이 띄우는 Caddy로 옮기기**

```bash
sudo cp /etc/caddy/Caddyfile ~/Caddyfile.backup     # 1. 지금 설정을 보관합니다
sudo systemctl disable --now caddy                  # 2. 지금 Caddy 를 끕니다
sudo signet setup-edge example.com                  # 3. 경우 1 과 같습니다
```

그다음 보관해 둔 설정의 사이트들을 `/etc/signet/edge/Caddyfile`에 옮겨 적고 반영합니다. 2번과 3번 사이에는 사이트가 열리지 않으니 한가한 시간에 하세요.

```bash
docker exec signet-edge caddy reload --config /etc/caddy/Caddyfile --address unix//config/admin.sock
```

옮겨 적을 때 하나만 주의하면 됩니다. 예전 설정에서 `reverse_proxy localhost:8000`처럼 서버 자신을 가리키던 곳은, 컨테이너 안에서는 `localhost`가 컨테이너 자신이라 통하지 않습니다. 그 프로그램을 docker 네트워크 `signet-edge`에 붙이고 그 이름으로 적어야 합니다.

**나) 지금 Caddy를 그대로 쓰기**

도메인 연결 기능 없이 signet을 씁니다. 배포는 그대로 되고, 주소 연결만 지금처럼 직접 관리합니다. 더 할 일은 없습니다.

설치만 돼 있고 꺼져 있는 Caddy는 문제가 되지 않습니다. `setup-edge`가 그대로 두고 진행합니다. 다만 나중에 그 Caddy를 켜면 포트가 겹칩니다.

### 경우 4: 다른 웹 서버가 있는 서버

nginx나 apache가 80·443 포트를 쓰고 있으면 Caddy를 띄울 수 없습니다. 웹 서버는 한 포트에 하나만 열 수 있습니다. 무엇이 쓰고 있는지는 `sudo ss -ltnp | grep -E ':(80|443) '`로 볼 수 있습니다.

이럴 때는 둘 중 하나를 고릅니다.

- 그 웹 서버를 끄고 Caddy로 옮깁니다. 끈 뒤 `sudo signet setup-edge example.com`을 실행하고, 그 웹 서버가 내보내던 사이트를 `/etc/signet/edge/Caddyfile`에 Caddy 문법으로 다시 적습니다.
- 그 웹 서버를 그대로 두고, 도메인 연결 없이 signet을 씁니다. 배포는 그대로 됩니다. 창구를 밖에서 보려면 그 웹 서버에서 `/ops/`를 창구로 넘기도록 직접 설정합니다.

### 프로젝트에서 주소 열기

서버 준비가 끝났으면, 프로젝트 저장소의 `signet.config.toml`에 이렇게 적고 서명한 커밋을 올립니다. 배포가 끝날 때 `https://blog.example.com`이 열립니다.

```toml
[expose]
subdomain = "blog"      # 하위 도메인만 적습니다. 뒤의 example.com 은 서버 설정에서 붙습니다
service   = "web"       # compose 파일의 서비스 이름
port      = 8000        # 그 서비스가 듣는 포트

[check]
path = "/healthz"       # 선택. 배포 뒤 실제 주소로 접속해서 확인합니다
```

경로마다 규칙이 다르거나 주소가 여러 개인 프로젝트는 Caddy 블록을 저장소에 직접 두는 방식을 씁니다. 형식은 [명세](../docs/ops-api-spec.md) 6.7절에 있습니다.

### 배포 때 일어나는 일

1. 커밋의 `signet.config.toml`을 읽고 값을 검사합니다. 다른 스택이 쓰는 이름과 `reserved`의 이름은 거부합니다. 직접 방식의 블록은 최상위 구조, 지시어, 넘길 곳을 검사합니다.
2. 서비스를 `network`에 `<스택>-<서비스>`라는 이름으로 붙입니다. 이미 그렇게 붙어 있으면 넘어가고, 아니면 배포 폴더에 compose override를 만듭니다. 서버에 직접 쓴 override가 있는 스택은 거기에 별칭을 적어 줘야 합니다. 없으면 무엇을 추가해야 하는지 알려 주면서 실패합니다.
3. 배포 절차가 끝나면 `sites_dir/<스택>.caddy`를 씁니다. 내용이 그대로면 여기서 끝납니다.
4. `validate` → `adapt`로 바꾸기 전후 비교(이 스택의 호스트 밖은 그대로여야 합니다) → `reload` → `check_urls` 확인 순서로 진행합니다. 어디서든 실패하면 파일을 이전 내용으로 되돌리고(이미 반영했으면 다시 반영하고) 배포를 실패로 끝냅니다. 원래부터 죽어 있던 주소는 판정에서 뺍니다.
5. 새 이름이 DNS에서 조회되지 않으면 `dns_missing` 사건을 냅니다.
6. `[check]`가 있으면 그 주소를 인증서까지 확인합니다(첫 주소는 최대 90초).

스택의 블록은 이런 순서로 정해집니다. 저장소 설정이 있으면 그것으로 만든 블록을 쓰고, 없으면 `base_dir`의 기본 블록을 쓰고, 그것도 없으면 블록이 없습니다. 설정에서 빠진(제외된) 스택이 저장소 설정으로 열어 둔 블록은 다음 배포 주기에 걷어 냅니다.

### `[edge]` 설정 항목

`setup-edge`가 써 주는 내용이고, 경우 2에서는 직접 적습니다. `[edge]`가 없으면 signet은 저장소의 도메인 설정을 무시합니다.

| 항목 | 필수 | 뜻 |
|---|---|---|
| `domain` | ○ | 하위 도메인 뒤에 붙는 도메인 |
| `network` | ○ | Caddy 컨테이너가 붙어 있는 docker 네트워크. 이미 있어야 합니다 |
| `sites_dir` | ○ | 스택마다 `<스택>.caddy`를 쓰는 폴더. Caddy에 읽기 전용으로 연결합니다 |
| `validate`, `reload` | ○ | 설정을 검사하고 다시 읽히는 명령 |
| `adapt` | | 바꾸기 전후를 비교하는 데 쓰는 명령. 있으면 한 스택이 다른 사이트를 건드리는 것을 막습니다 |
| `check_urls` | | 설정을 바꾼 뒤에도 응답해야 하는 주소들 |
| `check_resolve` | | 확인할 때 DNS 대신 이 주소로 직접 붙습니다. 보통 `127.0.0.1` |
| `site_template` | | 간단 방식 블록의 틀. `{host}` `{upstream}` `{stack}`을 씁니다 |
| `base_dir` | | 스택별 기본 블록 폴더. 기본값은 `/etc/signet/edge-base` |
| `reserved` | | 프로젝트가 쓸 수 없는 하위 도메인 |
| `lan` | | 직접 방식 블록의 `{signet.lan}`에 들어갈 내부망 대역 |

### 되돌리기

`setup-edge`로 만든 것을 걷어 내려면 이렇게 합니다. 프로젝트 컨테이너는 그대로 남습니다.

```bash
docker compose -f /etc/signet/edge/docker-compose.yml down
sudo cp /etc/signet/projects.toml.before-edge /etc/signet/projects.toml
sudo rm /etc/systemd/system/signet-ops.service.d/edge.conf
sudo systemctl daemon-reload && sudo systemctl restart signet-ops
```

방화벽에 규칙을 넣었다면 그것도 지웁니다. 발급받은 인증서까지 지우려면 첫 줄 끝에 `-v`를 붙입니다.

### 잘 안 될 때

| 증상 | 볼 곳 |
|---|---|
| 주소로 접속이 안 된다 | DNS가 서버를 가리키는지(`dig +short blog.example.com`), 80·443 포트가 밖에서 열려 있는지 |
| 인증서 경고가 뜬다 | `docker logs signet-edge`에 발급 실패 이유가 나옵니다. 대개 DNS나 포트 문제입니다 |
| 앱이 서버에 접속하지 못한다 | `curl -i https://signet.example.com/ops/v1/status`가 401이면 정상입니다. 502면 방화벽이 Caddy에서 창구로 가는 길을 막고 있습니다 |
| 배포가 "도메인 연결"에서 실패한다 | 배포 기록에 Caddy가 알려 준 이유가 그대로 남습니다. 사이트는 이전 설정으로 되돌려져 있습니다 |
| 지금 상태를 모르겠다 | `signet setup-edge --check` |

## 앱에서 등록하고 스택 관리하기 (선택)

[signet-client](../signet-client/)에서 서명 키를 등록하고 스택을 추가·제외·재배포하려면, 요청한 사람이 누구인지 확인할 **계정**이 있어야 합니다. 계정은 signet이 직접 가지고 확인합니다. 다른 프로그램이나 웹 서비스가 필요하지 않습니다.

계정이 없어도 서버는 잘 동작합니다. 그때는 서명 키를 `allowed_signers`에 직접 넣고, 창구는 `token.sh`로 낸 토큰으로 보면 됩니다. 다만 앱은 서명 도구로만 쓰게 됩니다. 앱이 조회 토큰을 받는 길이 계정 등록뿐이기 때문입니다.

### signet에 계정 만들기

서버에서 root로 실행합니다. 계정은 여러 개 만들 수 있습니다.

```sh
sudo signet add-account alice      # 비밀번호를 두 번 묻습니다 (10자 이상)
sudo signet set-otp alice          # 인증 앱에 넣을 키와 주소를 보여 주고, 6자리 코드를 한 번 확인한 뒤 저장합니다
sudo signet list-accounts
```

| 명령 | 하는 일 |
|---|---|
| `signet add-account <이름>` | 계정을 만듭니다. 이름은 소문자로 시작, 소문자·숫자·`._-`, 32자까지 |
| `signet passwd <이름>` | 비밀번호를 바꿉니다 |
| `signet set-otp <이름>` | OTP를 켭니다. 다시 실행하면 새 키로 바뀝니다 (폰을 바꿨을 때) |
| `signet clear-otp <이름>` | OTP를 끕니다 |
| `signet remove-account <이름>` | 계정을 지웁니다 |
| `signet list-accounts` | 계정과 OTP 상태를 보여 줍니다 |

- 계정이 하나라도 있으면 창구가 앱의 요청(`POST /ops/v1/signers`, `/session`, `/stacks` …)을 직접 받습니다. 하나도 없으면 창구는 조회(GET)만 받고 나머지에는 404로 답합니다. 창구를 다시 시작할 필요는 없습니다.
- OTP는 선택입니다. 켜지 않은 계정은 비밀번호만으로 키 등록과 스택 추가·제외·재배포를 모두 할 수 있습니다. 켠 계정은 그때마다 6자리 코드도 확인합니다. 비밀번호가 새는 것만으로 서버에 키가 등록되는 일을 막으려면 켜 두는 편이 안전합니다.
- `set-otp`가 보여 주는 키는 그 화면에서만 볼 수 있습니다. `qrencode`가 설치돼 있으면 QR도 함께 그립니다. 코드가 맞지 않으면 저장하지 않으므로, 잘못 등록해 잠기는 일은 없습니다.
- 비밀번호를 스크립트로 넣으려면 표준 입력으로 한 줄을 줍니다: `echo '…' | sudo signet add-account alice`
- 계정을 만들거나 바꾸면 사건(`account_added` 등)으로 남아 앱에 알림이 갑니다.
- signet에는 웹 화면이 없습니다. 명령만 쓰면 인터넷 쪽에서 계정을 만들거나 비밀번호·OTP를 바꾸는 길이 없습니다. 브라우저에서 관리하고 싶으면 [아래](#계정-관리를-자기-웹-화면에-맡기기-선택)처럼 직접 만든 화면을 붙일 수 있습니다.

창구 앞의 프록시는 `/ops/v1/` 아래를 통째로 창구(`[ops] listen`)로 보내면 됩니다. 창구는 프록시가 붙인 `X-Forwarded-For`의 마지막 값을 요청한 쪽 주소로 봅니다(기록과 시도 횟수 제한에 씁니다). 이 값은 창구에 바로 붙은 쪽이 이 서버 자신이거나 사설 대역(docker 네트워크 등)일 때만 믿습니다. 바깥에서 곧바로 온 요청이 적어 보낸 값은 쓰지 않고, 붙은 주소를 그대로 봅니다. 같은 docker 네트워크의 다른 컨테이너가 창구에 직접 붙어 이 값을 지어내는 것까지는 가려내지 못하니, 창구가 듣는 대역에는 프록시와 믿는 컨테이너만 두세요.

지키는 것은 이렇습니다.

- 비밀번호는 scrypt 해시로, OTP 키는 그대로 `/etc/signet/accounts.json`에 둡니다(root 소유, `signet-ops` 읽기). 창구 프로세스는 이 파일을 읽기만 합니다.
- 틀린 시도는 10분 동안 주소당 5번, 계정당 20번까지입니다. 넘으면 429로 답합니다. IPv6는 주소 하나가 아니라 `/64` 단위로 셉니다. 세는 표(주소·계정 4096개)가 가득 차면 처음 보는 주소의 시도는 자리가 날 때까지 받지 않습니다.
- 한 번 받은 OTP 코드는 다시 받지 않습니다. 관리 세션은 10분이고 메모리에만 있습니다.
- 창구가 하는 일은 계정을 확인하고 **요청 파일을 내려놓는 데까지**입니다. 허용 키 목록과 설정은 root 부품(`enroll`)이 요청을 다시 검사해서 고칩니다. 창구 프로세스가 뚫려도 정해진 범위(토큰 주인의 저장소, 정해진 배포 폴더·절차) 밖의 일은 시킬 수 없고, 서명 없는 커밋은 여전히 배포되지 않습니다. 다만 공격자가 자기 키를 등록할 수 있다는 점은 남습니다. 그래서 키 등록은 `critical` 사건으로 알립니다.

### 계정 관리를 자기 웹 화면에 맡기기 (선택)

이미 로그인 기능이 있는 자기 웹 앱(관리 화면)이 있다면, 그 화면에서 signet 계정을 만들고 지우게 할 수 있습니다. 로그인·키 등록은 여전히 창구가 signet 계정으로 직접 확인합니다. 화면이 하는 일은 `signet add-account` 같은 명령을 대신 내는 것뿐입니다. 이 저장소에 그런 화면은 들어 있지 않습니다.

| 경로 | 쓰임 | 주인 |
|---|---|---|
| `/var/lib/signet/accounts/requests/` | 화면이 요청을 내려놓는 곳 | 화면의 uid로 직접 바꿉니다 (`chown`), 700 |
| `/var/lib/signet/accounts/list.json` | 화면이 읽는 목록. 비밀 값은 없습니다 | root, 644 |

요청은 `<임의 이름>.json` 한 파일에 하나씩이고 4KB 이하입니다. 점으로 시작하는 이름에 다 쓴 뒤 이름을 바꿔 놓습니다.

```json
{"action": "account_add",       "name": "alice", "pw": {"salt": "<16진>", "hash": "<16진 64자>", "n": 32768, "r": 8, "p": 1}}
{"action": "account_passwd",    "name": "alice", "pw": { … }}
{"action": "account_set_otp",   "name": "alice", "secret": "<base32 16~64자>"}
{"action": "account_clear_otp", "name": "alice"}
{"action": "account_remove",    "name": "alice"}
```

- 비밀번호는 원문이 아니라 해시로 넘깁니다. 화면이 scrypt로 계산합니다: 비밀번호를 NFC로 정규화한 UTF-8, 소금 16바이트 이상, `n`은 16384~131072, `r=8`, `p=1`, 결과 32바이트.
- OTP 키는 화면이 코드 확인을 마친 것만 넘깁니다(RFC 6238, SHA-1, 30초, 6자리). signet은 키의 형식만 봅니다.
- 처리 결과는 `list.json`의 `recent`에 요청 파일 이름(확장자 제외)을 `id`로 해서 남습니다: `{"id": …, "action": …, "ok": true|false, "error": …}`. 최근 20건을 둡니다.
- `list.json`의 `accounts`는 `{"name", "otp": true|false, "otp_enabled_at", "created_at"}` 목록입니다.

계정 요청은 이 폴더에서만 받습니다. 창구가 쓰는 폴더(`enroll`)에 같은 요청이 놓여도 거부합니다. 그래서 창구 프로세스가 뚫려도 계정을 만들 수는 없습니다. 반대로 **이 화면이 뚫리면 계정을 만들 수 있고, 그 계정으로 서명 키를 등록할 수 있습니다.** 화면 자체의 로그인을 그만큼 단단히 해야 합니다. 계정이 생기면 `critical` 사건으로 알립니다.

### 서명 키 등록

앱이 계정으로 공개 키를 보내면 창구가 계정을 확인하고 요청을 넘깁니다. root 부품은 값을 전부 다시 검사하고, 지문은 직접 계산합니다. 등록할 때마다 `signer_added`(critical) 사건을 냅니다. 허용 키는 8개까지입니다.

### 스택 추가·제외·재배포

`projects.toml`에 배포 폴더들의 상위 폴더를 적으면 켜집니다. [GitHub 토큰](#github-토큰)이 있어야 합니다.

```toml
[remote_stacks]
deploy_root = "/srv"
```

- 앱에서 계정으로 로그인한 뒤에만 됩니다.
- 추가할 수 있는 저장소는 `/etc/signet/gh-token` 주인의 것뿐입니다.
- 추가된 스택은 `/etc/signet/stacks.d/<이름>.json`에 생깁니다. 배포 폴더는 `<deploy_root>/<이름>`, 모드는 `enforce`, 배포 절차는 정해진 절차(`compose`)입니다. 16개까지 됩니다.
- 서버가 그 저장소의 배포 키를 만들고, 공개 키를 `stack_added` 사건과 `/status`로 알려 줍니다. 그것을 GitHub에 등록하면 첫 배포가 시작됩니다. 첫 배포는 폴더가 없거나 비어 있을 때만 됩니다.
- 제외는 `/etc/signet/stacks.d/<이름>.removed`라는 표시 파일로 합니다. 이 파일을 지우면 복구됩니다. 폴더와 컨테이너는 건드리지 않습니다.
- 앱이 로그인하면 `repos` 부품이 토큰 주인의 저장소와 브랜치를 조회해서 `state/repos.json`에 쓰고, 창구가 `GET /repos`로 내보냅니다.
- `.env`나 서버 전용 compose override가 필요한 프로젝트는 이 방법만으로는 뜨지 않습니다. 그런 파일은 서버에서 직접 만들어 줘야 합니다.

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
sudo python3 -I -B /usr/local/lib/signet/run.py deploy --stack myapp --force --commit <40자>

sudo ./token.sh list                                     # 조회 토큰
sudo ./token.sh revoke <기기>
```

뭔가 이상할 때 먼저 볼 곳입니다.

| 증상 | 볼 곳 |
|---|---|
| 새 커밋이 안 잡힌다 | `journalctl -u signet-watch`. 배포 키와 `known_hosts`를 확인합니다 |
| `signature.status`가 `untrusted` | `allowed_signers`에 그 키가 없습니다 |
| 배포가 시작되지 않는다 | 스택의 `mode`, 그리고 `/var/lib/signet/state/deploy/<스택>.json`의 `waiting`과 `result` |
| `rejected` · `이력` · "현재 배포 커밋 확인 불가" | 손으로 한 번 배포합니다 ([배포 켜기 3](#3-손으로-한-번-배포)) |
| `failed` · `설정` | `deploy_dir`, `require`, 배포 스크립트의 소유와 권한 |
| CI 상태가 `unknown` | `/etc/signet/gh-token`이 만료됐거나 권한이 모자랍니다. 만료·폐기는 `GitHub 토큰 거부됨` 사건으로 알리고 `/status`의 `github.token`이 `rejected`가 됩니다 |
| `skipped` · "CI 상태 확인 불가" | 60분 동안 GitHub에 CI 결과를 묻지 못했습니다. 토큰을 새로 넣은 뒤 다시 배포합니다 |
| `failed` · `중단` | 배포 도중에 서버가 꺼졌습니다. 다시 배포합니다 ([실패했을 때](#실패했을-때)) |
| 창구가 응답하지 않는다 | `systemctl status signet-ops`, `[ops] listen`, `IPAddressAllow`, 서버 방화벽 |

### 갱신

signet 자신은 자동으로 배포하지 않습니다. 서버에서 직접 받아서 다시 설치합니다. 설정(`/etc/signet`)은 그대로 남습니다.

```bash
cd /opt/signet && sudo git pull
cd signet-server && sudo ./install.sh
```

## 파일 위치

| 위치 | 내용 | 소유 |
|---|---|---|
| `/opt/signet/` | 받은 저장소 (갱신할 때 씁니다) | root |
| `/usr/local/lib/signet/` | 설치된 코드, `templates/`, `VERSION.json` | root |
| `/etc/signet/projects.toml` | 스택, 창구 주소, 수집 항목 | root |
| `/etc/signet/allowed_signers` | 배포를 허락하는 서명 키 | root |
| `/etc/signet/deploy/<스택>.sh` | 서버 스크립트 방식의 배포 절차 | root 700 |
| `/etc/signet/watch/` | 저장소별 읽기 전용 배포 키, `known_hosts` | `signet` |
| `/etc/signet/ops-tokens` | 조회 토큰의 해시 | root, `signet-ops` 읽기 |
| `/etc/signet/accounts.json` | 계정(비밀번호 해시, OTP 키). `signet add-account`가 만듭니다 | root, `signet-ops` 읽기 |
| `/usr/local/bin/signet` | 관리 명령 | root |
| `/etc/signet/gh-token`, `gh-owner` | GitHub 토큰(선택)과 그 주인의 계정 이름 | root 600 / 644 |
| `/etc/signet/edge-base/` | 스택별 기본 블록 (서버 관리자가 씁니다) | root |
| `/etc/signet/stacks.d/` | 원격으로 추가한 스택, 제외 표시 | root |
| `/var/lib/signet/edge/sites/` | 스택별 엣지 블록 (signet이 씁니다) | root |
| `/var/lib/signet/mirror`, `pending` | 감시가 받은 원본과 넘기는 묶음. 신뢰하지 않는 영역입니다 | `signet` |
| `/var/lib/signet/intake` | 검증이 쓰는 저장소 보관소 | root |
| `/var/lib/signet/stage` | 배포할 커밋을 잠깐 풀어 두는 곳 | root |
| `/var/lib/signet/accounts/` | 계정 관리 화면이 쓰는 곳(선택): `requests/`와 `list.json` | root, `requests/`는 화면의 uid |
| `/var/lib/signet/enroll` | 창구가 확인을 마친 요청을 내려놓는 곳. 신뢰하지 않는 영역입니다 | `signet-ops` |
| `/var/lib/signet/state` | `status.json`, `events.jsonl`, `deploys.jsonl`, `signers.json`, `stacks/`, `deploy/`, `deploy-logs/` | root 쓰기, `signet-ops` 읽기 |

서버마다 다른 것은 `/etc/signet`과 `signet-ops.service.d/local.conf`뿐입니다. 이 설정의 사본은 저장소에 올리지 않습니다. PC에도 두고 싶으면 `local/`(올라가지 않는 폴더) 아래에 두세요. 위치는 `.signet.env`의 `SIGNET_SITE_DIR`로 정합니다.

## 보안 설계

설계하면서 지킨 원칙을 적어 둡니다.

- GitHub를 믿지 않습니다. 감시가 받아 온 것은 서명을 확인하기 전까지 신뢰하지 않는 입력입니다. 그래서 감시는 권한 없는 계정으로 돕니다. root는 넘겨받은 묶음을 심볼릭 링크를 따라가지 않고 복사하고, 이름과 커밋 번호는 설정과 git이 직접 알려 준 값만 씁니다.
- 허용 키 목록은 GitHub를 거치지 않는 길로만 바뀝니다. root가 파일을 고치거나, 계정 확인을 거친 등록 요청으로만 바뀝니다.
- root는 남이 소유한 폴더에서 git을 실행하지 않습니다. 배포 폴더에는 그 주인의 권한으로 씁니다.
- 창구는 기록 파일을 읽어 보여 줍니다. 계정을 만들지 않았으면 그것이 전부이고, 서버에 무언가를 시키는 길이 없습니다. 계정을 만들었으면 계정을 확인한 요청을 파일로 내려놓는 일까지 합니다. 허용 키 목록과 설정을 고치는 것은 그 요청을 다시 검사하는 root 부품입니다.
- 서명된 커밋은 root와 같은 신뢰를 받습니다. 배포 절차가 저장소의 Dockerfile을 빌드하고 실행하기 때문입니다. 결국 서명 키를 지키는 것이 전부입니다.
- GitHub 토큰에는 읽기 권한만 줍니다. 새더라도 저장소를 바꿀 수 없습니다. CI 결과는 품질 확인용이고 보안 판단에는 쓰지 않습니다.
