# signetctl

signet 서버를 명령줄에서 보고 다루는 도구입니다. [Windows 앱](../signet-client/README.md)을 쓸 수 없는 PC(Linux, macOS)를 위한 것입니다. 파일 하나(`signetctl.py`)이고 Python 표준 라이브러리만 씁니다(3.9 이상).

앱이 하는 일 가운데 이것만 합니다.

| 하는 일 | 명령 |
|---|---|
| 이 PC의 서명 키를 서버에 등록하고 조회 토큰 받기 | `enroll` |
| 스택 상태, 배포 기록과 로그, 알림, 허용된 서명 키 보기 | `status`, `deploys`, `deploy <id>`, `events`, `signers` |
| 배포 멈추기·다시 돌리기, 재배포 요청, 배포 승인·거부 | `pause`, `resume`, `redeploy`, `approve`, `reject` |

하지 않는 것: 계정·서명 키·서버 설정 관리, 스택 추가와 제외, 되돌리기, 이력 이어 받기, 알림 창. 이런 일은 Windows 앱이나 서버의 `signet` 명령으로 합니다. 서명 키 승인, 계정 만들기, 이력 이어 받기처럼 서명한 승인이 붙는 요청도 이 도구에는 없습니다. 이 도구가 서명하는 승인은 조회 토큰을 다시 받을 때 붙이는 것(`token_renew`) 하나뿐입니다.

## 쓰기

받아 둔 저장소에서 바로 실행합니다. 설치할 것이 없습니다.

```bash
python3 signet-cli/signetctl.py --help
```

### 1. 서명 키 만들기와 등록

키가 없으면 OpenSSH로 만듭니다. 암호를 꼭 겁니다.

```bash
ssh-keygen -t ed25519
```

공개 키를 서버에 등록합니다. 서버 관리자가 만들어 준 계정의 비밀번호를 묻고, OTP를 켠 계정이면 코드도 묻습니다. 관리 계정은 OTP를 켜 둬야 등록할 수 있습니다. OTP는 Windows 앱이나 서버의 `signet set-otp`로 켭니다.

```bash
python3 signet-cli/signetctl.py enroll https://example.com/ops/v1 --name my-laptop
```

- `--name`은 기기 이름이고 서명자 이름이 됩니다. 다른 키는 `--key ~/.ssh/다른키.pub`로 고릅니다. 받는 키는 `ssh-ed25519`와 `sk-ssh-ed25519@openssh.com`입니다.
- 공개 키(`.pub`)만 읽습니다. 비밀 키 파일은 열지 않습니다(토큰을 다시 받을 때는 `ssh-keygen`이 그 키로 서명합니다).
- 서버의 첫 키가 아니면 새 키는 관리자의 승인을 기다립니다. 승인 전에는 조회가 되지 않습니다.
- 같은 이름의 기기가 이미 있으면 먼저 묻습니다. 등록하면 그 기기는 다시 등록해야 합니다. `--replace`를 붙이면 묻지 않고 등록합니다. 0.11보다 오래된 서버는 이름을 확인해 주지 않아서 묻지 않고 등록합니다.
- 이미 등록된 키로 다시 등록하면(조회 토큰을 잃었을 때) 그 키로 서명해 토큰만 다시 받습니다. `--name`은 그 키를 처음 등록할 때 쓴 이름과 같아야 합니다. 다르면 맞는 이름을 알려 주고 멈춥니다. 새 토큰이 통하는 것을 확인하기 전에는 갖고 있던 토큰을 지우지 않습니다. 확인하는 사이에 연결이 끊기면 새 토큰을 따로 적어 두고, 다음에 조회할 때 갖고 있던 토큰이 통하지 않으면 그것으로 바꿉니다. 다른 서버에서 받은 것이면 하루 동안 조회할 때마다 써 보고, 통하면 그 서버로 옮깁니다. 서버에서 폐기한 키로는 다시 등록할 수 없습니다. `ssh-agent`에 키가 올라가 있거나 비밀 키 파일이 공개 키 옆에 있어야 합니다.

### 2. 커밋에 서명하기

Windows 앱은 서명을 대신 받아 주는 프로그램을 따로 두지만, 여기서는 git과 OpenSSH가 직접 합니다. 아래 명령이 필요한 git 설정을 보여 줍니다(직접 바꾸지는 않습니다).

```bash
python3 signet-cli/signetctl.py git-config
```

키의 암호는 `ssh-agent`가 맡습니다. 앱이 하는 "서명할 때마다 무엇에 서명하는지 보여 주고 기록하기"는 여기에 없습니다.

### 3. 보기와 다루기

```bash
python3 signet-cli/signetctl.py status
python3 signet-cli/signetctl.py deploys --limit 10
python3 signet-cli/signetctl.py deploy 1797682463-shop      # 기록 하나와 로그
python3 signet-cli/signetctl.py events --follow             # 알림을 계속 받기
python3 signet-cli/signetctl.py pause shop --reason "DB 점검"
python3 signet-cli/signetctl.py approve shop                # 기다리는 커밋을 보여 주고 되묻습니다
```

조회 명령에 `--json`을 붙이면 서버의 응답을 그대로 냅니다. `events --follow`는 `--json`을 붙여도 글로 냅니다. 배포 조작은 할 때마다 로그인합니다. 받은 요청의 결과는 알림(`events`)으로 옵니다.

`events`는 최근 알림을 `--limit`건(기본 30) 보여 줍니다. `--follow`를 붙이면 이어서 새 알림을 기다립니다. 연결이 끊기거나 서버가 5xx로 답하면 5초부터 두 배씩, 5분까지 간격을 늘려 다시 받습니다. 토큰이 통하지 않을 때처럼 4xx로 답하면 멈춥니다.

## 어디에 무엇을 두나

| 것 | 곳 |
|---|---|
| 서버 주소, 조회 토큰, 기기 이름, 계정 아이디, 공개 키 파일 경로 | `~/.config/signetctl/config.json` (권한 600. `XDG_CONFIG_HOME`이 있으면 `~/.config` 대신 그 아래에 둡니다. Windows에서는 이 PC에만 있는 `%LOCALAPPDATA%\signetctl`. 예전 위치 `%APPDATA%\signetctl`의 파일은 읽고, 다시 저장할 때 지웁니다) |
| 비밀번호, OTP 코드 | 두지 않습니다. 물어서 받고, 요청을 보낸 뒤 버립니다. 명령줄 인자로는 받지 않습니다 |
| 로그인 세션 | 두지 않습니다. 명령 하나가 끝나면 서버에 닫아 달라고 합니다 |

- 환경 변수 `SIGNETCTL_CONFIG`에 파일 경로를 적으면 위의 자리 대신 그 파일을 씁니다. 이때는 Windows의 예전 위치도 읽지 않습니다.
- 조회 토큰은 읽기만 되는 값입니다. 그래도 파일을 남에게 주지 마세요. 환경 변수 `SIGNET_SERVER`와 `SIGNET_TOKEN`이 있으면 파일보다 먼저 씁니다. `SIGNET_SERVER`로 다른 서버를 가리키면 파일에 든 토큰은 보내지 않으므로 `SIGNET_TOKEN`도 같이 적습니다.
- `https` 주소만 받습니다. 이 PC 자신(`127.0.0.1`, `localhost`, `::1`)만 예외인데, [가짜 창구](../docs/examples/mock-ops.py)로 시험할 때 쓰려는 것입니다. 가짜 창구는 조회에만 답해서 `status`, `deploys`, `deploy`, `events`, `signers`만 됩니다(`enroll`과 배포 조작은 `404`로 끝납니다). 등록하지 않고 환경 변수로 붙이며, 토큰은 형식(`sgt_`와 20자 이상)만 맞으면 됩니다.

  ```bash
  SIGNET_SERVER=http://127.0.0.1:8787/ops/v1 SIGNET_TOKEN=sgt_xxxxxxxxxxxxxxxxxxxxxxxx python3 signet-cli/signetctl.py status
  ```
- 서버가 다른 주소로 넘기는 응답은 따라가지 않습니다. 따라가면 토큰이 그 주소로 갑니다.
- 서버에서 온 글자(커밋 제목, 배포 로그)는 제어 문자를 지우고 보여 줍니다.

## 시험

```bash
cd signet-cli && python3 -m unittest discover -s tests
```

[명세](../docs/ops-api-spec.md)대로 답하는 가짜 창구를 띄워서 명령을 돌려 봅니다. 진짜 서버에 붙여 본 시험은 아닙니다. 명세가 바뀌면 이 도구와 시험의 가짜 창구를 같이 고칩니다.
