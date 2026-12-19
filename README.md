# signet

서명된 커밋만 서버에 배포되게 하려고 만든 프로그램입니다. 서버에서 도는 것 하나와 개발 PC에서 도는 것 하나가 한 쌍으로 움직입니다.

- **signet-server**는 서버에서 돕니다. GitHub에 올라온 커밋의 서명을 확인해서, 등록해 둔 키로 서명된 커밋만 직접 배포합니다. 배포 결과와 서버 상태는 HTTP 창구로 내보냅니다. 앱이 쓰는 계정도 서버가 직접 가지고 있습니다(`signet add-account`).
- **signet-client**는 Windows PC에서 돕니다(화면에는 Signet이라고 나옵니다). 서명 키를 암호로 잠가 두고, `git commit`을 할 때 서명을 처리하고, 서버의 배포 상태와 경보를 보여 줍니다.

<img src="docs/images/overview.png" alt="Signet 개요 화면: 키 잠금 상태, 스택별 서명·배포 상태, 서버 디스크 사용량" width="820">

PC 쪽 앱의 개요 화면입니다. 이 저장소의 화면 사진에 나오는 서버·저장소·스택·커밋·계정은 전부 지어낸 값입니다. 다른 화면은 [signet-client/README.md](signet-client/README.md#화면)에 모아 두었습니다.

## 왜 만들었나

자동 배포는 보통 "저장소에 올라오면 배포한다"에서 끝납니다. 편하긴 한데, GitHub 계정이나 저장소, CI 가운데 하나만 뚫려도 공격자가 올린 코드가 그대로 서버에서 실행됩니다.

그래서 믿는 대상을 GitHub에서 서명 키로 옮겼습니다. 서버는 허용해 둔 키로 서명된 커밋만 배포합니다. 그 키는 개발 PC에만 있고 암호로 잠겨 있습니다. GitHub 계정이 넘어가더라도 서명 키가 없으면 서버에는 아무것도 배포되지 않습니다.

서명 없는 커밋이 올라오면 서버는 배포를 거부하고, PC의 앱이 바로 알려 줍니다.

<img src="docs/images/alert-window.png" alt="긴급 알림 창: 서명 없는 커밋의 배포가 거부됨" width="392">

## 동작 흐름

```
 개발 PC                                      GitHub                      서버
┌──────────────────────────┐                ┌────────┐      ┌──────────────────────────────┐
│ git commit               │                │        │      │ 감시  1분마다 브랜치 조회     │
│   └▶ signet-sign.exe     │   서명한 커밋  │ 저장소 │◀─────│ 검증  서명 판정              │
│        └▶ Signet (트레이)│ ──── push ───▶ │        │      │ 배포  조건이 맞으면 직접 배포 │
│             └▶ ssh-keygen│                └────────┘      │ 수집  서버 상태 기록          │
│                          │                                │ 창구 (HTTP)                   │
│ Signet 창: 상태·알림     │◀──────── 배포 상태·사건 ───────│                              │
└──────────────────────────┘                                └──────────────────────────────┘
```

1. PC에서 커밋하면 git이 `gpg.ssh.program`에 등록된 `signet-sign.exe`를 부릅니다. 키가 잠겨 있으면 Signet이 암호 창을 띄우고, 풀려 있으면 바로 서명합니다.
2. 서명한 커밋을 평소처럼 GitHub에 올립니다.
3. 서버가 1분마다 GitHub를 조회해서 새 커밋을 가져오고 서명을 판정합니다. 웹훅을 쓰지 않아서 GitHub에서 서버로 들어오는 연결은 없습니다.
4. 아래 세 가지가 모두 맞으면 서버가 배포합니다.
   - 브랜치의 마지막 커밋이 허용된 키로 서명돼 있습니다.
   - 그 커밋이 지금 배포본의 후속 커밋입니다. 되돌리거나 갈라진 이력은 거부합니다.
   - 스택에 CI 워크플로를 적어 두었다면 그 워크플로가 통과했습니다.
5. 배포 결과와 서버 상태(컨테이너, 디스크, 백업, 인증서 등)는 조회 창구로 나갑니다. PC의 Signet이 이것을 받아 화면과 알림으로 보여 줍니다.

## 저장소 구성

폴더는 셋입니다. 서버에 올릴 것은 `signet-server`, PC에서 빌드할 것은 `signet-client`, 둘이 주고받는 형식을 적은 문서가 `docs`입니다.

```
signet/
├─ .signet.env.example     서버마다 다른 값의 견본 (복사해서 .signet.env 로 씁니다)
├─ docs/
│  ├─ ops-api-spec.md      조회 창구의 형식. 서버와 앱이 함께 지키는 약속
│  ├─ examples/            응답 예시 (앱의 단위 시험이 이 파일들을 읽습니다)
│  └─ images/              README 에 넣은 화면 사진
├─ signet-client/          PC 쪽 프로그램 (Rust)
│  ├─ README.md            빌드와 사용법
│  ├─ HANDOVER.md          정해 둔 것과 그 까닭
│  ├─ build.rs             .signet.env 를 읽어 빌드에 넣습니다
│  └─ src/
└─ signet-server/          서버 쪽 프로그램 (Python, 표준 라이브러리만)
   ├─ README.md            설치와 운영
   ├─ install.sh           설치
   ├─ token.sh             조회 토큰 발급·폐기
   ├─ run.py               실행기
   ├─ signet/              감시·검증·배포·수집·창구·계정
   ├─ systemd/             유닛 파일
   ├─ templates/           정해진 배포 절차
   ├─ etc/                 설정 견본
   └─ tests/
```

## 필요한 것

서버에는 systemd가 있는 Linux, Python 3.11 이상, git 2.34 이상, OpenSSH(`ssh-keygen`), rsync, `setpriv`가 있어야 합니다. 조회 창구를 서버 밖에서 보려면 그 앞에 둘 HTTPS 리버스 프록시도 필요합니다.

PC는 Windows 10이나 11이고, 빌드에 Rust(stable, `x86_64-pc-windows-msvc`)와 git이 필요합니다. OpenSSH는 Windows에 들어 있는 것(`C:\Windows\System32\OpenSSH\`)을 그대로 씁니다.

저장소가 있는 GitHub 계정은 당연히 있어야 하고, 앱에서 키를 등록하거나 스택을 관리하려면 signet 계정도 있어야 합니다. 서버에서 `signet add-account`로 만들고, OTP는 원하면 켭니다. 이 부분은 선택입니다.

## 시작하기

처음이라면 이 순서를 권합니다.

1. 서버부터 설치합니다. [signet-server/README.md](signet-server/README.md)의 "설치 따라 하기"를 위에서부터 따라가면 됩니다(받기 → 설치 → 배포 키 → `projects.toml` → 서명 키). 처음에는 스택을 관찰 모드(`observe`)로 두세요. 서명을 판정해서 기록만 하고 배포는 하지 않으니, 지금 쓰는 배포 방식을 건드리지 않고 시험해 볼 수 있습니다.
2. PC에서 [`.signet.env.example`](.signet.env.example)을 `.signet.env`로 복사하고 서버 주소를 적습니다. 자세한 것은 바로 아래 [서버마다 다른 값](#서버마다-다른-값)에 있습니다.
3. 앱을 빌드해서 실행합니다. [signet-client/README.md](signet-client/README.md)대로 `cargo build --release`를 한 뒤 `signet.exe`를 실행하면, 첫 실행 안내가 서명 키 → 서버 등록 → git 연동 순서로 물어봅니다. 앱을 쓰지 않고 git의 SSH 서명만 써도 서버 쪽은 똑같이 동작합니다.
4. 서명한 커밋을 하나 올려 봅니다. 서버가 `valid`로 판정하는지 앱의 배포 화면이나 조회 창구에서 확인합니다.
5. 확인이 끝난 스택을 강제 모드(`enforce`)로 바꿉니다. 바꾸기 전에 한 번은 손으로 배포해 두어야 하는데, 이 과정은 [배포 켜기](signet-server/README.md#배포-켜기)에 적어 두었습니다. 이때부터 서명 없는 커밋은 배포되지 않습니다.

## 서버마다 다른 값

이 저장소는 공개해 두는 것을 전제로 만들었습니다. 그래서 특정 서버의 주소나 계정, 설정은 저장소에 넣지 않고 아래 자리에 둡니다.

- 서버 주소 같은 값은 저장소 최상위의 `.signet.env`에 둡니다. [`.signet.env.example`](.signet.env.example)을 복사해서 채우면 됩니다. `.gitignore`에 들어 있어서 올라가지 않습니다.
- 서버 설정의 사본을 PC에도 두고 싶으면 `local/` 폴더에 둡니다. 이 폴더도 올라가지 않습니다.
- 서버의 실제 설정은 서버의 `/etc/signet/`에 있습니다([signet-server/README.md](signet-server/README.md)).

`.signet.env`에 적는 값은 이렇습니다.

| 키 | 쓰임 |
|---|---|
| `SIGNET_SERVER_URL` | 조회 창구의 주소(끝이 `/ops/v1`). 앱을 처음 실행할 때 기본 서버 주소가 됩니다 |
| `SIGNET_SITE_DIR` | 서버 설정 사본을 둘 곳 (선택) |

앱은 **빌드할 때** `SIGNET_SERVER_URL`을 읽습니다. 값을 바꿨으면 다시 빌드해야 하고, 만들어진 실행 파일에는 빌드한 사람의 값이 들어갑니다. 어차피 각자 직접 빌드해서 쓰는 프로그램이라 이렇게 했습니다.

문서와 예시에 나오는 `example.com`, `octocat`, `alice`는 자리 표시입니다.

## 보안에서 전제로 둔 것

- GitHub를 믿지 않습니다. 서버가 GitHub에서 받아 온 것은 서명을 확인하기 전까지 신뢰하지 않는 입력으로 다룹니다.
- 서명 키가 전부입니다. 서명된 커밋은 서버에서 빌드되고 실행되므로, 키를 가진 사람은 서버 관리자와 같은 신뢰를 받습니다. 그래서 키는 PC에만 두고 암호로 잠급니다.
- 허용 키 목록은 GitHub를 거치지 않는 길로만 바뀝니다. 서버 관리자가 파일을 직접 고치거나, 계정 확인을 거친 등록 요청으로만 바뀝니다.
- 조회 토큰으로는 읽기만 됩니다. 토큰이 새더라도 서버의 무엇도 바꿀 수 없습니다. 키 등록과 스택 관리는 할 때마다 계정을 다시 확인하고, OTP를 켠 계정이면 코드도 확인합니다.
- CI 결과는 품질을 확인하는 용도로만 씁니다. 배포해도 되는지는 서명으로 판단합니다.
- 실행 파일을 배포하지 않습니다. 저장소가 뚫리면 릴리스 파일이 곧 키 암호를 훔치는 길이 되기 때문에, 소스를 받아 직접 빌드해서 씁니다.

더 자세한 내용은 [서버 쪽 보안 설계](signet-server/README.md#보안-설계)와 [앱 쪽 보안 메모](signet-client/README.md#보안-메모)에 나눠 적었습니다.

## 이 저장소에서 지키는 것

코드를 고치게 된다면 아래는 지켜 주세요. 까닭은 [signet-client/HANDOVER.md](signet-client/HANDOVER.md)에 있습니다.

- 실행 파일은 쓰는 PC에서 소스로 직접 빌드합니다. 릴리스 내려받기나 자동 업데이트 기능은 만들지 않습니다.
- 암호화와 서명을 직접 구현하지 않습니다. Windows의 OpenSSH 도구에 맡깁니다.
- `Cargo.lock`을 커밋하고, 의존성은 꼭 필요한 것만 둡니다.
- 개인 키, 조회 토큰, 서명 기록은 저장소 밖(사용자 폴더)에 둡니다.
- 특정 서버의 주소나 이름을 소스와 문서에 적지 않습니다.

## 문서

- [signet-server/README.md](signet-server/README.md): 서버 설치, 스택 추가, 배포 켜기, 배포가 처리되는 과정, 운영
- [signet-client/README.md](signet-client/README.md): 앱 빌드, 첫 실행, 화면별 사용법, 문제 해결
- [signet-client/HANDOVER.md](signet-client/HANDOVER.md): 앱에서 정해 둔 것과 그 까닭, 서버와 맞춰야 하는 동작
- [docs/ops-api-spec.md](docs/ops-api-spec.md): 조회 창구의 요청·응답 형식
- [docs/examples/](docs/examples/): 응답 예시
