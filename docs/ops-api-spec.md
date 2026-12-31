# signet 운영 API — 인터페이스 (v0.16, 2026-12-26)

> 이 문서의 `example.com` · `octocat` · `alice` 는 예시 값이다. 실제 서버 주소는 저장소 최상위의 `.signet.env`(`SIGNET_SERVER_URL`, 올리지 않는 파일)에 둔다. 형식은 [`.signet.env.example`](../.signet.env.example).

서버 쪽(`signet-server`)이 **구현되어 돌고 있는 상태**를 적은 문서다. v0.1 초안과 달라진 점은 맨 아래에 있다.
실제 응답을 그대로 떠 놓은 파일이 [examples/](examples/) 에 있다.

## 1. 전체 그림

- API 서버는 조회가 기본이다. 쓰기는 **서명 키 등록**(5절), **스택 요청**(6.3~6.12절, 6.15절), **계정·서버 관리**(6.14절), 웹 화면의 로그인·로그아웃(6.13절)뿐이고 signet 계정 확인을 거친다. API 서버는 요청을 내려놓기만 하고, 반영은 root 프로세스가 역할과 서명을 다시 검사한 뒤에 한다. 그 외의 GET·HEAD 가 아닌 요청은 404 또는 405.
- 스택마다 **관찰**(`mode: "observe"`)이거나 **배포**(`"enforce"`)다. 관찰은 서명을 판정해 기록만 하고, 배포는 서명된 커밋만 올린다. 응답 형식은 같고 값만 다르다(3.5절).

## 2. 접속

| 항목 | 값 |
|---|---|
| 기준 주소 | `https://example.com/ops/v1` |
| 인증 | `Authorization: Bearer <토큰>` — 조회 요청 전부에 필요. 토큰은 키 등록(5절)의 응답으로 받는다 |
| 토큰 형식 | `sgt_` + 43자 (영문·숫자·`-`·`_`). 기기마다 하나, 서버에는 해시만 저장 |
| 응답 | `application/json; charset=utf-8`, `Cache-Control: no-store` |
| 시각 | 모두 UTC, `2026-12-19T06:22:15Z` 형식 |

| 상태 코드 | 뜻 | 본문 |
|---|---|---|
| 200 | 정상 | 아래 각 절 |
| 401 | 토큰 없음·틀림·폐기됨 (0.5초 늦게 응답) | `{"error": "unauthorized"}`. 승인을 기다리는 등록의 토큰이면 `signer_pending`, 거부됐거나 버려진 등록의 토큰이면 `signer_declined`(30일 동안, v0.11) |
| 404 | 없는 경로·없는 id | `{"error": "not_found"}` |
| 405 | GET/HEAD 가 아님 | 본문 없음 (엣지가 응답) |
| 503 | 서버가 아직 첫 수집 전 | `{"error": "not_ready"}` |
| 502 | API 서버가 내려가 있음 | 엣지가 응답 (JSON 아님) |

토큰은 서명 키와 무관하다. 토큰이 새어도 읽기만 가능하다. OS의 보관소(Windows 자격 증명 관리자, macOS 키체인)에 저장하고 파일·로그에 남기지 않는다.

## 3. 조회

### 3.1 `GET /status`

서버가 1분마다 다시 만드는 전체 상태. 예: [examples/status.json](examples/status.json)

admin 이 아닌 계정(v0.13)에게는 서버 관리에 쓰는 값을 빼고 준다(계정이 적혀 있지 않은 조회 토큰 — 서버의 `token.sh` 로 낸 것, 계정을 적기 전에 등록한 기기 — 은 admin 과 같이 전부 받는다. 3.4, 6.2 도 같다): `github`, `backups`, `remote_stacks`, `host.ssh_banned`, `host.updates`. 앱은 이 키들이 없을 수 있다고 보고 그 칸을 감춘다.

```json
{
  "generated_at": "2026-12-19T06:23:17Z",
  "server_version": {"version": "0.9.0", "tag": "v0.9.0", "commit": "295ca108…", "dirty": false, "signed": true, "installed_at": "2026-12-19T06:22:06Z"},
  "mode": "observe",
  "stacks": [
    {
      "name": "shop",
      "repo": "octocat/shop",
      "branch": "main",
      "mode": "observe",
      "deployed_commit": "61b891eb9e7ce0da28826b9c1bca5fc0fd280662",
      "deployed_at": null,
      "github_tip": "61b891eb9e7ce0da28826b9c1bca5fc0fd280662",
      "github_tip_subject": "README 오타 수정",
      "github_tip_seen_at": "2026-12-19T06:22:15Z",
      "signature": {"status": "none", "principal": null, "fingerprint": null, "kind": null},
      "ci": {"state": "passed", "total": 4},
      "in_sync": true,
      "state": "idle"
    }
  ],
  "containers": {"running": 17, "total": 18, "unhealthy": []},
  "host": {
    "disk": [{"mount": "/", "used_pct": 41, "free_gb": 212}],
    "reboot_required": false,
    "updates": {"pending": 4, "security": 0},
    "cert_expires_at": "2027-02-20T09:00:00Z",
    "ups": {"status": "online", "low_battery": false, "charge_pct": 100, "runtime_s": 2700},
    "ssh_banned": []
  },
  "backups": {"shop-db": {"last_ok_at": "2026-12-18T19:30:09Z", "last_result": "ok", "max_age_hours": 26}}
}
```

| 필드 | 값 | 설명 |
|---|---|---|
| `generated_at` | 시각 | 3분 넘게 지났으면 서버의 수집이 멈춘 것 → 앱에서 "정보가 오래됨" 표시 |
| `server_version` | 객체 | 설치된 `signet-server`. `version`(예 `0.9.0`), `tag`(태그에서 설치했으면 그 이름, 아니면 빈 문자열), `commit`, `dirty`(커밋되지 않은 상태로 설치됨), `signed`(그 커밋이 서버가 허용한 키로 서명돼 있었음). 옛 서버는 `commit`·`dirty`·`installed_at` 만 준다 |
| `stacks[].name` | `shop`, `shop-dev`, `blog` | 늘어날 수 있다 |
| `stacks[].deployed_commit` | 40자 또는 `null` | 지금 서버에 배포된 커밋. 알 수 없으면 `null` |
| `stacks[].deployed_at` | 시각 또는 `null` | API 서버가 배포본 변화를 본 시각. API 서버 설치 전의 배포는 `null` |
| `stacks[].github_tip` | 40자 또는 `null` | GitHub 브랜치의 마지막 커밋 (서버가 마지막으로 본 것) |
| `stacks[].signature.status` | `valid` / `untrusted` / `none` | 허용 키의 서명 / 서명은 있으나 허용되지 않은 키 / 서명 없음 |
| `stacks[].signature.principal` | 문자열 또는 `null` | `valid` 일 때 허용 목록의 이름 |
| `stacks[].signature.fingerprint` | `SHA256:…` 또는 `null` | 서명한 키의 지문 (`untrusted` 일 때도 채워질 수 있다) |
| `stacks[].signature.kind` | `ssh` / `pgp` / `null` | `pgp` 는 GitHub 웹에서 만든 커밋 등 — 항상 `untrusted` |
| `stacks[].signature.via` | `merge` 또는 없음 | (v0.14) 서명이 아닌 다른 근거로 받았을 때. `merge`: GitHub 병합 커밋을 서버가 다시 계산해 확인했다(스택의 `accept_merges`, 기본 켜짐). 그때 `principal`·`fingerprint` 는 합친 커밋의 서명이다 |
| `stacks[].signature.merge` | `{"base", "head"}` 또는 없음 | (v0.14) `via` 가 `merge` 일 때 병합 커밋의 첫 부모(`base`)와 둘째 부모(`head`, 보통 PR 의 마지막 커밋) |
| `stacks[].signature.note` | 문자열 또는 없음 | 받지 않은 이유(예: `이 스택에 허용되지 않은 서명자`, `서명 없는 부모: 1a2b3c4`) |
| `stacks[].ci.state` | `passed` / `failed` / `pending` / `none` / `unknown` | GitHub 의 검사 결과 요약. 참고용이며 보안 판단 근거가 아니다 |
| `remote_stacks.enabled` | bool | 원격 스택 추가(6절)가 켜져 있는지 |
| `remote_stacks.owner` | 문자열/null | 서버의 GitHub 토큰 소유자. 추가할 수 있는 소유자 전체는 `remote_stacks.owners`(v0.10)이고, 토큰 소유자가 바뀌면 그 소유자는 거기에 빠진다(v0.13, 6.14) |
| `remote_stacks.templates` | 배열 | 고를 수 있는 배포 절차 |
| `stacks[].managed` | bool | 원격으로 추가한 스택이면 true |
| `stacks[].host` | 문자열/null | 저장소가 GitHub 밖에 있는 스택이면 그 호스트(`git.example.com`, SSH 포트가 다르면 `git.example.com:2222`). GitHub 이면 `null` 이거나 없다. 이런 스택은 `ci.state` 가 항상 `none` 이다 |
| `stacks[].deploy_key` | 문자열/null | 서버가 아직 저장소를 읽지 못한 원격 추가 스택의 배포 키(공개 키). GitHub 에 등록해야 한다 |
| `stacks[].in_sync` | bool | `deployed_commit == github_tip` |
| `stacks[].mode` | enum | 스택별 `observe` / `enforce` (v0.4). `enforce` 는 signet 이 직접 배포 |
| `stacks[].state` | enum | `idle`(일치) / `pending`(배포 대기·CI 대기) / `deploying` / `paused`(일시정지한 `enforce` 스택, 6.10) / `waiting_approval`(마지막 커밋이 배포 승인을 기다림, 6.11) / `failed` / `rejected` / `skipped` / `waiting_repo`(배포 키 미등록 등으로 저장소를 아직 읽지 못함). 여럿에 해당하면 이 순서로 정한다: `deploying` → `paused` → `waiting_approval` → `waiting_repo` → `idle`(일치하거나 마지막 커밋을 모름) → 마지막 커밋의 마지막 판정이 `failed`·`rejected`·`skipped` 면 그 값 → 나머지는 `pending` |
| `stacks[].last_deploy` | 객체/null | `{id, commit, result, failed_step, reason, finished_at}` — signet 의 마지막 판정 |
| `stacks[].deploying` | bool | 지금 배포 중 |
| `stacks[].waiting_ci` | 문자열/null | CI 를 기다리는 중이면 그 상태(`pending`/`none`/`unknown`) |
| `stacks[].history_blocked` | 객체 또는 없음 | (v0.14) 마지막 커밋이 배포본에서 이어지지 않아 거부된 상태(강제 푸시 등). `{"commit": 마지막 커밋, "deployed": 배포본}`, 이어 받기 승인을 받았으면 `"accepted_by": 서명한 키의 이름` 이 붙는다. 그런 상태가 아니면 키가 없다. 6.15 |
| `stacks[].watch_error` | 객체 또는 없음 | (0.15.6) 서버가 이 스택의 새 커밋을 10분 넘게 받지 못하고 있다. `{"since": 처음 실패한 시각, "reason": 이유}`. 그동안 `github_tip`·`in_sync`·`state` 는 마지막으로 받은 때의 것이므로 "최신" 으로 보이지 않게 한다. 정상이면 키가 없다. 아직 한 번도 읽지 못한 원격 추가 스택에는 붙지 않는다(`state` 가 `waiting_repo`). 감시 프로세스가 서버 설정을 읽지 못하면 모든 스택에 같은 이유가 붙는다(0.15.7) |
| `github` | 객체/null | 서버의 GitHub 토큰 상태 `{token, since}`. `token` 은 `ok` / `rejected`(만료·폐기) / `invalid`(파일 내용이 토큰이 아님). 토큰을 두지 않았거나 아직 써 본 적이 없으면 `null`. 없는 필드로 와도(옛 서버) `null` 로 본다 |
| `containers` | 객체 또는 `null` | `unhealthy` 는 컨테이너 이름 목록 |
| `host.ups.status` | `online` / `on_battery` / `unknown` | `host.ups` 자체가 `null` 일 수 있다 |
| `host.updates` | `{"pending", "security"}` 또는 `null` | 대기 중인 업데이트 수와 그중 보안 업데이트 수(셀 수 없으면 각 값이 `null`). 1시간마다 갱신 |
| `backups.<이름>.last_result` | `ok` / `stale` | `stale` = `max_age_hours` 넘게 새 백업 없음 |
| `backups.<이름>.max_age_hours` | 숫자 또는 없음 | (0.15.5) 이 시간 안에 새 백업이 있어야 한다. 서버 설정 `[backups.<이름>] max_age_hours`, 기본 26 |

### 3.2 `GET /deploys?limit=20`

최근 배포 기록, 최신이 먼저. `limit` 1~200. 기록이 없으면 `{"deploys": []}`

관찰 모드에서는 배포본 커밋이 바뀐 것을 본 기록만 쌓인다.

```json
{"deploys": [{
  "id": "1797661500-shop-dev", "stack": "shop-dev", "branch": "dev",
  "commit": "fb08465e…(40자)", "subject": "커밋 제목 또는 null",
  "signer_fingerprint": "SHA256:… 또는 null",
  "started_at": null, "finished_at": "2026-12-19T07:05:00Z",
  "result": "observed", "failed_step": null
}]}
```

`result`:

| 값 | 뜻 |
|---|---|
| `observed` | 관찰 모드 스택에서 배포본 커밋이 바뀐 것을 봄(배포는 러너가 함) |
| `succeeded` | signet 이 배포했고 모든 단계 통과 |
| `failed` | 배포 단계 하나가 실패 — `failed_step` 에 단계 이름 |
| `rejected` | 서명 없음·모르는 키·되돌린 이력이라 배포하지 않음 — `failed_step` 은 `서명` 또는 `이력` |
| `skipped` | CI 실패·시간 초과, 또는 CI 가 돌지 않는 변경이라 배포하지 않음 |

signet 이 판정한 기록(v0.4 부터)에는 필드가 더 있다:

```json
{"id": "1797668000-blog", "stack": "blog", "branch": "main",
 "commit": "…(40자)", "subject": "커밋 제목", "signer_fingerprint": "SHA256:…", "signer": "alice",
 "started_at": "2026-12-19T09:00:00Z", "finished_at": "2026-12-19T09:03:10Z",
 "result": "failed", "failed_step": "컨테이너 교체·확인", "reason": "컨테이너 교체·확인 단계 실패 · 이전 배포본으로 되돌림",
 "steps": [{"name": "체크아웃", "seconds": 1, "ok": true},
           {"name": "파일 동기화", "seconds": 0, "ok": true},
           {"name": "정책 검사", "seconds": 1, "ok": true},
           {"name": "Compose 설정 확인", "seconds": 0, "ok": true},
           {"name": "이미지 빌드", "seconds": 7, "ok": true},
           {"name": "컨테이너 교체·확인", "seconds": 181, "ok": false},
           {"name": "파일 되돌림", "seconds": 0, "ok": true}],
 "manual": false}
```

`manual: true` 는 서버에서 root 가 손으로 돌린 배포(되돌리기 포함)다.

### 3.3 `GET /deploys/{id}`

기록 하나. 목록의 항목에 `log`(문자열 또는 null)가 붙는다 — 배포 기록의 끝 60KB, 줄마다 `HH:MM:SS` 로 시작하고 단계 경계는 `── 단계 이름` 줄이다.

### 3.4 `GET /signers`

서버가 배포를 허용하는 키 목록. 키가 없으면 `{"signers": []}`

```json
{"signers": [{"principal": "alice", "key_type": "ssh-ed25519",
              "fingerprint": "SHA256:…", "comment": "git-signing"}]}
```

앱은 **내 키의 지문이 이 목록에 있는지** 보여 주면 된다. 없으면 "이 PC 의 키가 서버에 등록되지 않음".

`pending`(승인을 기다리는 키)의 `ip`·`account` 는 admin 에게만 간다(v0.13).

### 3.5 나중에 늘어날 값

형식은 유지하고 값만 늘린다. 앱은 **모르는 필드는 무시하고, 모르는 enum 값은 "알 수 없음"으로 표시**해야 한다(오류로 처리하지 않는다).

## 4. 알림 — `GET /events`

| 파라미터 | 기본 | 설명 |
|---|---|---|
| `since` | 없음 | 마지막으로 받은 `cursor`. 그 뒤의 이벤트만 온다 |
| `wait` | 25 | 새 이벤트가 없을 때 기다릴 최대 초 (0~25). 0 이면 바로 응답 |
| `limit` | 100 | 한 번에 받을 최대 개수 (1~500) |
| `tail` | 없음 | `1` 이면 `since` 와 상관없이 최근 이벤트 `limit` 건(오래된 것부터)과 지금의 `cursor` 를 기다리지 않고 바로 준다. 최근 이벤트부터 보여 주는 화면용(v0.10) |

응답은 항상 `{"events": [...], "cursor": "…"}`. 예: [examples/events.json](examples/events.json)

```json
{
  "events": [
    {
      "id": "000003",
      "at": "2026-12-19T06:22:41Z",
      "severity": "warning",
      "type": "signature_rejected",
      "title": "blog: 서명 없음",
      "detail": "7afeb5d README 오타 수정 (관찰 모드 — 배포에는 영향 없음)",
      "stack": "blog",
      "commit": "7afeb5d819bf95075ad49c03c5e509343a414158",
      "signature": "none"
    },
    {
      "id": "000004",
      "at": "2026-12-19T06:22:54Z",
      "severity": "info",
      "type": "daily_summary",
      "title": "일일 요약 2026-12-19",
      "detail": "컨테이너 17/18 · 백업 shop-db: ok · 보안 업데이트 0건"
    }
  ],
  "cursor": "000004"
}
```

### 받는 순서

1. **처음 연결**(`since` 없이): `{"events": [], "cursor": "000004"}` — 과거 이벤트는 주지 않고 지금 위치만 알려 준다. 바로 응답한다.
2. 받은 `cursor` 를 저장하고 `GET /events?since=<cursor>` 를 반복한다.
3. 새 이벤트가 있으면 바로, 없으면 최대 `wait` 초 뒤에 `events: []` 와 같은 `cursor` 로 응답한다. 새 이벤트는 생긴 뒤 1초 안에 전달된다.
4. 응답을 받으면 `cursor` 를 갱신하고 곧바로 다시 요청한다. 오류(네트워크, 5xx)면 5초 → 10초 → … 최대 5분으로 간격을 늘려 재시도한다. 401 은 재시도하지 말고 "토큰 확인 필요"로 표시한다.
5. 앱을 껐다 켠 뒤에는 저장해 둔 `cursor` 로 이어 받는다. 꺼져 있던 동안의 이벤트가 한꺼번에 온다 — 개별 알림 대신 "N건" 요약을 권한다.

### 규칙

- `id` 는 앞을 0 으로 채운 6자리 숫자 문자열이고 1씩 늘어난다. 999999 다음은 `1000000` 처럼 자리가 늘어난다. **숫자로 비교**한다(문자열로 비교하면 자리가 늘어날 때 순서가 거꾸로 된다).
- `since` 가 숫자가 아니면 서버는 기록이 초기화된 것과 같이 최근 이벤트를 처음부터 다시 준다.
- `cursor` 가 내가 보낸 `since` 보다 **작으면** 서버 기록이 초기화된 것이다. 이때 서버는 최근 이벤트를 처음부터 다시 준다. 앱은 받은 `cursor` 로 덮어쓰면 된다.
- 서버는 최근 2000건만 보관한다.
- 클라이언트의 HTTP 타임아웃은 `wait` + 10초 이상으로 둔다.
- 동시에 기다릴 수 있는 연결은 서버 전체 16개다. 넘치면 기다리지 않고 바로 빈 응답이 온다 → 응답이 `wait` 보다 훨씬 빨리 비어서 오면 1초 쉬고 다시 요청한다.

### 이벤트 종류

공통 필드: `id`, `at`, `severity`(`info` / `warning` / `critical`), `type`, `title`, `detail`. 종류에 따라 덧붙는 필드가 있고, 없을 수도 있다.

| type | severity | 덧붙는 필드 | 언제 |
|---|---|---|---|
| `commit_seen` | info (병합으로 받았으면 warning, v0.15) | `stack`, `commit`, `signature`=`valid`, `via`(v0.14), `pr`(v0.15) | 새 커밋이 허용 키로 서명돼 있음. GitHub 병합 커밋을 다시 계산해 받았으면 `via`=`merge`, 제목이 `… 병합 확인`이고, 병합 커밋 제목(`Merge pull request #N from …`)에서 읽은 PR 번호가 있으면 `pr`(정수)이 붙는다. `pr` 은 병합한 사람이 바꿀 수 있는 제목에서 읽은 참고값이다 |
| `signature_rejected` | warning (enforce 에서는 critical) | `stack`, `commit`, `signature`=`none`/`untrusted` | 새 커밋에 서명이 없거나 허용되지 않은 키 |
| `non_fast_forward` | critical | `stack`, `commit` | 브랜치가 과거로 되돌려짐(강제 push) |
| `deploy_observed` | info | `stack`, `commit` | 배포본 커밋이 바뀜 (관찰 모드 스택) |
| `stack_added` | critical | `stack`, `repo`, `ip`, `deploy_key` | 스택 추가 또는 복구 (6절) |
| `stack_removed` | critical | `stack`, `repo`, `ip`, `cleanup`(0.16) | 스택 제외. `cleanup` 은 같이 맡긴 정리(`none`·`containers`·`all`, 6.4) |
| `stack_cleaned` | warning | `stack`, `repo`, `cleanup` | 제외한 스택의 컨테이너를 내렸거나 배포 폴더까지 지움 (0.16) |
| `stack_cleanup_failed` | critical | `stack`, `repo` | 제외한 스택을 정리하지 못함 (0.16) |
| `stack_rejected` | warning | `stack`, `account` | 스택 요청 거부 — `detail` 에 사유. `account` 는 요청한 계정이고, 둘 다 요청에서 읽지 못하면 없다 |
| `deploy_started` | info | `stack`, `commit`, `deploy_id` | signet 이 배포를 시작 |
| `deploy_succeeded` | info | `stack`, `commit`, `deploy_id` | 배포 완료 |
| `deploy_failed` | critical | `stack`, `commit`, `deploy_id` | 배포 단계 실패 — `detail` 앞머리에 사유. 배포 도중 서버가 꺼졌으면 제목이 `배포 중단`, 기록의 `failed_step` 이 `중단` |
| `deploy_rejected` | critical | `stack`, `commit`, `deploy_id` | 서명·이력 조건에 걸려 배포하지 않음 |
| `deploy_skipped` | warning/info | `stack`, `commit`, `deploy_id` | CI 실패·시간 초과(warning), CI 대상 아닌 변경(info) |
| `history_accept_requested` | info | `stack`, `commit`, `account`, `signer` | (v0.14) 이력 이어 받기 승인을 받음. 다음 배포 주기에 판정한다 (6.15) |
| `history_accepted` | critical | `stack`, `commit`, `account`, `signer` | (v0.14) 배포본에서 이어지지 않는 마지막 커밋을 서명한 승인으로 배포함. 뒤에 평소의 `deploy_started` 가 이어진다 |
| `watch_failed` | warning | `stack` | (0.15.6) 새 커밋을 10분 넘게 받지 못함(배포 키 거부, 브랜치 없음, 검증 프로세스가 멈춤 등). `detail` 앞머리에 이유 |
| `watch_recovered` | info | `stack` | (0.15.6) 새 커밋을 다시 받음 |
| `container_unhealthy` | warning | `container` | 컨테이너가 비정상·재시작 반복 |
| `container_recovered` | info | `container` | 위 상태에서 회복 |
| `ups_on_battery` | critical | — | 정전 |
| `ups_restored` | info | — | 전원 복구 |
| `ssh_ban` | warning | `ip` | SSH 로그인 5회 실패로 차단 |
| `backup_failed` | warning | `backup` | 새 백업이 `max_age_hours`(기본 26시간) 넘게 없음 |
| `backup_ok` | info | `backup` | 새 백업 완료 |
| `reboot_required` | info | — | 업데이트 후 재부팅 필요 |
| `cert_expiring` | warning | — | 인증서 만료 14일 이내, 또는 이미 만료됨(제목이 `인증서 만료`) (하루 1번) |
| `daily_summary` | info | — | 매일 07:00 KST 이후 첫 수집 때 |
| `signer_added` | critical | `principal`, `fingerprint`, `ip`, `account`(0.15.6, 앱에서 승인했을 때 승인한 계정) | 새 서명 키가 등록됨(첫 키라 바로 허용됐거나, 앱의 서명한 승인 또는 서버 명령으로 승인함) |
| `signer_pending` | critical | `principal`, `fingerprint`, `ip` | 새 서명 키가 승인을 기다림. 앱에서 서명해 승인하거나(6.14 `POST /manage/signers/approve`) 서버에서 `signet approve-signer` 를 해야 효력이 생긴다. 이미 기다리는 키를 같은 이름과 계정으로 다시 요청한 것은 `warning` 이고 `repeated: true` 가 붙는다(0.15.13). 그때는 그 요청의 조회 토큰만 바뀐다 |
| `signer_removed` | critical | `principal`, `fingerprint`, `account`(0.15.6, 앱에서 뺐을 때) | 앱이나 서버에서 서명 키를 폐기함 |
| `token_revoked` | warning | `principal` | 서버에서 조회 토큰을 폐기함 |
| `login_failed` | warning | `account`, `ip` | 10분 안에 틀린 로그인이 3번째가 됨 (같은 대상은 10분에 한 번) |
| `otp_failed` | critical | `account`, `ip` | 비밀번호는 맞았는데 OTP 가 3번 이어서 틀림, 또는 5번 이어서 틀려 그 계정의 OTP 확인이 잠김(제목에 `(잠금)`). 틀릴 때마다 나지는 않는다(같은 계정은 10분에 한 번, 잠금은 따로 한 번) |
| `account_added` | critical | `account` | 계정을 만듦(서버 명령, 또는 앱의 6.14 `POST /manage/accounts`) |
| `account_changed` | warning | `account` | 비밀번호 변경, OTP 등록·해제 (제목에 무엇인지 나온다) |
| `account_removed` | warning | `account` | 계정 삭제 |
| `account_rejected` | warning | | 관리 화면이 넘긴 계정 요청을 서버가 거부함 (v0.13 에서 그 길이 없어져 더 나오지 않는다) |
| `signer_token_renewed` | warning | `principal`, `fingerprint`, `ip` | 이미 등록된 키로 조회 토큰 재발급 |
| `signer_rejected` | warning | `principal`, `account`(0.15.7, 알 때만) | 등록 요청이 서버 검사에서 거부됨. 그 등록의 토큰은 `401 signer_declined` 다(0.15.7) |
| `gh_token_rejected` | warning | — | GitHub 이 서버의 토큰을 거부함(만료·폐기) 또는 토큰 파일 형식 오류. 상태가 바뀔 때 한 번 |
| `gh_token_ok` | info | — | 거부되던 토큰이 다시 통함 |
| `requests_flood` | critical | — | 거부된 요청이 10분에 30건을 넘음. API 서버가 알린 로그인 실패(`login_failed`)도 같은 30건에 센다. OTP 실패(`otp_failed`, 0.15.10)와 기다리는 키를 다시 등록하는 요청(0.15.13)은 저마다 따로 30건을 센다. 넘은 종류는 그 10분 동안 이벤트로 남기지 않는다 (v0.13) |
| `gh_token_owner_changed` | critical | `owner` | 토큰을 다른 GitHub 계정의 것으로 바꿨다. 새 소유자는 서명 승인으로 소유자에 더하기 전에는 믿지 않는다 (v0.13) |
| `test` | info | — | 서버에서 손으로 넣은 테스트 이벤트 |

이 표에 없는 이벤트(스택 요청·승인·되돌리기·관리 요청의 결과 등)은 6절의 각 항목에 있다. **모르는 `type` 은 `title` 과 `detail` 을 그대로 보여 주면 된다.**

권장 표시: `critical` 은 꺼지지 않는 알림 + 트레이 아이콘 변화, `warning` 은 일반 알림, `info` 는 목록에만(옵션으로 알림).

PC 가 꺼져 있을 때를 위해 서버가 이벤트를 앱 밖으로도 보낼 수 있다(v0.10, 서버 설정 `[notify]`: Discord·Slack·ntfy·json 주소). 앱과는 따로 돈다. 그 상태는 `/status` 의 `notify`(`{"ok", "last_sent_at", "since"}`, 쓰지 않으면 `null`)이고, 막히거나 풀리면 이벤트 `notify_failed`·`notify_ok` 가 난다.

## 5. 서명 키 등록 — `POST /signers`

PC 의 앱이 **서버의 계정**으로 자기 공개 키를 등록하고, 조회 토큰을 받는다. Bearer 토큰 없이 부른다.

계정은 signet 계정이다. 서버 관리자가 `signet add-account <이름>` 으로 만들거나, admin 계정이 앱에서 서명한 승인을 붙여 만든다(6.14). 서버의 다른 웹 로그인 계정과는 별개다. 서버에 계정이 하나도 없으면 이 절과 6절의 `POST` 는 모두 `404 not_found` 다.

요청 (`Content-Type: application/json`, 본문 16KB 이하. 0.15.9 까지는 4KB):

```json
{
  "username": "아이디",
  "password": "비밀번호",
  "otp": "123456",
  "public_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI… git-signing",
  "name": "dev-pc",
  "approval": { … }
}
```

| 필드 | 설명 |
|---|---|
| `username`, `password` | signet 계정 |
| `otp` | 계정에 OTP 가 켜져 있을 때만 필요. 처음에는 빼고 보낸다 |
| `public_key` | `.pub` 파일의 한 줄. `ssh-ed25519` 또는 `sk-ssh-ed25519@openssh.com` 만 받는다. 뒤의 설명은 무시된다 |
| `name` | 기기 이름. 영문·숫자·`.`·`_`·`-`, 1~32자, 첫 글자는 영문·숫자. 서명의 주체 이름과 토큰 이름이 된다 |
| `approval` | (v0.13) 이 키가 이미 허용돼 있을 때만, 그리고 그때는 꼭. 6.14 의 서명한 승인으로 `action: token_renew`, `target: 그 키의 지문`, **이 키로** 서명한다. `name` 은 그 키가 허용된 이름이어야 한다 |

응답:

| 코드 | 본문 | 앱이 할 일 |
|---|---|---|
| 202 | `{"status": "accepted", "principal": "dev-pc", "fingerprint": "SHA256:…", "token": "sgt_…"}` | 토큰을 OS의 보관소(2절)에 저장. 등록은 몇 초 안에 반영된다 → `GET /signers` 에 지문이 보일 때까지 2초 간격으로 최대 30초 확인 |
| 202 | 위와 같고 `"approval": "pending"` 이 더 있다 | 새 키가 서버의 승인을 기다린다(v0.13 부터 이 서버의 첫 키가 아니면 항상 그렇다. 첫 키는 6.14 의 "첫 키": 허용된 키·대기 중인 키·폐기한 키가 하나도 없는 서버에서 `admin` 계정이 보낸 키.). 토큰은 저장하되 승인 전에는 조회가 `401` 이다. "관리자의 승인을 기다립니다" 를 안내하고, 30초마다 조회를 다시 해 본다 |
| 202 | 위와 같고 `"replaces": true` 가 더 있다(v0.11) | 같은 이름의 기기가 이미 있다. 이 키가 허용되면 그 기기의 조회 토큰이 바뀌어 그 기기는 다시 등록해야 한다. 앱은 등록 결과 화면에 이를 알린다(다른 이름으로 다시 등록하면 피할 수 있다) |
| 401 | `{"error": "otp_required"}` | OTP 입력 칸을 띄우고 `otp` 를 넣어 다시 보낸다 (틀린 시도로 세지 않는다) |
| 401 | `{"error": "otp_invalid"}` | 코드가 틀렸거나 이미 쓴 코드. **다음 코드가 뜰 때까지 기다렸다가** 다시 |
| 401 | `{"error": "invalid_credentials"}` | 아이디·비밀번호 다시 입력 |
| 400 | `{"error": "invalid_key"}` / `invalid_name` / `bad_request` | 입력 확인 |
| 400 | `{"error": "key_name", "name": "dev-pc"}` (0.15.6) | 이 키는 서버에 다른 이름으로 허용돼 있다. `name` 이 그 이름이다. 그 이름으로 다시 보낸다. 토큰은 만들어지지 않았다 |
| 400 | `{"error": "key_revoked"}` (0.15.7) | 서버에서 폐기한 키다. 다시 등록할 수 없다. 새 키를 만들어 등록한다. 토큰은 만들어지지 않았다 |
| 400 | `{"error": "key_pending"}` (0.15.8) | 이 키는 다른 이름이나 다른 계정으로 이미 승인을 기다리고 있다. 처음 보낸 이름과 계정으로 다시 보내거나, 관리자가 그 요청을 거부한 뒤 보낸다(0.15.11 부터 거부하고 12분 뒤). 토큰은 만들어지지 않았다 |
| 400 | `{"error": "signature_required"}` (v0.13) | 이미 허용된 키인데 `approval` 이 없다. 그 키로 `token_renew` 에 서명해 다시 보낸다 |
| 403 | `{"error": "forbidden"}` | `viewer` 계정. 서명 키는 `deployer` 이상만 등록한다 |
| 403 | `{"error": "otp_setup_required"}` | OTP 를 확인하지 않은 요청인데 그 계정에 OTP 가 필요하다(`admin` 계정, 또는 OTP 필수인 서버). 앱에서 OTP 를 켠 뒤 코드를 넣어 다시 보낸다(6.14) |
| 429 | `{"error": "rate_limited"}` + `Retry-After: 600` | 같은 주소에서 10분에 5번(계정당 20번) 틀림. 10분 뒤에 |
| 429 | `{"error": "otp_locked"}` + `Retry-After: <초>` | 비밀번호는 맞았고 OTP 를 5번 이어서 틀려 잠김. 처음 10분, 잠길 때마다 두 배(최대 하루) |
| 404 | `{"error": "not_found"}` | 서버에서 등록 API 서버가 꺼져 있음 |
| 500 | `{"error": "unavailable"}` | 잠시 뒤 다시 |

규칙:

- OTP 코드 하나는 **한 번만** 쓸 수 있다(로그인에 쓴 코드를 등록에 다시 쓸 수 없다). 같은 30초 칸에서 두 번 요청하면 두 번째는 `otp_invalid` 다.
- 같은 키를 다시 등록하면 키는 그대로 두고 **토큰만 새로 발급**한다(같은 이름의 예전 토큰은 폐기). 토큰을 잃어버렸을 때 쓰는 방법이다. v0.13 부터는 그 키로 서명한 `token_renew` 승인이 있어야 한다(공개 키만 아는 사람이 토큰을 받지 못하게). 승인이 맞지 않으면 `signer_rejected` 이벤트가 온다.
- 등록할 때마다 서버가 이벤트를 낸다: 새 키는 `signer_added`(critical), 토큰 재발급은 `signer_token_renewed`(warning). 내가 하지 않은 등록이 보이면 침해로 보고 대응한다.
- 허용 키는 기본 최대 8개다(서버 설정 `[limits] signers`). 키 폐기는 admin 계정이 앱에서 하거나(6.14 `POST /manage/signers/remove`) 서버에서 `signet remove-signer` 로 한다.
- 비밀번호·OTP 는 앱이 저장하지 않는다. 요청을 보내고 바로 메모리에서 지운다.
- **OTP 켜기와 자기 비밀번호 변경은 앱이 관리 세션으로 한다**(v0.12, 6.14 의 `POST /manage/otp`·`/manage/password`). 서버에서는 `signet set-otp <이름>`·`signet passwd <이름>` 으로 한다. 서버 밖의 계정 관리 화면이 계정을 만들던 길은 v0.13 에서 없어졌다. OTP 는 `admin` 계정에는 항상 필요하고(v0.13), 그 밖의 계정은 서버가 OTP 필수가 아니면 선택이다.

### 5.1 `POST /signers/check` — 기기 이름이 쓰이는지 (v0.11)

등록 요청을 보내기 전에 묻는다. 같은 이름의 기기가 있으면 등록이 허용될 때 그 기기의 조회 토큰이 바뀌므로, 앱은 덮어쓸지 먼저 묻는다.

요청 `{"username", "password", "name", "public_key"?}`. 비밀번호만 본다. OTP 코드는 한 번만 쓸 수 있어서 여기서 받지 않는다(바로 이어지는 등록에 써야 한다). 틀린 시도는 로그인과 같이 센다.

응답 `200 {"name", "in_use", "pending", "same_key", "key_name"?, "server_id"}`

- `in_use`: 그 이름의 기기(조회 토큰)나 서명 키가 이미 있다. 등록하면 기존 기기는 다시 등록해야 한다
- `pending`: 그 이름으로 승인을 기다리는 키가 있다
- `same_key`: 보낸 `public_key` 가 이미 허용된 키다(토큰만 다시 받는 등록이다. 덮어쓰기를 물을 필요가 없다). v0.13 부터 그때는 등록에 `token_renew` 승인을 붙인다(5절)
- `key_name`(0.15.6): `same_key` 일 때 그 키가 허용된 이름. 보낸 `name` 과 다르면 이 이름으로 등록해야 한다. 옛 서버에는 없다
- `server_id`(v0.13): 그 승인에 적을 서버 식별자. 로그인(`POST /session`)을 따로 하지 않아도 되게 여기서 준다

오류: `401 invalid_credentials`, `403 forbidden`(viewer), `400 invalid_name`, `429 rate_limited`. 옛 서버는 `404` 다(그때는 묻지 않고 등록하고 응답의 `replaces` 를 본다).

## 6. 스택 추가·제외

자동 배포 대상(스택)을 늘리거나 뺀다. 순서는 **로그인 → 저장소 고르기 → 브랜치 고르기 → 등록**이다.

서버가 허용하는 범위는 고정돼 있다. 요청으로 바꿀 수 없다.

- 저장소 소유자는 `/status` 의 `remote_stacks.owners` 중 하나여야 한다(믿는 GitHub 토큰 소유자, 서버 설정 `[remote_stacks] owners`, 서명한 승인으로 더한 소유자).
- 배포 폴더는 서버가 `<deploy_root>/<스택 이름>` 으로 정한다. 첫 배포는 그 폴더가 없거나 비어 있을 때만 된다.
- 배포 절차는 정해진 `compose` 하나다: 저장소의 compose 파일을 빌드해 올리고, 컨테이너가 준비될 때까지 기다린다.
- 추가된 스택은 `enforce` 로 시작한다. 서명한 커밋만 배포된다는 조건은 다른 스택과 같다.

### 6.1 `POST /session` — 로그인

Bearer 토큰 없이 부른다. 코드는 계정에 OTP 가 켜져 있을 때만 묻는다(`otp_required`). OTP 가 필요함께 켜지 않은 계정은 아래처럼 OTP 를 켜는 세션만 받는다.

```json
{"username": "아이디", "password": "비밀번호", "otp": "123456"}
```

| 코드 | 본문 | 앱이 할 일 |
|---|---|---|
| 200 | `{"status": "ok", "session": "sgs_…", "expires_in": 600, "account": "alice", "role": "admin", "can": {"signer": true, "redeploy": true, "stacks": true, "accounts": true}, "otp_setup_required": false}` | 세션을 **메모리에만** 둔다(저장하지 않는다). 10분 뒤 만료. `role` 은 `viewer`·`deployer`·`admin`, `can` 은 그 역할로 되는 일이다. 앱은 버튼을 미리 숨기지 않고, 로그인한 뒤 `can` 을 보고 안 되는 일이면 요청을 보내지 않고 "권한이 없습니다."로 알린다(`can` 이 없으면 전부 되는 것으로 본다). 판단은 항상 서버가 한다 |
| 401 | `otp_required` | OTP 입력 칸을 띄워 다시 보낸다. 처음에는 `otp` 없이 보내도 된다 |
| 401 | `otp_invalid` / `invalid_credentials` | 5절과 같다 |
| 429, 404 | 5절과 같다 | |

OTP 필수인 서버에서, 그리고 서버 설정과 상관없이 `admin` 계정이면(v0.13), OTP 가 없는 계정도 로그인은 된다. 그때 200 본문에 `"otp_setup_required": true` 가 붙고(그 밖에는 `false`), 그 세션은 자기 OTP 켜기·비밀번호 바꾸기·`GET /manage/me` 만 된다(6.14). 스택 요청과 나머지 관리는 `403 otp_setup_required` 다. 앱은 관리 화면이면 내 계정의 OTP 켜기로 이끌고, 스택 요청 창이면 세션을 끝내고 OTP 를 켜라고 알린다. OTP 를 켠 뒤에는 코드를 넣어 다시 로그인한다(그 전의 세션은 그대로 OTP 없는 세션이다). v0.12 이전 서버는 이 경우 `403 otp_setup_required` 로 거절했다.

로그인하면 서버가 저장소 목록을 새로 받아 온다(몇 초). `POST /session/end` (`Authorization: Bearer sgs_…`) 로 세션을 바로 끝낼 수 있다. 창을 닫을 때 부른다.

세션은 스택 요청(6.3~6.12, 6.15)과 관리(6.14)에 쓴다. 항상 `Authorization: Bearer sgs_…` 헤더로 보낸다. 조회에는 지금처럼 조회 토큰(`sgt_…`)을 쓴다.

**이미 등록한 기기는 로그인 요청에 자기 조회 토큰을 같이 보낸다**(`Authorization: Bearer sgt_…`). 서버는 그 계정으로 등록한 기기의 유효한 조회 토큰이 붙은 로그인을 계정 단위 시도 제한(10분에 20번)에서 뺀다. 남이 틀린 비밀번호를 계속 보내 계정을 잠가도 등록된 기기에서는 로그인된다. 주소 단위 제한은 그대로다.

스택 요청은 세션 계정의 역할을 본다(v0.10). `POST /stacks`·`/stacks/remove`·`/stacks/rollback` 은 `admin`, `/stacks/redeploy`·`/stacks/pause`·`/stacks/resume`·`/deploys/approve`·`/stacks/accept-history` 는 `deployer` 이상이고, 부족하면 `403 forbidden` 이다. 저장소 범위를 정한 계정은 범위 밖 스택에도 `403 forbidden` 이다. OTP 가 필요한 계정(`admin`, 또는 OTP 필수인 서버의 모든 계정)이 OTP 없이 받은 세션이면 `403 otp_setup_required` 다. 그 밖의 계정은 OTP 를 켰을 때만 코드를 확인한다.

### 6.2 `GET /repos` — 저장소·브랜치 목록

조회 토큰(`sgt_…`)으로 부른다. admin 계정의 토큰과 계정이 적혀 있지 않은 토큰(`token.sh` 로 낸 것 등, 3.1)만 받는다(v0.13, 아니면 `403 forbidden`). 예: [examples/repos.json](examples/repos.json)

```json
{
  "fetched_at": "2026-12-19T10:13:26Z",
  "owner": "octocat",
  "error": null,
  "repos": [
    {"name": "wiki", "full_name": "octocat/wiki", "private": false,
     "default_branch": "main", "pushed_at": "2026-11-27T03:21:10Z", "description": null,
     "branches": ["main"],
     "stacks": [{"name": "wiki", "branch": "main"}]},
    {"name": "signet", "full_name": "octocat/signet", "private": true,
     "default_branch": "main", "pushed_at": "2026-12-19T09:40:02Z", "description": null,
     "branches": null, "stacks": []}
  ]
}
```

| 필드 | 설명 |
|---|---|
| `fetched_at` | 목록을 받아 온 시각. 로그인 직후에는 **이 값이 로그인 시각보다 뒤가 될 때까지** 1초 간격으로 다시 조회한다(최대 15초). 그래도 안 바뀌면 있는 목록을 그대로 쓴다 |
| `error` | `null` / `unavailable`(GitHub 조회 실패) / `not_ready`(아직 한 번도 받아 온 적 없음) |
| `repos[]` | 최근 push 순. 보관(archived)된 저장소는 빠진다 |
| `repos[].branches` | 기본 브랜치가 맨 앞. **`null` 이면 서버 토큰에 그 저장소의 브랜치를 읽을 권한이 없는 것** → `default_branch` 를 기본값으로 채우고 직접 입력도 받는다 |
| `repos[].stacks` | 이 저장소로 이미 등록된 스택. 같은 저장소·브랜치는 다시 등록할 수 없으니 고른 브랜치가 여기 있으면 등록 버튼을 막는다 |

### 6.3 `POST /stacks` — 등록

`Authorization: Bearer sgs_…` (세션).

```json
{"name": "myapp", "repo": "octocat/myapp", "branch": "main", "approval": {"payload": "…", "signature": "…"}}
```

| 필드 | 설명 |
|---|---|
| `approval` | (0.16) 6.14 의 서명한 승인. `action` 은 `stack_add`, `target` 은 `<name>:<repo>:<branch>` 이다(보낸 값 그대로. `branch` 를 생략했으면 `main`). 없거나 형식이 아니면 `400 signature_required`, 서명이나 대상이 맞지 않으면 `stack_rejected` 이벤트가 온다 |
| `name` | 스택 이름. 영문 소문자·숫자·`-`, 1~32자, 첫 글자는 영문·숫자. 배포 폴더 이름이 된다. 앱은 저장소 이름을 소문자로 바꾸고 허용되지 않는 글자를 `-` 로 바꿔 기본값으로 채운다. 같은 저장소의 두 번째 브랜치는 `<저장소>-<브랜치>` |
| `repo` | `repos[].full_name` 그대로 |
| `branch` | 고른 브랜치. 생략하면 `main` |

### 6.4 `POST /stacks/remove` — 제외

`Authorization: Bearer sgs_…` (세션).

```json
{"name": "myapp", "cleanup": "containers", "approval": {"payload": "…", "signature": "…"}}
```

| 필드 | 설명 |
|---|---|
| `cleanup` | (0.16) 제외하면서 정리할 것. `none`(기본): 자동 배포만 멈춘다. `containers`: 그 스택의 컨테이너와 네트워크를 내린다. `all`: 컨테이너를 내리고 배포 폴더를 통째로 지운다. 다른 값은 `400 bad_request` |
| `approval` | (0.16) 6.14 의 서명한 승인. `action` 은 `stack_remove`, `target` 은 `<name>:<cleanup>` 이다(`cleanup` 을 생략했으면 `none`). 무엇을 정리할지도 서명에 들어간다. 없거나 형식이 아니면 `400 signature_required` |

설정에서 빼서 감시와 배포를 멈춘다. GitHub 저장소와 이름 붙은 볼륨은 그대로다. 제외할 수 있는 것은 원격으로 추가한 스택뿐이다(서버가 `[remote_stacks] manage_all = true` 면 전부, 6.8).

- `none`·`containers` 로 제외한 스택은 같은 `name`·`repo`·`branch` 로 다시 등록하면 복구된다. `containers` 였으면 복구할 때 같은 배포본을 한 번 더 배포해 컨테이너를 올린다.
- `all` 로 제외해 정리가 끝난 스택은 서버에 남는 것이 없다. 그 이름으로 다른 저장소를 등록할 수 있다. `.env` 와 폴더 안의 데이터도 지워지고 되돌릴 수 없다.
- 정리는 배포 프로세스가 다음 주기(30초 안)에 한다. `stack_removed` 뒤에 `stack_cleaned`(warning) 나 `stack_cleanup_failed`(critical) 이벤트가 온다. 실패하면 다시 하지 않는다(서버에서 `signet remove-stack <이름> --down` 또는 `--purge`). 정리가 끝나기 전에 같은 이름으로 등록하면 `stack_rejected` 다.
- 제외하면 그 스택에 처리 전으로 남아 있던 재배포·되돌리기 요청, 배포 승인, 이력 이어 받기 승인을 버린다(0.16). 일시정지는 남는다.

### 6.5 등록·제외의 응답

| 코드 | 본문 | 앱이 할 일 |
|---|---|---|
| 202 | `{"status": "accepted", "action": "stack_add" 또는 "stack_remove", "name": "myapp"}` | **접수일 뿐이다.** 결과는 이벤트로 온다 |
| 401 | `{"error": "session_required"}` | 세션이 없거나 만료됨, 또는 그 계정이 지워짐 → 다시 로그인 |
| 403 | `{"error": "forbidden"}` | 그 계정의 역할로는 할 수 없는 일(6.1 끝), 또는 그 계정의 저장소 범위 밖 스택. 스택 추가·제외·되돌리기는 `admin`, 재배포·일시정지·재개·승인·이력 이어 받기는 `deployer` 이상. `POST /signers` 도 `viewer` 계정이면 이 응답이다 |
| 403 | `{"error": "otp_setup_required"}` | OTP 가 필요한 계정이 OTP 없이 받은 세션(6.1). OTP 를 켜고 코드를 넣어 다시 로그인한다 |
| 400 | `invalid_name` / `invalid_repo` / `invalid_branch` / `invalid_commit` / `bad_request` | 입력 확인. `invalid_commit` 은 `commit` 이 40자 16진수가 아닐 때(6.11·6.12) |
| 400 | `{"error": "signature_required"}` | 서명한 승인이 없거나 형식이 아니다(등록·제외는 0.16 부터, 이력 이어 받기 6.15) |
| 404, 500 | 5절과 같다 | |

202 뒤 몇 초 안에 서버가 요청을 다시 검사하고 이벤트 하나를 낸다. 앱은 `GET /events` 로 받는다. 예: [examples/events-stack.json](examples/events-stack.json)

| 이벤트 | severity | 뜻 |
|---|---|---|
| `stack_added` | critical | 추가됨. `stack`, `repo`, `deploy_key`(공개 키) 필드. 제목이 `<이름> 스택 복구` 면 제외했던 것을 되살린 것 |
| `stack_removed` | critical | 제외됨. `stack`, `repo`, `cleanup`(0.16) 필드 |
| `stack_cleaned` | warning | (0.16) 제외하면서 맡긴 정리가 끝남. `detail` 에 내린 컨테이너 수와 지운 폴더. `stack`, `repo`, `cleanup` 필드 |
| `stack_cleanup_failed` | critical | (0.16) 정리하지 못함. `detail` 에 사유. 컨테이너는 내렸지만 폴더를 지우지 못한 경우도 이 이벤트다 |
| `stack_rejected` | warning | 거부됨. `detail` 에 사유 — `bob 소유자의 저장소는 추가할 수 없습니다. 허용된 소유자는 octocat입니다.`, `myapp 스택이 이미 있습니다.`, `같은 저장소와 브랜치가 shop 스택으로 이미 등록돼 있습니다.`, `이 서버는 원격 스택 추가가 꺼져 있습니다.` 등 |

### 6.6 등록한 뒤 — 배포 키

서버는 저장소를 읽을 **읽기 전용 배포 키**를 만든다. 사용자가 그 공개 키를 GitHub 에 등록해야 서버가 저장소를 볼 수 있다.

1. `stack_added` 이벤트의 `deploy_key`, 또는 `/status` 의 `stacks[].deploy_key` 에서 공개 키를 얻는다.
2. 사용자에게 보여 주고(복사 버튼), `https://github.com/<repo>/settings/keys/new` 를 여는 버튼을 둔다. **Allow write access 는 체크하지 않는다**고 안내한다.
3. 등록 전에는 그 스택의 `state` 가 `waiting_repo` 다. 서버가 저장소를 읽으면(1분 이내) `github_tip` 이 채워지고 `deploy_key` 는 `null` 이 된다.
4. 마지막 커밋이 등록된 키로 서명돼 있으면 바로 첫 배포가 시작된다(`deploy_started`). 서명이 없으면 `deploy_rejected`.

같은 저장소의 다른 브랜치를 이미 스택으로 쓰고 있으면 키가 이미 등록돼 있으므로 이 단계가 필요 없다(`deploy_key` 가 곧 `null` 이 된다).

### 6.7 저장소의 `signet.config.toml` — 배포 단계

**저장소 최상위의 `signet.config.toml`** 에는 서버의 정해진 절차(빌드 → 올리기 → 준비 대기) 사이에 끼울 단계를 적는다. 없어도 된다. 없으면 compose 파일을 그대로 빌드해 올린다. 서명한 커밋에 든 값만 적용된다. 원격으로 추가한 스택뿐 아니라 정해진 절차를 쓰는 모든 스택이 같은 파일을 쓴다.

서버가 저장소에서 읽는 설정은 `[deploy]` 와 `[branch.<브랜치>.deploy]` 가 전부다. 다른 표는 읽지 않고 넘어간다.

```toml
[deploy]
before = [ { service = "api", run = "node dist/migrate.js", name = "마이그레이션" } ]
after  = [ { service = "api", run = "node dist/warm.js" } ]
optional = ["mailer"]       # 끝나도 되는 서비스. 준비 대기에서 뺀다
wait_timeout = 180          # 준비 대기 한도(초, 30~900)
```

- `before`: 컨테이너를 바꾸기 전에, 새 이미지로 한 번 실행한다(`docker compose run --rm`). DB 마이그레이션 자리.
- `after`: 올라온 컨테이너 안에서 실행한다(`docker compose exec`).
- 둘 다 **그 스택의 컨테이너 안에서만** 돈다. 서버에서 직접 실행되는 명령은 적을 수 없다. `run` 은 셸을 거치지 않는다(셸이 필요하면 `["sh", "-c", "…"]`).
- 단계 하나가 실패하면 거기서 멈추고 `배포 실패`. 배포 기록의 단계 이름은 `배포 전: <name>`, `배포 후: <name>`.
- 서버에 전용 배포 스크립트가 있는 스택은 `[deploy]` 를 쓰지 않는다(기록에 그렇게 남는다).
- 브랜치마다 다르면 `[branch.<브랜치>.deploy]` 에 그 항목만 다시 적는다. 예: `dev` 에서는 배포 후 단계를 빼려면 `[branch.dev.deploy]` 아래 `after = []`.

**컨테이너 확인(헬스체크)** 도 저장소가 정한다. compose 파일이나 Dockerfile 의 `healthcheck` 에 적는다. 정해진 절차는 `docker compose up -d --wait` 로 올린다. 모든 컨테이너가 실행되고, `healthcheck` 가 있는 서비스는 `healthy` 가 될 때까지 최대 180초 기다린다. 안 되면 `배포 실패`(`컨테이너 교체·확인`). 실행하고 끝나는 컨테이너가 compose 에 있으면 "준비 안 됨"으로 판정되므로 `[deploy] optional` 에 적는다.

**주소(도메인)는 서버가 열지 않는다.** 도메인·인증서·경로 규칙은 그 서버의 리버스 프록시 설정에 서버 관리자가 직접 적는다. signet 은 프록시 설정을 읽지도 쓰지도 않고, 배포 뒤에 주소를 확인하지도 않는다. 배포의 성공·실패는 컨테이너의 헬스체크만으로 판정한다. `/status` 의 `stacks[].url` 은 서버 설정(`[stacks.<이름>] url`)에 적은 표시용 주소이고, 적지 않았으면 `null` 이다. `stacks[].hosts` 는 항상 빈 배열이다(예전 앱을 위해 남겨 둔다).

### 6.8 규칙

- 원격 추가 스택은 기본 최대 16개다(서버 설정 `[limits] remote_stacks`).
- 스택 내용 수정은 없다. 제외한 뒤 다른 이름으로 다시 등록한다.
- `.env` 나 서버 전용 compose override 가 필요한 프로젝트는 그 파일을 서버의 배포 폴더에 먼저 만들어 둔다. 첫 배포는 빈 폴더에만 하지만, 이 파일들만 있는 폴더는 빈 폴더로 본다.
- 도메인은 등록으로 열리지 않는다. 서버의 리버스 프록시에 직접 적는다(6.7).
- 스택을 제외해도 프록시의 블록은 그대로다. 필요하면 서버에서 직접 지운다.
- 제외할 수 있는 것은 원격으로 추가한 스택뿐이다. 서버 설정에 적은 스택을 제외하려 하면 `stack_rejected` 이벤트가 난다(서버가 `[remote_stacks] manage_all = true` 면 전부 된다).
- 원격으로 추가한 스택은 허용 목록 없이 시작한다. 허용은 서버에서만 한다(`sudo signet allow`, 0.16.2). 배포 폴더 밖의 경로 마운트·`privileged`·`cap_add` 등이 있으면 `배포 실패`(`정책 검사`).
- 세션은 저장하지 않는다. 비밀번호·OTP 는 로그인 요청을 보낸 뒤 바로 지운다.

### 6.9 `POST /stacks/redeploy` — 재배포 요청

`Authorization: Bearer sgs_…` (세션).

```json
{"name": "myapp"}
```

실패했거나 건너뛴 **마지막 커밋**을 한 번 더 시도하게 한다. `.env` 를 채운 뒤, DNS 레코드를 추가한 뒤, CI 를 다시 돌린 뒤에 쓴다. 응답은 6.5 와 같다(202 접수).

- 서명·이력·CI 확인은 처음과 똑같이 다시 한다. 서명이 없어 거부된 커밋은 다시 시도하지 않는다.
- 접수되면 `deploy_retry` 이벤트(info)이 나고, 30초 안에 `deploy_started` 가 이어진다. 마지막 커밋이 이미 배포돼 있거나 실패 상태가 아니면 아무 일도 일어나지 않는다.
- 다른 커밋으로 되돌리는 기능이 아니다.

### 6.10 `POST /stacks/pause`, `POST /stacks/resume` — 일시정지와 재개

`Authorization: Bearer sgs_…` (세션). `deployer` 이상의 계정이 부른다.

```json
{"name": "shop", "reason": "DB 점검"}
```

`reason` 은 선택이고 200자까지다(`resume` 에는 없다). 응답은 6.5절과 같다(`202 {"status": "accepted"}`). 결과는 이벤트 `stack_paused`·`stack_resumed`(warning) 또는 `stack_rejected` 로 온다. 멈춘 스택은 `/status` 에서 `state: "paused"`, `paused: {"by", "at", "reason"}` 이다. 멈춘 동안에도 `github_tip`·`signature`·`ci` 는 계속 갱신된다.

### 6.11 `POST /deploys/approve` — 배포 승인

서버 설정에서 `approval = "required"`(모든 배포)나 `"merges"`(v0.15, GitHub 병합으로 받은 배포만)로 둔 스택만 해당한다. `Authorization: Bearer sgs_…` (세션).

```json
{"name": "shop", "commit": "…40자", "action": "approve"}
```

- `action` 은 `approve` 또는 `reject`. `commit` 은 `/status` 의 `stacks[].approval.commit` 을 그대로 보낸다. 마지막 커밋이 그 사이에 바뀌었으면 거부된다.
- 승인할 수 있는 계정: `stacks[].approval.approvers` 에 있는 계정(`deployer` 이상), 그 값이 null 이면 `admin`. API 서버는 `deployer` 이상인지만 보고(아니면 403), 나머지는 root 프로세스가 본다.
- 응답은 `202 {"status": "accepted"}`. 결과는 이벤트로 온다: `deploy_approved`(info), `deploy_approval_declined`(warning), 받아들이지 않은 요청은 `approval_rejected`(warning).
- 승인 뒤의 배포는 평소와 같은 이벤트를 낸다. 배포 기록에 `approved_by`, `approved_via`(`session`·`web`·`server`)가 실린다.
- 승인을 기다리는 스택: `state: "waiting_approval"`, `approval: {"required": true, "scope", "state": "pending", "commit", "since", "by": null, "approvers"}`. 이벤트 `deploy_approval_pending`(warning)이 커밋마다 한 번 나온다. 승인을 받지 않는 스택의 `approval` 은 null 이다.
- `scope`(v0.15): `all`(`approval = "required"`) 또는 `merges`. `required` 는 지금 마지막 커밋을 올리려면 승인이 필요한지다. `merges` 스택에서는 마지막 커밋의 `signature.via` 가 `merge` 일 때만 true 이고, 직접 서명한 커밋이면 false 라서 승인 없이 배포된다. 옛 서버는 `scope` 를 보내지 않는다(`all` 로 본다).
- 시간 안에 승인이 없거나 거부되면 `result: "skipped"`, `failed_step: "승인"` 이다. 6.9 의 재배포 요청으로 다시 열 수 있다.

### 6.12 `POST /stacks/rollback` — 이전 배포본으로 되돌리기

`/status` 의 `remote_rollback` 이 true 인 서버만 받는다(아니면 404). `Authorization: Bearer sgs_…` (`admin` 계정의 세션).

```json
{"name": "shop", "commit": "…40자"}
```

- `commit` 은 `stacks[].rollback_to[]`(`{"commit", "subject", "finished_at"}`, 최근 것부터) 중 하나여야 한다. 그 스택에서 성공한 적이 있는 최근 배포본이다.
- 서버는 그 커밋의 서명을 다시 확인한 뒤 배포하고, 그 스택을 일시정지한다(6.10). 재개하면 마지막 커밋으로 돌아간다.
- 이벤트: `deploy_rollback`(critical) 뒤에 평소의 `deploy_started`·`deploy_succeeded`. 요청을 받을 때 걸리면(없는 스택, 원격 되돌리기 꺼짐, 커밋 형식 오류, 되돌릴 수 있는 배포본이 아님) `stack_rejected`(warning)이고, 배포 프로세스가 실행할 때 걸리면(이미 그 배포본임, 서명이 이제 유효하지 않음 등) `rollback_rejected`(warning)다. 배포 기록에 `rollback: true`, `rollback_by`.

### 6.13 기본 웹 화면의 경로

서버가 `[ops] web = true` 일 때만 있다. 앱은 쓰지 않는다. 웹 화면은 보기만 한다(v0.12): 브라우저가 보내는 요청은 로그인과 로그아웃뿐이고, 웹 세션으로 온 그 밖의 `POST` 는 `401 session_required` 다.

- `GET /ops/ui/`, `/ops/ui/app.js`, `/ops/ui/app.css` — 정적 파일. 그 밖의 경로는 404.
- `POST /web/login` `{"username", "password", "otp"?, "remember"?}` → `200 {"status": "ok"}` 와 세션 쿠키(`__Secure-signet_web`, `HttpOnly`·`Secure`·`SameSite=Strict`·`Path=/ops`). 본문에 세션 값은 없다. 오류는 6.1절과 같다. OTP 코드를 넣은 로그인에 `"remember": true` 가 있으면 30일짜리 쿠키 `__Secure-signet_dev` 를 같이 준다. 이 쿠키가 있는 브라우저는 그 계정의 웹 로그인에서 OTP 코드를 묻지 않는다(비밀번호는 묻는다). 그렇게 들어온 로그인에는 새 쿠키를 주지 않는다(0.15.13). 계정의 비밀번호나 OTP 가 바뀌면 못 쓴다. `/session`·`/signers` 에는 쓸 수 없다.
- `POST /web/logout` → 쿠키를 지운다.
- `GET /web/me` → `{"account", "role", "otp", "otp_required", "otp_set", "repos"}`, 세션이 없으면 401.
- 웹 세션으로 읽는 것: `/status`, `/deploys`, `/deploys/{id}`, `/events`, `/signers`. `/repos` 는 주지 않는다.
- `Cookie` 로 온 `POST` 는 `X-Signet-Web: 1` 과 `Content-Type: application/json` 이 있어야 하고, `Origin` 이 있으면 `Host` 와 같아야 한다.

### 6.14 관리 — `/manage/*` (v0.12)

앱이 관리 세션(6.1절의 `Authorization: Bearer sgs_…`)으로 쓴다. 웹 세션으로는 받지 않는다. 세션이 없으면 `401 session_required`.

읽기:

- `GET /manage/me` → `{"account", "role", "otp", "otp_required", "otp_set", "repos", "can": {"redeploy", "stacks", "accounts"}, "remote_admin", "rollback", "server_id"}`. `otp` 는 이 세션이 OTP 로 로그인한 것인지, `otp_set` 은 계정에 OTP 가 켜져 있는지다. `server_id` 는 승인에 서명할 때 쓴다.
- `GET /manage/accounts`(admin) → `{"accounts": [{"name", "role", "otp", "repos", "created_at", "me"}], "max"}`
- `GET /manage/settings`(admin) → `{"signer_approval": true, "require_otp": true|false}`. `signer_approval` 은 v0.13 부터 항상 `true` 다(끌 수 없다).
- 이 둘은 `admin` 이 아니거나 서버가 `[ops] remote_admin = false` 면 `403 forbidden` 이다.
- 대기 중인 서명 키는 `GET /signers` 의 `pending[]`, GitHub 토큰 상태는 `/status` 의 `github` 에 있다(조회 토큰으로 읽는다).

쓰기는 아래에 따로 적은 것 말고는 `202 {"status": "accepted", "op"}` 로 접수하고 결과는 이벤트로 온다(거부는 `admin_rejected`, `detail` 에 사유, `account` 에 요청한 계정. 요청한 본인에게는 역할과 상관없이 온다). root 프로세스가 계정·역할을 다시 본다.

- `POST /manage/password` `{"current", "new"}` — 자기 비밀번호. 역할과 무관하다. `403 invalid_credentials`(틀린 시도는 로그인과 같이 세고, 쌓이면 `429 rate_limited`), `400 weak_password`(10자 미만 또는 200자 초과). root 프로세스가 현재 비밀번호를 다시 확인한다(0.15.9). `POST /manage/otp` 의 `confirm` 도 같다. `begin` 뒤에 비밀번호가 바뀌었으면 `confirm` 은 `400 bad_request` 다(0.15.10). `begin` 부터 다시 한다.
- `POST /manage/otp` — 자기 OTP 켜기. 역할과 무관하다. `{"op": "begin", "current"}` → `200 {"secret", "uri", "qr"}`(`qr` 은 0/1 문자열의 줄들. 키는 10분 동안 API 서버의 메모리에만 있다). `{"op": "confirm", "code"}` → `202`. 코드가 틀리면 `400 otp_invalid`. 이미 켠 계정이 새것으로 바꾸는 `begin` 은 OTP 로 로그인한 세션에서만(`403 otp_setup_required`). 켠 뒤에는 다시 로그인해야 OTP 를 확인한 세션이 된다.
- 아래는 `admin` 만(`403 forbidden`). 서버가 `[ops] remote_admin = false` 면 `404`.
  - `POST /manage/accounts` `{"op": "add"|"role"|"passwd"|"clear_otp"|"remove"|"repos", "name", "password"?, "pw"?, "role"?, "repos"?, "approval"?}`. 자기 계정의 `role`·`remove`·`passwd`·`clear_otp` 는 `400 self`(v0.13, 자기 비밀번호는 `/manage/password`). `repos` 는 `["소유자/저장소", …]` 또는 `null`(전부). 형식 오류는 `400 bad_request`(`op` 없음), `400 invalid_name`(모르는 `op` 이나 이름), `400 invalid_role`, `400 invalid_repo`, `400 weak_password` 다.
  - v0.13 부터 **`approval` 필요**: `add`(`role` 도 꼭 보낸다), `role` 을 `admin` 으로, 다른 admin 이나 어느 스택의 `approvers` 에 든 계정의 `passwd`·`clear_otp`.
  - 서명이 비밀번호에 묶이는 `add`·`passwd` 는 앱이 비밀번호를 scrypt 로 계산해 `pw` 로 보낸다: `{"salt": "<16진 32~128자>", "hash": "<16진 64자>", "n": 16384|32768|65536, "r": 8, "p": 1}`. 계산: 비밀번호를 NFC 로 정규화한 UTF-8, 소금은 16진 글자의 바이트가 아니라 16진을 푼 바이트, 결과 32바이트. 비밀번호는 10자 이상이어야 한다. `pw` 가 형식에 맞으면 API 서버는 그것을 그대로 싣고, 아니면 `password` 로 계산한다(서명 없이 되는 경우).
  - `POST /manage/github` `{"op": "token", "token"}` 또는 `{"op": "owner_add"|"owner_remove", "owner"}`. **`owner_add` 는 `approval` 필요.** 토큰 형식이 아니면 `400 invalid_token`, 소유자 이름이 아니면 `400 invalid_name`.
  - `POST /manage/settings` `{"key": "require_otp", "value": true|false}`. **`value: false` 는 `approval` 필요.** `signer_approval` 은 `true` 면 `200 {"status": "ok"}`(바뀌는 것 없음), `false` 면 `400 fixed`(v0.13).
  - `POST /manage/signers/approve` `{"action": "approve"|"reject", "fingerprint"}`. **`approve` 는 `approval` 필요.**
  - `POST /manage/signers/remove` `{"name", "fingerprint"?}`. `fingerprint`(0.15.7)는 뺄 키의 지문이다. 이름이 같은 키가 둘일 수 있으니 보낸다. 지문의 키가 그 이름이 아니면 `admin_rejected` 다. 없으면 이름으로 고르고, 그 이름의 키가 둘 이상이면 아무것도 빼지 않고 `admin_rejected` 다. 형식이 틀리면 `400 bad_request`. 옛 서버는 `fingerprint` 를 보지 않는다
- OTP 필수인 서버에서, 그리고 `admin` 계정은 늘(v0.13), OTP 없이 로그인한 세션은 `/manage/otp`·`/manage/password`·`GET /manage/me` 만 되고 나머지는 `403 otp_setup_required` 다. 그런 계정의 `POST /session` 은 이 세션을 주며 응답에 `"otp_setup_required": true` 를 붙인다(6.1). 앱은 그때 내 계정 탭만 열어 OTP 를 켜게 한다.

**서명한 승인(`approval`)**: 믿는 범위를 넓히거나 무언가를 발급하는 일에 붙인다. 계정과 OTP 만으로는 되지 않는다.

```json
"approval": {"payload": "signet-approve v1\nserver: <server_id>\naction: <action>\ntarget: <target>\nnonce: <16바이트 hex>\nexpires: 2026-12-21T02:10:00Z\n",
             "signature": "-----BEGIN SSH SIGNATURE-----\n…\n-----END SSH SIGNATURE-----\n"}
```

| 요청 | `action` | `target` |
|---|---|---|
| 서명 키 승인 | `signer_approve` | 그 키의 지문(`SHA256:…`) |
| 저장소 소유자 추가 | `owner_add` | 소유자 이름(요청의 `owner` 와 글자까지 같게) |
| 설정 끄기 | `setting_off` | `require_otp` |
| 계정 만들기 (v0.13) | `account_add` | `<이름>:<역할>:<pw.hash 앞 16자>` |
| `admin` 으로 올리기 (v0.13) | `account_admin` | 그 계정 이름 |
| 다른 admin·승인자의 비밀번호 바꾸기 (v0.13) | `account_reset` | `passwd:<이름>:<pw.hash 앞 16자>` |
| 다른 admin·승인자의 OTP 지우기 (v0.13) | `account_reset` | `clear_otp:<이름>` |
| 이미 허용된 키로 토큰 다시 받기 (v0.13, 5절) | `token_renew` | 그 키의 지문. **그 키로** 서명한다 |
| 이력 이어 받기 (v0.14, 6.15) | `history_accept` | `<스택>:<커밋 40자>` |
| 스택 등록 (0.16, 6.3) | `stack_add` | `<스택>:<소유자/저장소>:<브랜치>` |
| 스택 제외 (0.16, 6.4) | `stack_remove` | `<스택>:<정리할 것>` (`none`·`containers`·`all`) |

- `payload` 는 위 여섯 줄 그대로다(줄마다 `\n`, 마지막 줄 뒤에도). `server` 는 서버 식별자 `server_id` 다. 어디서 받아도 같은 값이다: `/manage/me`, `/status`(이력 이어 받기), `POST /signers/check`(토큰 다시 받기). `nonce` 는 앱이 만든 무작위 32자 hex, `expires` 는 지금부터 10분 안의 UTC 시각이다.
- `signature` 는 그 `payload` 바이트를 이 PC 의 서명 키로 서명한 것이다: `ssh-keygen -Y sign -f <키> -n signet-approve` 의 출력 전체. 네임스페이스는 `signet-approve` 다(`git` 으로 한 서명은 받지 않는다).
- 확인은 root 프로세스가 한다. 허용 목록에 있고 폐기하지 않은 키의 서명이어야 하고, `server`·`action`·`target` 이 요청과 같아야 하며, 기한 안이고 처음 쓰는 `nonce` 여야 한다. 어긋나면 `admin_rejected` 이벤트가 온다.
- `approval` 이 없거나 형식이 아니면 API 서버가 `400 signature_required` 로 돌려준다.
- 이 PC 의 키가 아직 허용되지 않았으면 서명해도 받아들여지지 않는다. 앱은 그때 "이 PC 의 키가 승인된 뒤에 할 수 있습니다"로 알린다.

**첫 키**: 허용된 키도 대기 중인 키도 없는 서버에서 `admin` 계정이 보낸 `POST /signers` 는 승인 없이 등록된다(응답에 `approval` 이 없다). 서버에서 `signet add-signer` 로 넣을 수도 있다. 한 번이라도 키를 폐기한 서버는 첫 키가 아니다(v0.13): 키를 모두 지운 뒤에는 서버에서 `signet add-signer` 로 넣는다.

**새 키**(v0.13): 첫 키가 아니면 새 키는 OTP 를 확인했어도, 이름이 겹치든 아니든 항상 승인을 기다린다(응답에 `"approval": "pending"`). 서버 설정 `signer_requires` 는 없어졌다.

**토큰 소유자**(v0.13): `op=token` 으로 다른 GitHub 계정의 토큰을 넣으면 그 소유자는 저장소 소유자로 믿지 않는다(`gh_token_owner_changed` 이벤트, `/status` 의 `remote_stacks.owners` 에 빠진다). 믿으려면 `owner_add`(서명 승인)로 더한다.

**OTP 필수**(v0.13): `require_otp` 는 `POST /manage/settings` 로 정한 값이고, 정한 적이 없으면 서버 설정 `[ops] web_require_otp` 를 따른다. 이 값이 켜진 서버에서는 root 프로세스도 요청이 OTP 를 확인한 세션에서 왔는지 다시 본다. `admin` 계정은 이 설정과 상관없이 항상 그렇다: OTP 를 확인하지 않은 `admin` 세션은 OTP 켜기와 자기 비밀번호만 되고(`403 otp_setup_required`), `POST /signers` 도 `403 otp_setup_required` 다. `GET /manage/me`·`/web/me` 의 `otp_required` 는 그 계정에 OTP 가 필요한지다(`admin` 이면 `true`). 서버 설정 값은 `GET /manage/settings` 의 `require_otp` 로 본다.

### 6.15 `POST /stacks/accept-history` — 이력 이어 받기 (v0.14)

`Authorization: Bearer sgs_…` (세션). `deployer` 이상의 계정이, 그 계정에 보이는 저장소의 스택에 부른다.

```json
{"name": "shop", "commit": "…40자", "approval": {"payload": "…", "signature": "…"}}
```

강제 푸시로 이력을 다시 써서 마지막 커밋이 배포본의 후속이 아니게 되면 배포가 거부된다(`result: "rejected"`, `failed_step: "이력"`). 그때 `/status` 의 `stacks[].history_blocked` 가 생긴다. 예: [examples/status-history.json](examples/status-history.json) 이 요청은 그 마지막 커밋 하나를 새 기준으로 받겠다는 승인이다.

- `commit` 은 `history_blocked.commit` 을 그대로 보낸다. 지금 마지막 커밋이 아니면 거부된다.
- `approval` 은 6.14 의 서명한 승인이다. `action` 은 `history_accept`, `target` 은 `<스택>:<커밋 40자>`. 서명은 root 프로세스가 확인하고, 스택에 `signers` 가 있으면 서명한 키가 그 안에 있어야 한다. 없거나 형식이 아니면 `400 signature_required`, `commit` 이 형식이 아니면 `400 invalid_commit`.
- 응답은 `202 {"status": "accepted", "action": "history_accept", "name"}`. 받아들이면 이벤트 `history_accept_requested`(info), 아니면 `stack_rejected`(warning)가 온다. 승인은 24시간 동안 그 커밋에만 쓰인다.
- 서명 확인은 건너뛰지 않는다. 배포 프로세스가 다음 주기에 마지막 커밋의 서명, `require_signed`, CI, 배포 승인을 평소처럼 본 뒤 배포하고, 그때 `history_accepted`(critical)를 낸다. 배포 기록에 `history_accepted_by` 가 실린다.
- 서버에서 `run.py deploy --force` 로 하던 일을 대신한다. `--force` 는 서명 확인까지 건너뛰지만, 이 요청은 그렇지 않다.

## 7. 앱 쪽 요구 사항 (사용자가 정한 것)

- 서명은 OS 의 OpenSSH 도구에 맡기고, 앱은 그 앞에서 잠금·정책·기록을 관리한다.
- **`gpg.ssh.program` 등록**: 첫 실행 때 등록할지 묻는다. 나중에 옵션에서 등록·해제할 수 있다. 등록 전 값을 저장했다가 해제 시 되돌린다. 다른 프로그램이 값을 바꿨으면 옵션에 "등록 해제됨"으로 표시한다. 사용자 전체(`git config --global`)에만 쓴다. 저장소별 설정은 앱이 건드리지 않는다.
- 잠금 해제는 터미널 명령 없이: 잠긴 상태에서 서명 요청이 오면 암호 창을 띄운다. 부팅·로그인 뒤 첫 사용 때 암호를 입력하게 된다.
- 낯선 커밋 경보(앱 쪽): `/status` 의 `github_tip` 이 앱의 서명 기록에 없으면 경고.
- 서버에 보내는 요청은 좁게 둔다. 할 수 있는 것은 자기 공개 키 등록(5절), 스택 추가·제외와 재배포 요청(6절), 일시정지·재개(6.10절), 배포 승인(6.11절), 켜 둔 서버에서의 되돌리기(6.12절), 이력 이어 받기(6.15절), 계정·GitHub 토큰·서버 설정·서명 키의 관리(6.14절)이고, 전부 계정의 역할 확인과 root 프로세스의 재검사를 거친다. 믿는 범위를 넓히는 관리는 서명한 승인이 있어야 한다(6.14). 임의 명령 실행, `.env`·스택 허용 목록(`allow.*`) 쓰기, 검사를 건너뛰는 배포는 받지 않는다.
- 그 밖의 PC 쪽 기능(자동 잠금, 서명 기록, 브랜치별 확인 등)은 PC 에서 정한다.

## 8. 미정

- 서버 응답에 서명을 붙일지 (지금은 TLS 만 믿는다)

## 9. 달라진 점

v0.4: 배포(`enforce`) 구현. `/deploys` 의 `result` 에 `succeeded`·`failed`·`rejected`·`skipped`, 기록에 `signer`·`reason`·`steps`·`manual`, `/deploys/{id}` 에 `log`. `/status` 의 `stacks[]` 에 스택별 `mode`, `last_deploy`, `deploying`, `waiting_ci`, `state` 값 추가. 이벤트 `deploy_started`·`deploy_succeeded`·`deploy_failed`·`deploy_rejected`·`deploy_skipped` 추가. 기존 필드는 그대로다.

v0.5: 스택 추가·제외(6절) — `POST /session`(로그인, 10분 세션), `GET /repos`(저장소·브랜치 목록), `POST /stacks`, `POST /stacks/remove`. 배포 확인은 저장소 compose 의 healthcheck 로 한다. `/status` 에 `remote_stacks`, `stacks[].managed`, `stacks[].deploy_key`, `state` 값 `waiting_repo`. 이벤트 `stack_added`·`stack_removed`·`stack_rejected`. 절 번호가 6→7, 7→8, 8→9 로 밀렸다.

문구(v0.4.1): 이벤트의 `title`·`detail`, 배포 기록의 `reason`·단계 이름을 짧은 표기로 통일했다. 예: `shop 배포 완료`, `shop 배포 거부` / `서명 없음 · 61b891e 커밋 제목`, `CI 실패 (ci.yml)`, `배포본(61b891e)의 후속 커밋이 아님`. 앱은 이 문자열을 그대로 표시하고, 분기는 `type`·`result`·`state` 로 한다.

v0.3: `POST /signers`(키 등록 + 토큰 발급) 추가, 이벤트 `signer_added`·`signer_token_renewed`·`signer_rejected` 추가.

v0.2 (v0.1 초안 대비):

- 기준 주소 확정: `https://example.com/ops/v1`
- `/events`: `wait`·`limit` 파라미터 추가, 처음 연결 때는 과거를 건너뜀, `id` 는 6자리 숫자 문자열
- 이벤트 종류: `commit_seen`, `deploy_observed`, `container_recovered`, `backup_ok`, `test` 추가. `security_updates` 는 없앰(`/status` 의 `host.updates` 와 `daily_summary` 로 대신). `deploy_started/succeeded/failed` 는 아직 발생하지 않음
- `/status`: `mode`, `server_version`, `stacks[].signature`(객체), `stacks[].ci`(객체), `in_sync` 추가

v0.6: 계정을 signet 에 둘 수 있다(`signet add-account`, `signet set-otp`, 또는 직접 만든 관리 화면). 그러면 5·6절의 `POST` 를 API 서버가 직접 받는다. 요청·응답 형식은 그대로다. 이벤트 `account_added`·`account_changed`·`account_removed` 추가. 요청 파일과 키 등록 이벤트의 설명에 계정 이름이 붙는다.

v0.7: OTP 는 선택이다. OTP 를 켜지 않은 계정도 로그인해서 스택을 관리할 수 있다. `otp_setup_required`(403)는 더 이상 나오지 않는다. OTP 를 켠 계정은 지금처럼 코드를 확인한다.

v0.7.1: 요청·응답 형식은 그대로다. `/status` 에 `github`(토큰 상태), 이벤트 `gh_token_rejected`·`gh_token_ok` 추가. 배포 도중 서버가 꺼진 스택은 `pending` 으로 남지 않고 `failed`(`failed_step` = `중단`)가 되어 6.9 의 재배포 요청이 받아들여진다. GitHub 에 CI 결과를 묻지 못해 건너뛴 배포의 `reason` 은 `CI 상태 확인 불가 (60분) · gh-token 확인`. 틀린 시도는 IPv6 를 `/64` 단위로 세고, 429 의 조건을 실제 값(주소당 5번)으로 바로잡았다.

v0.8: 도메인 연결을 없앴다. signet 은 리버스 프록시를 다루지 않는다. 저장소의 `signet.config.toml` 에서 읽는 것은 `[deploy]` 뿐이고, `[expose]`·`[services]`·`[hosts]`·`[edge]`·`[check]` 는 읽지 않는다. 배포 단계 `도메인 연결`·`접속 확인` 과 이벤트 `dns_missing`·`edge_setup` 은 더 이상 나오지 않는다. `/status` 의 `stacks[].url` 은 서버 설정에 적은 표시용 값이 되고 `stacks[].hosts` 는 항상 빈 배열이다. 원격으로 추가한 스택의 첫 배포는 `.env` 와 compose override 만 든 폴더에도 된다. 요청·응답 형식은 그대로다.

v0.9: 보안 보강. 요청·응답 형식은 그대로이고 아래가 더해졌다.

- **서명 키 등록**: `POST /signers` 는 지금처럼 `202` 와 조회 토큰을 돌려주지만, OTP 를 확인하지 않은 요청의 새 키는 대기 목록에 들어간다(`signer_pending`). 서버에서 승인하기 전에는 그 키의 서명도, 함께 받은 조회 토큰도 유효하지 않는다(조회는 `401`). 승인되면 `signer_added` 가 난다. 그렇게 될 요청이면 응답에 `"approval": "pending"` 이 붙는다(API 서버가 같은 규칙으로 미리 알려 주는 것이고, 판단은 root 프로세스가 한다). `GET /signers` 에 `pending[]`(`principal`, `fingerprint`, `requested_at`)이 더해졌다.
- **스택**: 제외는 원격으로 추가한 스택만(서버에 `manage_all = true` 를 적으면 전부). OTP 는 v0.7 대로 선택이다 — 켜지 않은 계정도 스택을 관리한다.
- **로그인**: `429 otp_locked`. 로그인 요청에 조회 토큰을 같이 보내면 계정 단위 제한에서 빠진다.
- **이벤트**: `signer_pending`, `signer_removed`, `token_revoked`, `login_failed`, `otp_failed`.
- **compose 에 넘기는 환경 변수**: 정해진 절차를 쓰는 스택의 compose 는 `SIGNET_COMMIT`·`SIGNET_STACK`·`DEPLOY_DIR` 을 받지 않는다(정책 검사 때와 올릴 때가 같아야 한다). 서버 스크립트는 그대로 받는다.
- **배포 단계**: `정책 검사`(정해진 절차를 쓰는 스택), 실패했을 때 `파일 되돌림`, `rollback = true` 인 스택은 `컨테이너 되돌림`. 실패한 배포의 `reason` 끝에 `이전 배포본으로 되돌림` 또는 `되돌리지 못함` 이 붙는다. 실패한 단계 이름이 `이미지 정리` 로 가려지던 문제를 고쳤다.
- **배포 기록**: `.env` 의 값은 `***` 로 가려진다. 실패했을 때의 컨테이너 로그는 기본으로 싣지 않는다(서버의 파일 경로만 나온다).
- API 서버는 `X-Forwarded-For` 를 서버가 적어 둔 프록시 주소에서 온 것만 믿는다.
- `/status` 의 `server_version` 에 `version`, `tag`, `signed` 가 더해졌다.
- 서버에서 명령으로 더하거나 뺀 스택(`signet add-stack`, `remove-stack`)도 `stack_added`·`stack_removed` 이벤트를 낸다. 이때 `ip` 는 `"local"` 이다.

v0.10: 계정 역할. 형식은 더하기만 했다.

- 계정에 역할(`viewer`·`deployer`·`admin`)이 생겼다. 역할이 부족하면 `403 {"error": "forbidden"}`: `POST /stacks`·`/stacks/remove` 는 `admin`, `/stacks/redeploy` 와 `POST /signers` 는 `deployer` 이상. 역할을 적지 않은 계정은 `admin` 이라 지금까지와 같다.
- `POST /session` 의 응답에 `account`, `role`, `can` 이 더해졌다.
- 세션을 쓸 때마다 계정과 역할을 다시 본다. 지운 계정의 세션은 바로 `session_required`, 역할을 내린 계정의 세션은 바로 `forbidden` 이다.
- 이벤트 `stack_added`·`stack_removed`·`deploy_retry`·`signer_added`·`signer_pending`·`signer_token_renewed` 에 `account`(요청한 계정, 서버에서 명령으로 한 일이면 없음)가 더해졌고 `detail` 끝에 `· 계정 alice` 가 붙는다. `account_added`·`account_changed` 에는 `role` 이 더해졌다.
- API 서버를 지난 요청도 root 프로세스가 역할을 다시 확인한다. 부족하면 `stack_rejected`·`signer_rejected` 가 난다(재배포 요청의 거부도 이제 `stack_rejected` 를 낸다).

v0.10: 계정 역할 말고 더해진 것. 기존 필드는 그대로다.

- `/status`: `server_id`(32자리 16진수, 서버마다 고정), `server_name`, `remote_stacks.owners`, `notify`(`{"ok", "last_sent_at", "since"}` 또는 null), `stacks[].group`, `stacks[].signers`(null 이면 제한 없음), `stacks[].paused`, `state` 값 `paused`, `signature.note`(서명은 유효하지만 그 스택에 허용되지 않은 서명자일 때. 이때 `status` 는 `untrusted` 이고 `principal` 은 남는다)
- `/status`: `remote_stacks.owners_added`(웹에서 더한 소유자), `remote_rollback`, `stacks[].approval`, `stacks[].rollback_to`, `state` 값 `waiting_approval`
- 배포 기록: `approved_by`·`approved_via`, `rollback`·`rollback_by` (해당할 때만 있다)
- 경로: 6.10절(일시정지·재개), 6.13절(웹 화면), 6.11절(승인), 6.12절(되돌리기), `/events` 의 `tail`
- 이벤트: `stack_paused`·`stack_resumed`(warning), `notify_failed`(warning)·`notify_ok`(info), `deploy_approval_pending`(warning)·`deploy_approved`(info)·`deploy_approval_declined`(warning)·`approval_rejected`(warning), `deploy_rollback`(critical)·`rollback_rejected`(warning)
- `GET /repos`: `[remote_stacks] owners` 에 적힌 조직의 저장소가 같이 온다

v0.10.1: 형식은 그대로다.

- `/events` 가 이벤트 번호를 숫자로 비교한다(999999 를 넘어 7자리가 되어도 순서가 맞다). 숫자가 아닌 `since` 는 처음부터 다시 준다.
- 로그인 실패를 세는 표가 가득 차도 처음 보는 주소를 `429` 로 막지 않는다. 계정 단위 제한은 있는 계정에만 걸린다.
- compose 정책 검사가 아는 항목만 받는다. 걸리면 지금처럼 `배포 실패`(`정책 검사`)다.

v0.11: 형식은 더하기만 했다.

- 웹 화면에서 대기 중인 서명 키를 승인·거부하고, 자기 OTP 를 켠다(6.13). 이벤트 `signer_declined` 추가.
- `POST /signers` 응답에 `replaces`(5절). `GET /signers` 의 `pending[]` 에 `account`·`ip`·`replaces`. 이벤트 `signer_pending` 에 `replaces: true`, `signer_added` 에 `replaced: true` 가 붙을 수 있다(같은 이름의 기존 기기는 조회가 끊긴다).
- 계정별 저장소 범위. 범위를 정한 계정(웹 세션, 그 계정으로 등록한 기기의 조회 토큰)에는 `/status` 의 `stacks`, `/deploys`, `/events`, `/repos` 가 그 저장소 것만 온다. 범위 밖 스택에 보낸 요청은 `403 forbidden` 이다.
- `admin` 이 아닌 계정에는 계정·로그인·GitHub 토큰·SSH 차단·외부 알림 이벤트가 오지 않고, 이벤트의 `ip` 가 빠진다. 계정이 적혀 있지 않은 예전 조회 토큰은 그대로 전부 받는다.
- 이벤트의 `detail` 을 사람이 읽는 문장으로 고쳤다(예: `alice 계정이 OTP 없이 요청했습니다. 지문은 SHA256:…입니다.`). `title` 은 짧은 표기 그대로다. 서버 명령과 주소를 적지 않는다. 분기는 지금처럼 `type` 으로 한다.
- `POST /signers/check` 추가(5.1). OTP 켜기 응답에 `qr`(0/1 문자열의 줄들)이 온다.
- 새 서명 키는 기본으로 전부 승인을 기다린다(`"approval": "pending"`). 서버가 `signer_requires = "otp"` 일 때만 OTP 를 확인한 요청이 바로 등록된다(v0.13 에서 이 설정은 없어졌다).
- OTP 필수인 서버(웹 설정 또는 `web_require_otp`)는 OTP 가 없는 계정의 `POST /session`·`POST /signers` 를 `403 otp_setup_required` 로 거절한다(v0.12 부터 `/session` 은 OTP 를 켜는 세션을 준다, 6.1). 앱은 OTP 설정으로 안내한다(v0.12 부터 OTP 는 앱에서 켠다, 6.14). 웹은 로그인은 받고 `/web/me`·`/web/otp`·`/web/password` 만 열어 둔다(`/web/me` 의 `otp_required`).
- `POST /web/settings` `{"key": "signer_approval"|"require_otp", "value": true|false}`(admin). 끄는 것은 OTP 로 로그인한 세션만(`403 otp_setup_required`). 이벤트 `settings_changed`. `/web/me` 의 `settings` 로 지금 값을 준다.
- `/status` 의 `github` 에 `excess`(토큰에 있는 필요 없는 권한의 이름들. 없으면 `[]`, 아직 보지 않았으면 `null`), `kind`(`fine-grained`|`classic`), `expires`(없으면 `null`), `checked_at`. 이벤트 `gh_token_excess`(warning, admin 에게만).
- 유효하지 않는 조회 토큰의 `401` 이 이유를 알려 준다: 승인을 기다리는 요청의 토큰이면 `{"error": "signer_pending"}`, 거부됐거나 버려진 요청의 토큰이면 `{"error": "signer_declined"}`(30일 동안), 그 밖에는 지금처럼 `unauthorized`. 승인 전의 PC 는 `/events` 를 받지 못하므로 앱은 대기 중에 조회의 이 값으로 거부를 안다. 다시 등록을 요청하면 `signer_pending` 으로 돌아간다. 상태 코드는 그대로 `401` 이라 옛 앱은 달라지는 것이 없다.

v0.12: **웹 화면이 보기 전용이 됐다.** 관리와 스택 요청은 앱만 한다.

- `/web/*` 의 쓰기 경로(`/web/accounts`·`/web/password`·`/web/otp`·`/web/github`·`/web/settings`·`/web/signers/*`)가 없어지고 `/manage/*` 가 생겼다(6.14). 관리 세션으로만 받는다.
- 스택 요청(`/stacks*`, `/deploys/approve`)도 웹 세션으로는 받지 않는다. 요청 파일의 `via` 는 항상 `session` 이다.
- 서명 키 승인, 소유자 추가, 설정 끄기에 서명한 승인(`approval`)이 필요하다(6.14). 없으면 `400 signature_required`.
- 허용된 키가 없는 서버의 첫 키는 `admin` 계정이 보내면 승인 없이 등록된다.
- `GET /web/me` 에서 `can`·`settings` 가 빠졌다. 웹 로그인에 `remember`(6.13).
- 이벤트 `signer_added` 에 `signed_by`(승인에 서명한 키의 이름).
- 서버 설정 이름 `web_admin` → `remote_admin`(예전 이름도 읽는다). 웹 화면을 켜지 않은 서버에서도 `/manage/*` 는 된다.
- OTP 필수인 서버에서 OTP 가 없는 계정의 `POST /session` 이 거절 대신 OTP 를 켜는 세션을 준다(`"otp_setup_required": true`, 6.1). `POST /signers` 는 그대로 `403 otp_setup_required` 다.
- `/events` 가 역할에 맞는 이벤트만 준다. `viewer`: 배포·배포 조작·스택 추가와 제외·컨테이너. `deployer`: 거기에 `signer_added`·`signer_removed`. 나머지(서명 키 승인 대기, 서버 상태, 계정·보안)는 `admin` 만. 자기 계정의 `account_changed`·`login_failed`·`otp_failed` 는 역할과 무관하게 온다. `deploy_approval_pending` 은 승인할 수 없는 계정에는 `severity` 가 `info` 로 온다. `container_unhealthy`·`container_recovered` 에 `stack` 이 붙는다. 서버가 모르는 종류는 `admin` 에게만 준다. 앱은 고칠 것이 없다(오지 않는 이벤트가 생길 뿐이다).

v0.16: 스택 등록과 제외에 서명한 승인이 붙어야 한다. 제외하면서 컨테이너와 배포 폴더를 정리할 수 있다.

- `POST /stacks`·`POST /stacks/remove` 에 `approval`(6.14, `stack_add`·`stack_remove`)이 필요하다. 없으면 `400 signature_required`. **0.15 까지의 앱은 이 두 요청을 보내지 못한다.**
- `POST /stacks/remove` 에 `cleanup`(`none`·`containers`·`all`, 6.4). 이벤트 `stack_removed` 에 `cleanup`, 새 이벤트 `stack_cleaned`·`stack_cleanup_failed`.
- 제외하면 그 스택의 처리 전 요청(재배포·되돌리기, 배포 승인, 이력 이어 받기 승인)을 버린다. 전에는 같은 이름으로 되살릴 때 적용됐다.
- `all` 로 제외해 정리가 끝난 이름은 다른 저장소로 다시 등록할 수 있다. 전에는 제외한 이름을 같은 저장소·브랜치로만 되살릴 수 있었다.
- 앱은 `/status` 의 `server_version.version` 이 0.16 이상일 때만 승인을 붙이고 `cleanup` 을 보낸다.

v0.15: GitHub 병합으로 받은 배포를 더 드러낸다. 경로와 요청 형식은 그대로다.

- 스택 설정 `approval` 에 `"merges"` 가 늘었다. GitHub 병합으로 받은 배포만 승인을 기다린다(6.11). `/status` 의 `stacks[].approval` 에 `scope`(`all`·`merges`)가 붙고, `merges` 스택의 `required` 는 마지막 커밋에 따라 바뀐다.
- `commit_seen` 이 병합으로 받은 커밋이면 `warning` 이고, PR 번호 `pr` 이 붙을 수 있다.
- 계정의 비밀번호나 OTP 가 바뀌면 그 전에 로그인한 세션(`sgs_`·`sgw_`)은 끝난다(0.15.2). 응답은 만료와 같다(`session_required`, 웹은 `unauthorized`). `/manage/password`·`/manage/otp` 로 자기 것을 바꾼 그 세션은 이어진다.
- 이벤트 `admin_rejected`·`stack_rejected`·`approval_rejected` 에 요청한 계정 `account` 가 붙는다(0.15.3). 앱은 이것과 `stack` 으로 다른 사람의 요청이 거부된 것을 가려낸다. 없으면(옛 서버) 가려내지 않는다.
- 계정을 지우면 그 계정이 보낸 승인 대기 중인 키 등록 요청도 버린다(0.15.4). 요청마다 `signer_declined` 이벤트가 나고, 그 토큰의 `401` 은 `signer_declined` 다.
- 새 커밋을 받지 못하는 스택에 `/status` 의 `stacks[].watch_error` 가 붙고, 이벤트 `watch_failed`·`watch_recovered` 가 난다(0.15.6). 받는 역할은 배포 이벤트와 같다.
- 요청이 버려진(거부, 계정 삭제) 키를 12분 안에 다른 이름이나 계정으로 다시 등록하면 root 프로세스가 받지 않는다(0.15.11). `POST /signers` 는 `202` 로 받고, 그 토큰의 `401` 은 `signer_declined`, 이벤트는 `signer_rejected` 다. 같은 이름과 계정이면 받는다.
- 이미 기다리는 키를 같은 이름과 계정으로 다시 등록하면 이벤트 `signer_pending` 이 `warning` 으로 나고 `repeated: true` 가 붙는다(0.15.13). 전에는 그때마다 `critical` 이었다. 10분에 30건을 넘으면 `requests_flood` 가 한 번 나고 그 10분 동안은 남기지 않는다.
- 이미 있는 스택에 보내는 요청(`/stacks/remove`·`redeploy`·`pause`·`resume`·`rollback`·`accept-history`, `/deploys/approve`)의 `name` 은 영문·숫자·`_`·`.`·`-` 로 64자까지 받는다(0.15.13). 서버에서 손으로 적은 이름의 스택에도 보낼 수 있다. 전에는 `400 invalid_name` 이었다. `POST /stacks` 의 `name` 은 그대로다(6.3).
- 짝 없는 대리 문자(`\ud800` 등)가 든 본문과 너무 깊게 겹쳐 읽지 못한 본문은 `400 bad_request`, 읽을 수 없는 요청 주소는 `404 not_found` 다(0.15.13). 전에는 응답 없이 연결이 끊겼다.
- `__Secure-signet_dev` 쿠키로 OTP 를 묻지 않은 웹 로그인에는 새 쿠키를 주지 않는다(0.15.13). 30일이 지나면 OTP 코드를 넣어 다시 받는다.
- `POST /manage/otp` 의 `confirm` 이, `begin` 뒤에 비밀번호가 바뀌었으면 `400 bad_request` 로 답한다(0.15.10). 전에는 `202` 로 받고 뒤에서 거부했다.
- 이벤트 `admin_rejected` 는 요청한 본인에게 역할·저장소 범위와 상관없이 온다(0.15.10). 전에는 `admin` 에게만 갔다.
- 요청 본문을 16KB 까지 받는다(0.15.10). 전에는 4KB 였다.
- 승인을 기다리는 키를 다른 이름이나 계정으로 다시 등록하면 `POST /signers` 가 `400 key_pending` 으로 답한다(0.15.8). 전에는 `202` 로 받아 기다리던 요청의 이름과 계정을 바꿨다.
- 비밀번호 기록 `pw` 의 `n` 에서 `131072` 를 뺐다(0.15.8). API 서버가 그 기록으로 로그인을 확인하지 못했다.
- API 서버는 본문의 길이가 분명하지 않은 요청(`Transfer-Encoding`, 둘 이상이거나 숫자가 아닌 `Content-Length`)에 `400` 으로 답하고 연결을 닫는다(0.15.8).
- 폐기한 키로 등록하면 `POST /signers` 가 `400 key_revoked` 로 답한다(0.15.7). 전에는 `202` 로 받고 뒤에서 버렸다. 서버 검사에서 거부된 다른 등록의 토큰도 `401 signer_declined` 를 받는다. `signer_rejected` 에 `principal`·`account` 가 붙는다.
- `POST /manage/signers/remove` 가 `fingerprint` 를 받는다(0.15.7). 이름만 보내면 그 이름의 키가 하나일 때만 뺀다. 전에는 이름이 같은 키를 모두 폐기했다.
- 저장소 범위를 정한 계정에도 `stack_added`·`stack_removed` 가 온다(0.15.7). 이벤트의 `repo` 가 범위 안일 때다.
- 이미 허용된 키를 다른 이름으로 등록하면 `POST /signers` 가 `400 key_name` 으로 답한다(0.15.6). 전에는 `202` 로 받고 뒤에서 버렸다. `POST /signers/check` 는 `key_name` 을 준다.
- 이벤트 `signer_added`(승인)·`signer_removed`·`signer_declined` 에 앱에서 그 일을 한 계정 `account` 가 붙는다(0.15.6).
- 자기 계정의 `account_changed`·`login_failed`·`otp_failed` 는 저장소 범위를 정한 계정에도 온다(0.15.6). `admin` 이 아닌 계정에 가는 이벤트는 `ip` 필드뿐 아니라 `detail` 에도 요청한 주소가 없다.
- `/status` 의 `backups.<이름>` 에 `max_age_hours` 가 붙는다(0.15.5). 계정의 `repos`(6.14)는 소문자로 저장되고 그대로 돌아오므로, `/repos` 의 `full_name` 과는 대소문자를 가리지 않고 견준다.

v0.14: 강제 푸시와 GitHub 병합을 서명 확인을 건너뛰지 않고 받는다. 있던 필드의 뜻은 그대로다.

- `POST /stacks/accept-history`(6.15)와 승인 동작 `history_accept`. `/status` 의 `stacks[].history_blocked`. 이벤트 `history_accept_requested`(`deployer` 부터), `history_accepted`(`viewer` 부터).
- 스택 설정 `accept_merges`(기본 켜짐, `false` 면 끔): GitHub 병합 버튼으로 만든 병합 커밋을, 부모 둘이 믿을 수 있는 커밋이고 서버가 `git merge-tree` 로 다시 계산한 트리가 같을 때 받는다. 그때 `signature` 에 `via: "merge"`, `merge: {"base", "head"}` 가 붙고 `commit_seen` 에 `via` 가 붙는다. 받지 못한 병합은 `signature.note` 에 이유가 실린다.

v0.13: API 서버의 경로는 그대로다. 요청 형식은 아래가 달라졌다.

- 발급은 서명으로만 한다(6.14 의 승인 표). 계정 만들기(`account_add`, `role` 필수, `pw`), `admin` 으로 올리기(`account_admin`), 남의 재설정(`account_reset` 의 target 이 `passwd:<이름>:<해시 앞 16자>`·`clear_otp:<이름>` 으로 바뀌었다), 이미 허용된 키의 토큰 다시 받기(`POST /signers` 의 `approval`, `token_renew`).
- 첫 키가 아닌 새 키는 항상 `"approval": "pending"` 이다. `signer_approval` 설정은 끌 수 없다(`400 fixed`).
- 외부 관리 화면의 계정 요청(`/var/lib/signet/accounts/requests`)이 없어졌다.
- `admin` 계정은 서버 설정과 상관없이 OTP 를 확인한 세션에서만 일한다(6.14 의 "OTP 필수"). `otp_required` 는 계정별 값이 됐다.
- 이벤트 `requests_flood`. 앱 밖 알림에는 `ip`·`fingerprint` 를 본문에 싣지 않는다(`json` 형식은 그대로).

- `/status` 의 `stacks[].host`: 저장소가 GitHub 밖에 있는 스택(서버 설정의 `host`)이면 그 호스트, 아니면 `null`(3.1). 이런 스택은 `ci.state` 가 항상 `none` 이고, 앱에서 추가할 수 없다(`/repos` 는 GitHub 저장소만 준다).
- 웹 세션(`sgw_`)이 API 서버를 다시 시작해도 이어진다(서버의 `web_keep_sessions`, 기본 켜짐). 만료와 로그아웃은 그대로다. 관리 세션(`sgs_`)은 전처럼 다시 시작하면 끝난다.
