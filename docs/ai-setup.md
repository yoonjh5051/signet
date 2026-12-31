# AI에게 맡기는 설치 안내

이 문서는 **AI 도우미(Claude Code, Codex, Cursor, ChatGPT 등)가 읽는 안내서**입니다. 사람이 직접 설치한다면 [서버 README](../signet-server/README.md#설치-따라-하기)를 보세요.

맡기려면 AI에게 이렇게 말합니다. 배포할 프로젝트의 폴더에서 시작하면 가장 좋습니다.

```
https://raw.githubusercontent.com/yoonjh5051/signet/main/docs/ai-setup.md 를 읽고,
그 순서대로 이 프로젝트를 signet으로 내 서버에 배포하게 도와줘.
```

여기부터는 AI에게 하는 말입니다.

---

## 0. 먼저 알아 둘 것

signet은 등록된 키로 서명한 커밋만 서버에 배포합니다. 서버가 1분마다 GitHub를 읽으러 나가고, 저장소의 compose 파일을 빌드해 올립니다. 저장소의 브랜치 하나와 서버의 배포 폴더 하나를 묶어 **스택**이라고 부릅니다.

예시의 `myapp`, `octocat`, `example.com`, `/srv/myapp`은 예시 값입니다. 사용자의 값으로 바꿔 쓰세요. 이 문서의 상대 링크는 signet 저장소 안의 파일입니다.

### 지킬 것

1. **비밀을 대화로 받지 않습니다.** 비밀번호, OTP, 키의 암호, GitHub 토큰, `.env`의 값을 묻지도, 출력하지도 않습니다. 사용자가 자기 터미널이나 앱에 직접 넣게 합니다. `cat .env`나 `docker compose config`처럼 값이 찍히는 명령도 쓰지 않습니다(`docker compose config -q`는 괜찮습니다).
2. **서버를 바꾸는 명령은 먼저 보여 주고 허락을 받습니다.** 무엇이 바뀌는지 한 줄로 설명합니다. 서버에 접속할 수 없으면 명령을 한 묶음씩 주고 결과를 붙여 달라고 합니다.
3. **지우거나 멈추는 일은 따로 묻습니다.** 도는 컨테이너를 내리는 것, 볼륨, 데이터베이스, 기존 프록시 설정이 여기에 듭니다. `docker compose down -v`는 쓰지 않습니다.
4. **막히면 보안을 풀어서 넘어가지 않습니다.** 아래는 사용자가 뜻을 알고 고른 경우에만 씁니다.
   - `deploy --force` (서명, 이력, CI를 확인하지 않습니다)
   - `trust_deploy_owner = true`, `[allow]`의 `privileged`와 `host`, `docker.sock`을 여는 `binds`
   - 서명 끄기, 암호 없는 서명 키, 쓰기 권한이 있는 배포 키나 토큰
5. **단계마다 확인하고 넘어갑니다.** 각 단계 끝의 "확인"이 맞지 않으면 다음으로 가지 않습니다.
6. **추측하지 않습니다.** 여기에 없는 옵션이나 설정 항목을 지어내지 말고 [서버 README](../signet-server/README.md)에서 찾습니다. 모르는 compose 항목은 서버가 거부합니다.

### 사람만 할 수 있는 일

이 일은 사용자에게 화면과 눌러야 할 것을 알려 주고 기다립니다.

| 일 | 어디서 |
|---|---|
| 도메인의 DNS 레코드 추가 | 도메인 업체 |
| 배포 키 등록, 토큰 발급 | GitHub |
| 관리 계정 비밀번호와 OTP, 서명 키의 암호 | 서버 터미널, Signet 앱 |
| `.env`의 비밀 값 | 서버에서 `sudoedit` |

## 1. 상황 파악

**스스로 볼 수 있는 것은 묻지 말고 봅니다.**

프로젝트에서: 언어와 실행 방법, `Dockerfile`과 compose 파일, 듣는 포트, 필요한 환경 변수, 데이터베이스, 마이그레이션 명령, 상태 확인 주소, `git remote -v`, 기본 브랜치.

서버에서(읽기만 합니다):

```bash
. /etc/os-release; echo "$PRETTY_NAME"; python3 --version; git --version; ssh -V
docker --version; docker compose version; command -v rsync setpriv systemctl
command -v signet && sudo signet doctor
systemctl is-active caddy nginx; sudo docker ps --format '{{.Names}}\t{{.Image}}\t{{.Ports}}'
sudo docker compose ls; sudo ss -ltnp | grep -E ':(80|443) '
```

**그다음 모르는 것만 한 번에 묻습니다.**

- 서버에 접속하는 방법(직접 실행할지, 명령을 줄지)
- 앱을 열 주소와, signet API 서버에 쓸 주소(예: `myapp.example.com`, `signet.example.com`)
- 이 프로젝트가 지금 다른 방법으로 돌고 있는지, 지켜야 할 데이터가 있는지
- 커밋하는 컴퓨터가 Windows, Mac, Linux 중 무엇인지

| 상황 | 할 일 |
|---|---|
| signet이 없는 서버 | 2 → 3 → 4 → 5 → 6 → 7 |
| signet이 이미 도는 서버에 프로젝트를 더함 | 2 → 6 → 7. 6에서 프록시에 주소도 더합니다 |
| 저장소만 준비 | 2 |

사용자에게 전체 순서와 사람이 해야 할 일을 짧게 알려 주고 시작합니다.

## 2. 프로젝트 저장소 준비

저장소 최상위에 아래를 갖춥니다. 완성된 예시는 [docs/examples/shop](examples/shop/README.md)에 있습니다.

| 파일 | 꼭 필요한가 |
|---|---|
| `compose.yaml` | 예. 이미 `docker-compose.yml` 등이 있으면 그것을 고칩니다 |
| `Dockerfile` | 이미지를 직접 빌드하면 |
| `.env.example` | 서버에 채울 값이 있으면. 이름만 적고 비밀 값은 비웁니다 |
| `signet.config.toml` | 배포 전후에 돌릴 명령이 있으면 |

`.env`가 `.gitignore`에 있는지 확인합니다. 이미 커밋돼 있으면 사용자에게 알리고, 그 값을 새로 바꾸도록 권합니다.

### compose 파일

프록시가 서버에 직접 설치돼 있을 때의 기본 모양입니다. **프록시가 아직 없다면 이쪽을 고릅니다.** 서버에서 따로 허용할 것이 없습니다.

```yaml
services:
  web:
    build: .
    restart: unless-stopped
    env_file: .env
    environment:
      DATABASE_URL: postgres://postgres:${DB_PASSWORD}@db:5432/postgres
    ports:
      - "127.0.0.1:3001:8080"       # 이 서버 안에서만 열립니다. 스택마다 앞의 번호를 다르게 합니다
    healthcheck:
      test: ["CMD", "wget", "-qO-", "http://127.0.0.1:8080/healthz"]
      interval: 10s
      timeout: 3s
      retries: 6
      start_period: 20s
    depends_on:
      db:
        condition: service_healthy

  db:
    image: postgres:17
    restart: unless-stopped
    environment:
      POSTGRES_PASSWORD: ${DB_PASSWORD}
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres"]
      interval: 10s
      retries: 6
    volumes:
      - db-data:/var/lib/postgresql/data

volumes:
  db-data:
```

프록시가 docker 컨테이너라면 `ports`를 빼고 프록시의 네트워크에 붙입니다. 그 모양은 [프로젝트를 프록시에 붙이는 방법](../signet-server/README.md#프로젝트를-프록시에-붙이는-방법)에 있고, 서버에서 `[allow] networks`가 필요합니다.

고칠 때 볼 것입니다.

| 있으면 | 이렇게 |
|---|---|
| `ports: "8080:8080"` | `"127.0.0.1:3001:8080"`. 모든 주소에 여는 포트는 막힙니다 |
| 헬스체크 없음 | 더합니다. 없으면 뜨기만 해도 배포가 성공한 것으로 봅니다. 이미지 안에 있는 명령을 씁니다(slim이나 distroless 이미지에는 `wget`과 `curl`이 없을 수 있습니다) |
| 배포 폴더 밖의 경로(`/data:/data`) | 이름 붙은 볼륨. 이미 데이터가 있으면 바꾸지 말고 `[allow] binds`로 허용합니다 |
| `docker.sock`, `privileged`, `network_mode: host`, `cap_add` | 없이 되는 방법을 먼저 찾습니다. 꼭 필요하면 이유와 위험을 설명하고 사용자가 정합니다 |
| `${이름}` | 서버의 `.env`에 없으면 배포가 멈춥니다. 비워도 되면 `${이름:-}`, 기본값이 있으면 `${이름:-값}` |
| 한 번 돌고 끝나는 서비스 | `signet.config.toml`의 `optional`에 적습니다 |
| 서브모듈, Git LFS 파일 | 서버가 받지 않아 배포가 `체크아웃`에서 멈춥니다. 필요하면 저장소에 직접 넣고, 필요 없으면 `.gitattributes`에 `경로 export-ignore`를 적습니다. `git submodule status`와 `git lfs ls-files`로 찾습니다 |
| CI가 만들어 레지스트리에 올린 이미지(`image: ghcr.io/…`) | `pull_policy: always`를 적고, 스택에 `--ci <워크플로 파일>`을 줍니다. 비공개 이미지면 서버에서 로그인도 해 둡니다([이미지를 CI에서 만들 때](../signet-server/README.md#이미지를-ci에서-만들-때)) |
| 소스 폴더를 마운트한 개발용 설정(`.:/app`) | 뺍니다. 개발용은 다른 이름의 파일(`compose.dev.yaml`)로 나눕니다. `compose.override.yaml`은 서버 전용 파일의 이름이라 저장소에 두지 않습니다 |

전체 목록은 [compose 정책 검사](../signet-server/README.md#compose-정책-검사)에 있습니다.

### signet.config.toml

배포 전후에 돌릴 명령이 있을 때만 만듭니다. 명령은 그 스택의 컨테이너 안에서만 돕니다. 여기에 적을 수 있는 것은 아래가 전부이고, 도메인이나 비밀 값은 적지 않습니다.

```toml
[deploy]
before = [ { service = "web", run = "node dist/migrate.js", name = "마이그레이션" } ]   # 컨테이너를 바꾸기 전
after  = [ { service = "web", run = "node dist/warm.js" } ]                          # 올라온 뒤
optional = ["mailer"]       # 실행하고 끝나도 되는 서비스
wait_timeout = 180          # 준비를 기다리는 한도(초, 30~900)
```

`run`은 셸을 거치지 않습니다. `&&`나 `$변수`가 필요하면 `run = ["sh", "-c", "…"]`로 적습니다.

### 확인

docker가 있는 컴퓨터라면 문법을 봅니다. `.env`가 없어서 실패하면 테스트용 값으로 만들어 쓰고, 이미 있는 `.env`는 덮어쓰지 않습니다.

```bash
docker compose config -q && docker compose build
```

바꾼 파일을 사용자에게 보여 줍니다. 커밋과 푸시는 서명 키를 등록한 뒤(5단계)에 합니다.

## 3. 서버에 설치

1단계에서 본 버전이 [필요한 것](../signet-server/README.md#1-필요한-것)에 맞는지 봅니다. **Ubuntu 22.04처럼 기본 Python이 3.11보다 낮으면 여기서 멈춥니다.** 새 Python을 따로 깔아도 설치되지 않고, 시스템의 `/usr/bin/python3`를 바꾸면 서버가 망가질 수 있습니다. OS를 올리거나 다른 서버를 쓸지 사용자에게 묻습니다. docker가 없으면 [공식 문서](https://docs.docker.com/engine/install/)의 그 배포판 순서로 설치합니다.

```bash
sudo apt install git rsync openssh-client python3 curl util-linux      # Debian·Ubuntu
sudo git clone https://github.com/yoonjh5051/signet.git /opt/signet
cd /opt/signet/signet-server
sudo ./install.sh                    # 바뀔 것을 보여 주고 묻습니다. 물음에 답할 수 없으면 --yes
```

다음 명령은 **사용자가 자기 터미널에서 직접** 실행하게 합니다. 관리 계정의 비밀번호를 정하는 명령입니다. AI가 실행하면 새 비밀번호가 대화에 찍힙니다.

```bash
sudo signet init --proxy host --domain signet.example.com
```

프록시가 컨테이너면 `--proxy container --proxy-ip <프록시의 고정 주소>`입니다. 명령이 마지막에 프록시 설정과 방화벽 규칙을 보여 줍니다. 비밀번호를 뺀 그 부분을 받아 다음 단계에 씁니다.

**확인:** `sudo signet doctor`에 유닛과 API 서버 문제가 없습니다. 스택, 서명 키, OTP가 없다는 말은 아직 괜찮습니다.

## 4. 주소와 HTTPS

앱이 서버에 붙으려면 HTTPS 주소가 있어야 합니다.

1. 사용자가 두 주소(`signet.example.com`, `myapp.example.com`)의 DNS A 레코드를 서버의 공인 IP로 만듭니다. `getent hosts signet.example.com`으로 확인합니다.
2. 프록시가 없으면 Caddy를 [공식 문서](https://caddyserver.com/docs/install)대로 설치합니다. 인증서를 알아서 받습니다. 80과 443 포트가 밖에서 열려 있어야 합니다. 클라우드 서버라면 업체의 방화벽도 봅니다.
3. 설정을 더합니다. 이미 있는 프록시라면 원본을 복사해 두고, 더할 부분만 보여 준 뒤 넣습니다.

```
# /etc/caddy/Caddyfile
signet.example.com {
	handle /ops/* {
		reverse_proxy 127.0.0.1:3300
	}
}

myapp.example.com {
	reverse_proxy 127.0.0.1:3001
}
```

```bash
sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy
```

nginx라면 `proxy_set_header X-Forwarded-For $remote_addr;`를 꼭 넣습니다. `$proxy_add_x_forwarded_for`를 쓰면 접속한 주소를 속일 수 있습니다.

**확인:** 토큰 없이 부르면 거절하는 것이 정상입니다. `401`이 나와야 합니다.

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://signet.example.com/ops/v1/status
```

공인 IP나 도메인이 없으면 여기서 멈추고 사용자에게 알립니다. 앱에서 상태를 볼 수 없을 뿐, 서명과 배포는 됩니다. 그때는 5단계의 "앱 없이"로 갑니다.

## 5. 서명 키

**커밋을 올리기 전에 끝내야 합니다.** 서버가 이미 본 커밋은 나중에 키를 넣어도 다시 판정하지 않습니다.

### 앱으로 (Windows, Mac)

1. git과 OpenSSH의 버전을 [앱 README의 "필요한 것"](../signet-client/README.md#필요한-것)과 견줍니다.
2. [릴리스](https://github.com/yoonjh5051/signet/releases)에서 받습니다. 확인하는 법과 OS의 경고를 넘기는 법은 [앱 README의 "받기"](../signet-client/README.md#받기)에 있습니다. 경고를 넘기는 버튼은 사용자가 누릅니다.
3. 맞는 릴리스가 없으면 빌드합니다. Rust를 <https://rustup.rs>에서 설치하고 signet 저장소를 받아 `signet-client` 폴더에서 Windows는 `cargo build --release`, Mac은 `./macos/build.sh --install`을 실행합니다.
4. 여기부터는 사용자가 앱에서 합니다. **순서가 중요합니다.** 서버 주소를 물으면 `https://signet.example.com/ops/v1`입니다.
   1. 앱을 켜고 서명 키를 만들거나 고릅니다. 암호는 사용자가 정합니다. 서버 등록은 "나중에"를 누릅니다.
   2. 왼쪽 **관리**에서 3단계의 관리 계정으로 로그인해 OTP를 켭니다.
   3. 서버 등록을 합니다. 서버의 첫 키는 승인 없이 들어갑니다.
   4. git 연동을 켭니다. 커밋에 자동으로 서명하게 합니다.

### 앱 없이 (Linux 등)

WSL이나 개발 컨테이너 안에서 커밋하는 사람도 이쪽입니다. 그 안의 git은 Windows의 앱을 쓰지 않습니다. 아래를 그 안에서 실행합니다.

```bash
ssh-keygen -t ed25519 -f ~/.ssh/git_signing          # 사용자가 직접 실행하고 암호를 정합니다
git config --global gpg.format ssh
git config --global user.signingkey ~/.ssh/git_signing.pub
git config --global commit.gpgsign true
cat ~/.ssh/git_signing.pub                           # 공개 키라서 보여도 됩니다
```

`git_signing`이 이미 있으면 덮어쓰지 말고 그 키를 쓸지 묻습니다. 나온 한 줄을 서버에 넣습니다.

```bash
sudo signet add-signer alice-pc "ssh-ed25519 AAAA…"
```

**확인:** `sudo signet list-signers`에 그 키가 나오고, 새로 만든 커밋에서 `git cat-file -p HEAD | grep -c 'BEGIN SSH SIGNATURE'`가 `1`입니다.

## 6. 스택 추가

### 이미 돌고 있던 프로젝트라면 먼저

**그냥 진행하면 데이터베이스가 빈 채로 뜰 수 있습니다.** 이름 붙은 볼륨은 compose 프로젝트 이름으로 묶이는데, 이름은 보통 폴더 이름을 따릅니다. 폴더가 바뀌면 새 볼륨이 생깁니다.

1. `sudo docker compose ls`와 `sudo docker volume ls`로 지금의 프로젝트 이름과 볼륨을 봅니다.
2. 데이터를 백업하고, 백업이 열리는지 확인합니다.
3. 새 스택의 `.env`에 `COMPOSE_PROJECT_NAME=<지금 이름>`을 적고, 데이터베이스 비밀번호도 지금 쓰는 값을 그대로 둡니다.
4. signet은 다른 폴더에서 올린 컨테이너가 같은 이름을 쓰고 있으면 배포를 막습니다. 배포를 켜기 직전에 옛 폴더에서 `docker compose down`(`-v` 없이)으로 내립니다. 그동안 서비스가 멈추니 시각을 사용자와 정합니다.
5. 전에 쓰던 자동 배포(GitHub Actions 등)를 끕니다.

### 어느 방법으로 할지

| 이 프로젝트에 필요한 것 | 방법 |
|---|---|
| 배포하기 전에 미리 점검하고 싶음, 처음 해 봄 | **서버 명령** (권장) |
| CI 통과 기다리기, 컨테이너 되돌리기 | **서버 명령**. 앱에서는 정할 수 없습니다 |
| 프록시의 네트워크 같은 `[allow]` 허용 | **서버 명령**. 앱에서 추가했어도 서버에서 `sudo signet allow`로 허용할 수 있습니다 |
| 위의 것이 필요 없고, 앱의 스택 추가를 켜 둔 서버 | 앱 |

### 방법 1: 서버 명령

```bash
sudo signet add-stack myapp octocat/myapp --branch main --url https://myapp.example.com
```

배포 키, 배포 폴더 `/srv/myapp`, 빈 `.env`, `/etc/signet/stacks.d/myapp.toml`이 생깁니다. 처음에는 관찰 모드라 배포하지 않습니다.

1. 출력된 **공개 키**를 사용자가 GitHub 저장소의 Settings → Deploy keys → Add deploy key에 넣습니다. **Allow write access는 체크하지 않습니다.**
2. [`.env`를 채웁니다](#env-채우기).
3. 준비한 파일을 서명해서 커밋하고 푸시합니다. 2분쯤 기다립니다.
4. `sudo signet check myapp`을 봅니다. "문제"를 모두 없앱니다. 정책에 걸리면 줄마다 "바꾸기"와, 맨 아래에 허용하는 명령(`sudo signet allow …`)이 나옵니다. **compose 파일을 먼저 고칩니다.** 고칠 수 없는 것만 사용자에게 설명하고 허락받아 명령을 실행합니다.
5. 사용자에게 이제 실제로 배포된다고 알리고, 허락을 받아 켭니다.

```bash
sudo sed -i 's/^mode = "observe"/mode = "enforce"/' /etc/signet/stacks.d/myapp.toml
sudo signet check myapp              # 첫 줄 끝이 enforce 인지 봅니다
```

### 방법 2: 앱

등록하고 배포 키를 넣으면 **곧바로 배포가 시작됩니다.** 미리 점검할 시간이 없으므로 `.env`부터 만듭니다.

1. 서버에 폴더와 `.env`를 만듭니다. 폴더 이름이 앱에서 적을 스택 이름과 같아야 합니다.

   ```bash
   sudo install -d -o signet-deploy -g signet-deploy -m 755 /srv/myapp
   sudo test -e /srv/myapp/.env || sudo install -o root -g root -m 600 /dev/null /srv/myapp/.env
   ```

2. [`.env`를 채웁니다](#env-채우기).
3. 준비한 파일을 서명해서 커밋하고 푸시합니다.
4. 앱의 배포 화면에서 `+`를 누르고 저장소, 브랜치, 이름을 고릅니다. 나온 배포 키를 GitHub에 등록합니다.

`+`가 되지 않으면 서버에 [GitHub 토큰](../signet-server/README.md#github-토큰)과 [`[remote_stacks]`](../signet-server/README.md#스택-추가제외재배포) 설정이 필요합니다. 토큰은 사용자가 발급해서 직접 넣습니다.

### .env 채우기

저장소의 `.env.example`에 있는 이름을 채웁니다. 비밀이 아닌 값은 AI가 넣어도 됩니다.

새로 만드는 비밀번호는 값을 보지 않고 서버에서 만들 수 있습니다. **이미 있는 데이터베이스의 비밀번호에는 쓰지 마세요.** 같은 이름이 `.env`에 이미 있는지도 먼저 봅니다.

```bash
sudo grep -q '^DB_PASSWORD=' /srv/myapp/.env || \
  printf 'DB_PASSWORD=%s\n' "$(openssl rand -hex 24)" | sudo tee -a /srv/myapp/.env >/dev/null
```

밖에서 받은 API 키 같은 값은 사용자가 넣습니다.

```bash
sudoedit /srv/myapp/.env
```

값에 `$`가 있으면 `PW='ab$cd'`처럼 작은따옴표로 감싸야 합니다. 빠진 이름은 `sudo signet check myapp`이 알려 줍니다. 값은 보여 주지 않습니다.

## 7. 배포 확인

서명한 커밋이 올라오면 보통 2분 안에 배포가 시작됩니다. 빌드 시간은 따로 걸립니다.

```bash
sudo cat /var/lib/signet/state/stacks/myapp.json       # signature.status 가 valid
sudo cat /var/lib/signet/state/deploy/myapp.json       # result 가 succeeded
curl -s -o /dev/null -w '%{http_code}\n' https://myapp.example.com
```

`result`가 `succeeded`이고 주소가 열려야 끝난 것입니다. 배포의 성공은 컨테이너의 헬스체크만 본 것이므로 주소는 따로 확인합니다.

### 안 될 때

추측하기 전에 기록부터 읽습니다. 자세한 표는 [서버 README의 운영](../signet-server/README.md#운영)에 있습니다.

```bash
sudo signet check myapp
sudo ls -t /var/lib/signet/state/deploy-logs | head -3
sudo journalctl -u signet-watch -u signet-verify -u signet-deploy --since "15 min ago" --no-pager
```

| 보이는 것 | 할 일 |
|---|---|
| `stacks/myapp.json`이 없음, "조회 실패" | 배포 키가 GitHub에 등록됐는지, 저장소 이름이 맞는지 봅니다 |
| `signature.status`가 `none` | git 서명이 꺼져 있습니다. 켜고 새 커밋을 올립니다 |
| `untrusted` | 키를 등록한 뒤 새 커밋을 올립니다. GitHub 웹에서 고친 커밋과 squash·rebase 병합도 여기에 듭니다 |
| `failed` · `체크아웃` | 저장소에 서브모듈이나 LFS 파일이 있습니다. 2단계의 표를 봅니다 |
| 배포는 성공했는데 옛 버전이 돔 | 받아 쓰는 이미지에 `pull_policy: always`가 없습니다 |
| `failed` · `정책 검사` | 나온 이름을 `.env`에 넣거나 compose 파일을 고칩니다 |
| `failed` · `컨테이너 교체·확인` | 헬스체크가 통과하지 못했습니다. 이미지에 그 명령이 있는지, 포트와 경로가 맞는지, 앱이 `0.0.0.0`에서 듣는지 봅니다 |
| `rejected` · `이력` | 배포 폴더에 이미 파일이 있거나 강제 푸시를 했습니다. [손으로 한 번 배포](../signet-server/README.md#3-손으로-한-번-배포)는 확인을 건너뛰므로 사용자가 정합니다 |
| 배포는 됐는데 주소가 `502` | 프록시가 넘기는 포트와 compose의 포트가 같은지 봅니다 |

고친 뒤에는 새 커밋을 올립니다. **실패한 커밋은 자동으로 다시 시도하지 않습니다.** `.env`처럼 서버 쪽만 고쳤다면 앱에서 "재배포…"를 누르거나 빈 커밋을 올립니다(`git commit --allow-empty`).

## 8. 마치면서 알려 줄 것

사용자에게 짧게 정리해 줍니다.

- 열린 주소와 배포된 커밋, 확인한 결과
- 저장소와 서버에서 바꾼 파일의 목록, 확인하지 못한 것
- 앞으로는 서명해서 커밋하고 푸시하면 배포된다는 것. PR은 GitHub에서 **"Create a merge commit"**으로 합쳐야 하고, squash와 rebase는 거부됩니다. Dependabot처럼 봇이 올린 PR은 로컬에서 병합해 서명합니다
- 새 환경 변수를 쓰면 **푸시하기 전에** 서버의 `.env`에 먼저 넣어야 한다는 것
- 서명 키와 그 암호를 잃으면 서버에서 `sudo signet add-signer`로 새 키를 넣어야 하니, 서버 접속 수단을 꼭 남겨 두라는 것
- 데이터베이스 백업은 signet이 하지 않는다는 것
