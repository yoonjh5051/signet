# signetctl

signet 서버를 명령줄에서 보고 다루는 도구입니다. [앱](../signet-client/README.md)이 없는 Linux나, 창을 띄울 수 없는 환경에서 씁니다. 파일 하나(`signetctl.py`)이고 Python 3.9 이상이면 설치할 것이 없습니다.

| 하는 일 | 명령 |
|---|---|
| 이 PC의 서명 키 등록 | `enroll` |
| 상태, 배포 기록과 로그, 알림, 허용된 키 보기 | `status`, `deploys`, `deploy <id>`, `events`, `signers` |
| 배포 멈추기, 다시 시작, 재배포, 승인, 거부 | `pause`, `resume`, `redeploy`, `approve`, `reject` |
| git 서명 설정 안내 | `git-config` |

계정이나 서명 키 관리, 스택 추가와 제외, 되돌리기, 이력 이어 받기는 앱이나 서버의 `signet` 명령으로 합니다.

## 쓰기

받아 둔 저장소에서 바로 실행합니다.

```bash
python3 signet-cli/signetctl.py --help
```

### 1. 서명 키 등록

키가 없으면 먼저 만듭니다. 암호를 꼭 거세요.

```bash
ssh-keygen -t ed25519
```

공개 키를 서버에 등록합니다. 계정의 비밀번호를 묻고, OTP를 켠 계정이면 코드도 묻습니다. 관리 계정은 앱이나 서버의 `signet set-otp`로 OTP를 켠 뒤에 등록할 수 있습니다.

```bash
python3 signet-cli/signetctl.py enroll https://example.com/ops/v1 --name my-laptop
```

| 옵션 | 뜻 |
|---|---|
| `--name` | 기기 이름. 서명자 이름이 됩니다 |
| `--key` | 공개 키 파일. 기본은 `~/.ssh/id_ed25519.pub`입니다. `ssh-ed25519`와 보안 키(`sk-ssh-ed25519`)를 받습니다 |
| `--user` | 계정 아이디. 적지 않으면 묻습니다 |
| `--replace` | 같은 이름의 기기가 있어도 묻지 않고 등록합니다. 그 기기는 다시 등록해야 합니다 |

- 읽는 것은 공개 키뿐입니다. 비밀 키 파일은 열지 않습니다.
- 서버의 첫 키가 아니면 관리자의 승인을 기다립니다. 승인되기 전에는 조회가 되지 않습니다.
- 조회 토큰을 잃었으면 같은 이름과 키로 다시 등록합니다. 그 키로 서명해서 토큰만 새로 받습니다. 이때는 `ssh-agent`에 키가 올라가 있거나 비밀 키가 공개 키 옆에 있어야 합니다.

### 2. 커밋에 서명하기

여기서는 git과 OpenSSH가 직접 서명하고, 키의 암호는 `ssh-agent`가 맡습니다. 아래 명령이 필요한 git 설정을 보여 주니 보고 직접 실행하세요. 커밋 서명까지만 켜고, 태그는 `git tag -s`로 서명합니다.

```bash
python3 signet-cli/signetctl.py git-config
```

### 3. 보기와 다루기

```bash
python3 signet-cli/signetctl.py status
python3 signet-cli/signetctl.py deploys --limit 10          # 1~200건, 기본 20
python3 signet-cli/signetctl.py deploy 1797682463-shop      # 기록 하나와 로그
python3 signet-cli/signetctl.py events --follow             # 알림을 계속 받기 (Ctrl+C로 끝냅니다)
python3 signet-cli/signetctl.py pause shop --reason "DB 점검"
python3 signet-cli/signetctl.py approve shop                # 기다리는 커밋을 보여 주고 한 번 더 묻습니다
```

- 조회 명령에 `--json`을 붙이면 서버의 응답을 그대로 냅니다. `events --follow`는 항상 텍스트로 냅니다.
- `events`는 최근 알림을 30건 보여 줍니다(`--limit`으로 1~500건). `--follow` 중에 연결이 끊기면 간격을 늘려 가며 다시 받습니다.
- 배포를 다루는 명령은 할 때마다 로그인합니다. 다른 계정으로 하려면 `--user`를, 확인을 묻지 않게 하려면 `approve`나 `reject`에 `--yes`를 붙입니다. 결과는 `events`로 옵니다.

## 어디에 무엇을 두나

| 무엇 | 어디 |
|---|---|
| 서버 주소, 조회 토큰, 기기 이름, 계정 아이디, 공개 키의 경로 | `~/.config/signetctl/config.json` (나만 읽을 수 있게 만듭니다). Windows는 `%LOCALAPPDATA%\signetctl` |
| 비밀번호, OTP 코드 | 저장하지 않습니다. 명령줄 인자로도 받지 않습니다 |
| 로그인 세션 | 저장하지 않습니다. 명령이 끝나면 닫습니다 |

| 환경 변수 | 용도 |
|---|---|
| `SIGNETCTL_CONFIG` | 설정 파일의 자리를 바꿉니다 |
| `SIGNET_SERVER`, `SIGNET_TOKEN` | 설정 파일보다 먼저 쓰는 서버와 토큰. 다른 서버를 가리킬 때는 둘 다 적습니다 |

서버 주소는 `https`만 받고, 다른 주소로 넘기는 응답은 따라가지 않습니다. 서버에서 온 텍스트에 든 제어 문자는 `?`로 바꿔 보여 줍니다.

## 테스트

```bash
cd signet-cli && python3 -m unittest discover -s tests
```

[명세](../docs/ops-api-spec.md)대로 답하는 가짜 API 서버를 띄워 명령을 돌려 봅니다. 서버 없이 화면만 보고 싶으면 [예시 API 서버](../docs/examples/mock-ops.py)를 띄우고 붙이세요. 이 PC 자신의 주소만 `http`를 받습니다.

```bash
SIGNET_SERVER=http://127.0.0.1:8787/ops/v1 SIGNET_TOKEN=sgt_xxxxxxxxxxxxxxxxxxxxxxxx python3 signet-cli/signetctl.py status
```
