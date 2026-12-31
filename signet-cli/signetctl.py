#!/usr/bin/env python3
"""signetctl: signet 서버를 명령줄에서 보고 다룬다. 앱을 쓸 수 없는 PC(Linux 등)를 위한 것이다.

    signetctl enroll <https://example.com/ops/v1> --name <기기 이름> [--key <.pub>] [--user <아이디>]
        이 PC 의 서명 키(공개 키)를 서버에 등록하고 조회 토큰을 받는다. 계정의 비밀번호를 묻는다.
    signetctl status | deploys [--limit N] | deploy <id> | events [--follow] | signers
        조회. 등록할 때 받은 토큰을 쓴다. --json 을 붙이면 서버의 응답을 그대로 낸다(events --follow 는 항상 텍스트로 낸다).
    signetctl pause <스택> [--reason <이유>] | resume <스택> | redeploy <스택> | approve <스택> | reject <스택>
        배포 조작. 할 때마다 계정으로 로그인한다(비밀번호, 켰으면 OTP). 세션은 명령이 끝나면 닫는다.
    signetctl git-config
        git 이 그 키로 커밋에 서명하게 하는 설정 명령을 보여 준다(직접 바꾸지는 않는다).

표준 라이브러리만 쓴다. 비밀번호와 OTP 는 물어서 받고 어디에도 적지 않는다. 명령줄 인자로는 받지 않는다.
조회 토큰은 읽기만 되는 값이고, 소유자만 읽는 설정 파일에 둔다. 요청 형식은 docs/ops-api-spec.md 를 따른다.
"""
import argparse
import base64
import calendar
import getpass
import hashlib
import http.client
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit

VERSION = "0.1.0"
TOKEN_RE = re.compile(r"^sgt_[A-Za-z0-9_-]{20,100}\Z")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}\Z")
KEY_RE = re.compile(r"^(ssh-ed25519|sk-ssh-ed25519@openssh\.com) [A-Za-z0-9+/=]{40,1000}(?: .*)?$")
LOOPBACK = ("localhost", "127.0.0.1", "::1")

STATE = {"idle": "최신", "deploying": "배포 중", "pending": "대기", "paused": "일시정지", "failed": "실패",
         "rejected": "거부", "skipped": "건너뜀", "waiting_repo": "저장소 대기", "waiting_approval": "승인 대기"}
RESULT = {"succeeded": "성공", "failed": "실패", "rejected": "거부", "skipped": "건너뜀", "observed": "감지"}
SIGNATURE = {"valid": "확인됨", "untrusted": "모르는 키", "none": "서명 없음"}
CI = {"passed": "통과", "failed": "실패", "pending": "진행 중", "none": "-", "unknown": "확인 불가"}
ERRORS = {
    "unauthorized": "조회 토큰이 유효하지 않습니다. signetctl enroll 로 다시 등록해 주세요.",
    "signer_pending": "이 기기의 서명 키가 관리자의 승인을 기다리고 있습니다. 승인된 뒤에 조회됩니다.",
    "signer_declined": "이 기기의 서명 키 등록이 거부됐습니다.",
    "invalid_credentials": "아이디나 비밀번호가 맞지 않습니다.",
    "otp_invalid": "OTP 코드가 틀렸거나 이미 쓴 코드입니다. 다음 코드가 뜬 뒤에 다시 해 주세요.",
    "otp_locked": "OTP 를 여러 번 틀려 잠겼습니다.",
    "otp_setup_required": "이 계정은 OTP 를 켜야 쓸 수 있습니다(관리 계정은 늘, 다른 계정은 OTP 필수 서버에서). "
                          "앱이나 서버의 signet set-otp 로 켜 주세요.",
    "rate_limited": "시도가 너무 많습니다. 10분쯤 뒤에 다시 해 주세요.",
    "session_required": "세션이 끝났습니다. 다시 해 주세요.",
    "forbidden": "이 계정으로는 할 수 없는 일입니다(역할이나 저장소 범위).",
    "not_found": "서버에 없는 경로입니다. 주소가 …/ops/v1 로 끝나는지, 서버에 계정이 있는지 확인해 주세요.",
    "not_ready": "서버가 아직 첫 수집 전입니다. 잠시 뒤에 다시 해 주세요.",
    "invalid_key": "서버가 받지 않는 키입니다. ssh-ed25519 나 sk-ssh-ed25519 공개 키만 됩니다.",
    "key_name": "이 키는 다른 이름으로 등록돼 있습니다. 처음 등록할 때 쓴 이름을 --name 에 적어 주세요.",
    "key_pending": "이 키는 다른 이름이나 계정으로 이미 승인을 기다리고 있습니다. 처음 보낸 이름으로 다시 하거나, 관리자에게 그 요청을 거부해 달라고 한 뒤 다시 해 주세요.",
    "key_revoked": "서버에서 폐기한 키라 다시 등록할 수 없습니다. 새 키를 만들어(ssh-keygen -t ed25519) 등록해 주세요.",
    "signature_required": "이미 등록된 키라서 그 키로 서명해야 합니다. 다시 해 주세요.",
    "invalid_name": "이름 형식이 올바르지 않습니다.",
    "invalid_commit": "커밋 값이 올바르지 않습니다.",
    "bad_request": "서버가 요청을 받지 않았습니다(형식).",
    "unavailable": "서버가 지금 요청을 받지 못합니다. 잠시 뒤에 다시 해 주세요.",
}


class Fail(Exception):
    pass


class Api(Exception):
    def __init__(self, status, error, retry_after=None):
        super().__init__(f"{status} {error}")
        self.status, self.error, self.retry_after = status, error, retry_after

    def message(self):
        text = ERRORS.get(self.error) or f"서버 응답 {self.status}" + (f" ({clean(self.error)})" if self.error else "")
        if self.retry_after and self.error in ("otp_locked", "rate_limited"):
            text += f" (약 {max(1, round(self.retry_after / 60))}분 뒤)"
        return text


# ── 설정 ─────────────────────────────────────────────────────────
def config_path():
    if os.environ.get("SIGNETCTL_CONFIG"):
        return os.environ["SIGNETCTL_CONFIG"]
    if os.name == "nt":
        # 토큰이 든 파일이라 다른 PC 로 따라가는 로밍 프로필(%APPDATA%)이 아니라 이 PC 의 폴더에 둔다.
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "signetctl", "config.json")


def legacy_config_path():
    """0.13 전의 Windows 위치(%APPDATA%). 남아 있으면 읽고, 새로 저장할 때 지운다."""
    if os.name != "nt" or os.environ.get("SIGNETCTL_CONFIG") or not os.environ.get("APPDATA"):
        return None
    return os.path.join(os.environ["APPDATA"], "signetctl", "config.json")


def load_config():
    cfg = {}
    for path in (config_path(), legacy_config_path()):
        if not path:
            continue
        try:
            with open(path, encoding="utf-8") as f:
                cfg = json.load(f)
            break
        except (OSError, ValueError):
            cfg = {}
    return cfg if isinstance(cfg, dict) else {}


def save_config(cfg):
    """토큰이 든 파일이다. 처음부터 소유자만 읽게 만들고, 다 쓴 뒤에 바꿔 놓는다."""
    path = os.path.abspath(config_path())       # 폴더 없이 이름만 적은 SIGNETCTL_CONFIG 도 받는다
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    old = legacy_config_path()
    if old and os.path.abspath(old) != os.path.abspath(path):
        try:
            os.unlink(old)          # 로밍 프로필에 남은 토큰
        except OSError:
            pass


def check_base(url):
    """기준 주소는 https://…/ops/v1 이다. 평문 http 는 이 PC 자신(테스트용 가짜 API 서버)일 때만 받는다."""
    url = url.strip().rstrip("/")
    try:
        u = urlsplit(url)
        u.port                  # 포트가 숫자가 아니면 여기서 ValueError 다
        (u.hostname or "").encode("idna")       # 이름 사이가 빈 주소(a..com)는 보낼 때 가서야 틀린다. UnicodeError 도 ValueError 다
    except ValueError:
        raise Fail("서버 주소를 읽을 수 없습니다. https://<도메인>/ops/v1 형식으로 적어 주세요.") from None
    if u.scheme not in ("https", "http") or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise Fail("서버 주소는 https://<도메인>/ops/v1 형식입니다.")
    if u.scheme == "http" and u.hostname not in LOOPBACK:
        raise Fail("https 주소만 됩니다. 토큰과 비밀번호를 평문으로 보내지 않습니다.")
    if not u.path.endswith("/ops/v1"):
        raise Fail("서버 주소는 /ops/v1 로 끝납니다 (예: https://example.com/ops/v1).")
    return url


def settings():
    """서버 주소와 조회 토큰. 환경 변수(SIGNET_SERVER, SIGNET_TOKEN)가 설정 파일보다 먼저다."""
    cfg = load_config()
    server = os.environ.get("SIGNET_SERVER") or cfg.get("server")
    token = os.environ.get("SIGNET_TOKEN")
    if not token and isinstance(server, str) and server.strip().rstrip("/") == cfg.get("server"):
        token = cfg.get("token")        # 저장한 토큰은 그것을 준 서버에만 보낸다
    if not isinstance(server, str) or not server:
        raise Fail("등록한 서버가 없습니다. 먼저  signetctl enroll <https://example.com/ops/v1> --name <기기 이름>")
    if not isinstance(token, str) or not TOKEN_RE.match(token):
        token = None
    return check_base(server), token, cfg


# ── 요청 ─────────────────────────────────────────────────────────
class NoRedirect(urllib.request.HTTPRedirectHandler):
    """다른 주소로 넘기는 응답을 따라가지 않는다. 따라가면 토큰이 든 헤더가 그 주소로 간다."""

    def redirect_request(self, *a, **k):
        return None


OPENER = urllib.request.build_opener(NoRedirect)
# 이 PC 자신(테스트용 가짜 API 서버)에게 보내는 것은 평문이다. http_proxy 가 있어도 프록시로 내보내지 않는다
LOCAL_OPENER = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))


def call(base, method, path, body=None, bearer=None, timeout=30):
    """(상태 코드, 본문 dict). 200·202 가 아니면 Api 를 던진다."""
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    if data is not None and len(data) > 16384:
        raise Fail("요청이 너무 큽니다(16KB 까지).")
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", f"signetctl/{VERSION}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if bearer:
        req.add_header("Authorization", f"Bearer {bearer}")
    try:
        with (LOCAL_OPENER if urlsplit(base).hostname in LOOPBACK else OPENER).open(req, timeout=timeout) as r:
            status, raw = r.status, r.read(4 << 20)
    except urllib.error.HTTPError as e:
        try:
            got = json.loads(e.read(65536).decode("utf-8"))
        except (ValueError, OSError, http.client.HTTPException):      # 본문이 오다 끊겨도 상태 코드는 안다
            got = {}
        finally:
            e.close()
        err = got.get("error") if isinstance(got, dict) and isinstance(got.get("error"), str) else ""
        try:
            retry = int(e.headers.get("Retry-After", ""))
        except (TypeError, ValueError):
            retry = None
        if 300 <= e.code < 400:
            raise Fail("서버가 다른 주소로 넘겼습니다. 따라가지 않습니다. 서버 주소를 확인해 주세요.") from None
        raise Api(e.code, err, retry) from None
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        raise Fail(f"서버에 닿지 못했습니다: {clean(str(getattr(e, 'reason', e)))}") from None
    try:
        got = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise Fail("서버의 응답을 읽지 못했습니다(JSON 이 아님). 서버 주소를 확인해 주세요.") from None
    if not isinstance(got, dict):
        raise Fail("서버의 응답 형식이 다릅니다.")
    return status, got


def view(path, timeout=30):
    base, token, cfg = settings()
    # 토큰을 다시 받다가 확인하지 못하고 끝났으면(cmd_enroll) 새 토큰이 따로 적혀 있다. 쓰던 것이 유효하지 않을 때 그것을 써 본다
    new = cfg.get("next")
    if os.environ.get("SIGNET_TOKEN") or not isinstance(new, dict) or not TOKEN_RE.match(str(new.get("token"))):
        new = None
    elif new.get("server") != base:
        # 다른 서버로 옮기던 중이다. 그쪽이 새 토큰을 받아 주면 그때 옮긴다. 주소를 정해 불렀으면 그 서버만 본다.
        # 하루가 지나면 그만 묻는다(닿지 않는 서버를 명령마다 기다리지 않게)
        at = new.get("at") if isinstance(new.get("at"), (int, float)) else 0
        got = None if os.environ.get("SIGNET_SERVER") or time.time() - at > 86400 else moved(new, path, timeout)
        if got is not None:
            return got
        new = None
    if not token and not new:
        raise Fail("조회 토큰이 없습니다. 먼저  signetctl enroll …  로 이 기기를 등록해 주세요.")
    refused = None
    if token:
        try:
            return call(base, "GET", path, bearer=token, timeout=timeout)[1]
        except Api as e:
            if e.status != 401 or not new:
                raise
            refused = e
    try:
        got = call(base, "GET", path, bearer=new["token"], timeout=timeout)[1]
    except Api as e:
        if refused and e.status == 401 and e.error == "unauthorized":
            raise refused from None             # 둘 다 모르는 토큰이다
        if e.status in (403, 404) and e.error:  # 토큰은 유효했다(유효하지 않으면 401 이 먼저다)
            promote(new)
        raise
    promote(new)
    return got


def promote(new):
    """따로 적어 둔 새 토큰이 유효했다. 쓰던 설정을 그것으로 바꾼다."""
    save_config({k: v for k, v in new.items() if k != "at"})


def moved(new, path, timeout):
    """다른 서버에서 다시 받은 토큰(확인하기 전에 끝난 것)을 써 본다. 유효하면 그 서버로 바꾸고 답을, 아니면 None."""
    try:
        got = call(check_base(str(new.get("server"))), "GET", path, bearer=new["token"], timeout=min(timeout, 10))[1]
    except (Api, Fail):
        return None
    promote(new)
    print(f"(등록한 서버를 {clean(new['server'])} 로 바꿨습니다.)", file=sys.stderr)
    return got


def ask(prompt):
    try:
        return input(prompt).strip()
    except EOFError:
        raise Fail("입력을 받을 수 없습니다(터미널에서 실행해 주세요).") from None


def ask_secret(prompt):
    try:
        return getpass.getpass(prompt)
    except EOFError:
        raise Fail("입력을 받을 수 없습니다(터미널에서 실행해 주세요).") from None


def with_login(send, user=None):
    """send(자격) 을 부른다. 서버가 OTP 를 달라고 하면 코드를 물어 한 번 더 보낸다. 비밀번호는 여기서만 든다."""
    user = user or ask("아이디: ")
    if not user:
        raise Fail("아이디가 필요합니다.")
    cred = {"username": user, "password": ask_secret(f"{user} 의 비밀번호: ")}
    try:
        try:
            return send(cred)
        except Api as e:
            if e.error != "otp_required":
                raise
        cred["otp"] = ask("OTP 코드: ")
        return send(cred)
    finally:
        cred.clear()


# ── 보여 주기 ────────────────────────────────────────────────────
UNSAFE = ("Cc", "Cf", "Cs", "Co", "Zl", "Zp")       # 터미널을 움직이거나 보이는 텍스트를 바꾸는 글자의 분류


def clean(text, keep_newlines=False):
    """서버에서 온 글자를 터미널에 그대로 내지 않는다. 제어 문자(색·커서 이동 포함)는 ? 로 바꾼다."""
    out = []
    for ch in str(text):
        if ch == "\n" and keep_newlines or ch == "\t":
            out.append(ch)
        elif unicodedata.category(ch) in UNSAFE:
            out.append("?")
        else:
            out.append(ch)
    return "".join(out)


def width(text):
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def table(head, rows):
    rows = [[clean(x if x is not None else "-") for x in row] for row in rows]
    cols = [max(width(str(x)) for x in col) for col in zip(head, *rows)]
    for row in [head] + rows:
        line = "  ".join(x + " " * (cols[i] - width(x)) for i, x in enumerate(row))
        print(line.rstrip())


def when(iso):
    """'2026-12-19T06:22:15Z' → 이 PC 의 시각 '12-19 15:22'."""
    try:
        t = time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return "-"
    return time.strftime("%m-%d %H:%M", time.localtime(calendar.timegm(t)))


def age(iso):
    """그 시각에서 지금까지 몇 초. 읽지 못하면 0."""
    try:
        return time.time() - calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return 0


def short(sha):
    return clean(sha[:7]) if isinstance(sha, str) and sha else "-"


def dump(obj):
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    try:
        text.encode(getattr(sys.stdout, "encoding", None) or "utf-8")
    except UnicodeEncodeError:          # 파이프로 받는 옛 코드 페이지: 글자를 잃지 않게 \\u 표기로 낸다
        text = json.dumps(obj, indent=2)
    # json 은 0x20 아래의 제어 문자만 \\u 로 적는다. 터미널을 움직이는 나머지(0x80–0x9f, 텍스트 방향을 바꾸는 글자 등)도
    # \\u 표기로 낸다. 이런 글자는 문자열 안에만 있으므로 읽는 쪽에는 같은 JSON 이다.
    print("".join(ch if ch == "\n" or unicodedata.category(ch) not in UNSAFE else _escaped(ch) for ch in text))


def _escaped(ch):
    n = ord(ch)
    if n > 0xFFFF:
        n -= 0x10000
        return f"\\u{0xD800 + (n >> 10):04x}\\u{0xDC00 + (n & 0x3FF):04x}"
    return f"\\u{n:04x}"


def signature_text(sig):
    """서명 판정 한 줄. GitHub 에서 병합한 커밋은 직접 서명한 커밋과 구별해 적는다."""
    text = SIGNATURE.get(sig.get("status"), sig.get("status") or "-")
    if sig.get("principal"):
        text += f" ({sig['principal']})"
    if sig.get("status") == "valid" and sig.get("via") == "merge":
        text += " · GitHub 병합"
    return text


# ── 조회 ─────────────────────────────────────────────────────────
def cmd_status(a):
    st = view("/status")
    if a.json:
        return dump(st)
    ver = (st.get("server_version") or {}).get("version") or "?"
    print(f"{clean(st.get('server_name') or '서버')} · signet {clean(ver)} · {when(st.get('generated_at'))} 기준")
    if age(st.get("generated_at")) > 180:
        print("정보가 오래됐습니다. 서버의 수집이 멈춘 것 같습니다.")
    rows = []
    for s in st.get("stacks") or []:
        sig_text = signature_text(s.get("signature") or {})
        state = STATE.get(s.get("state"), s.get("state") or "?")
        if s.get("state") == "idle" and s.get("watch_error"):       # 새 커밋을 받지 못하면 최신인지 알 수 없다
            state = "확인 불가"
        if s.get("state") == "paused" and isinstance(s.get("paused"), dict) and s["paused"].get("reason"):
            state += f" ({s['paused']['reason']})"
        repo = (f"{s['host']}/" if isinstance(s.get("host"), str) and s["host"] else "") + f"{s.get('repo')}@{s.get('branch')}"
        rows.append([s.get("name"), state, repo, short(s.get("github_tip")),
                     short(s.get("deployed_commit")), sig_text, CI.get((s.get("ci") or {}).get("state"), "-"),
                     s.get("mode") or "-"])
    if rows:
        print()
        table(["스택", "상태", "저장소", "마지막 커밋", "배포본", "서명", "CI", "모드"], rows)
    else:
        print("스택이 없습니다.")
    notes = []
    for s in st.get("stacks") or []:
        we = s.get("watch_error")
        if isinstance(we, dict):
            notes.append(f"{clean(s.get('name'))}: {when(we.get('since'))} 부터 새 커밋을 받지 못하고 있습니다. {clean(we.get('reason') or '')}")
        ap = s.get("approval") or {}
        if s.get("state") == "waiting_approval" and ap.get("commit"):
            notes.append(f"{clean(s.get('name'))}: {short(ap['commit'])} 이 승인을 기다립니다 →  signetctl approve {clean(s.get('name'))}")
        ld = s.get("last_deploy") or {}
        if s.get("state") in ("failed", "rejected", "skipped") and ld.get("id"):
            notes.append(f"{clean(s.get('name'))}: {clean(ld.get('reason') or ld.get('failed_step') or '')} →  signetctl deploy {clean(ld['id'])}")
    box = st.get("containers") or {}
    if isinstance(box.get("total"), int):
        bad = ", ".join(clean(x) for x in box.get("unhealthy") or [] if isinstance(x, str))
        notes.append(f"컨테이너 {clean(box.get('running'))}/{box['total']}" + (f" · 비정상: {bad}" if bad else ""))
    gh = st.get("github")
    if isinstance(gh, dict) and gh.get("token") not in (None, "ok"):
        notes.append("GitHub 토큰이 거부됐습니다. CI 를 확인하지 못합니다.")
    if notes:
        print()
        print("\n".join(notes))


def cmd_deploys(a):
    got = view(f"/deploys?limit={a.limit}")
    if a.json:
        return dump(got)
    rows = []
    for d in got.get("deploys") or []:
        res = RESULT.get(d.get("result"), d.get("result") or "?")
        if d.get("failed_step"):
            res += f" ({d['failed_step']})"
        rows.append([d.get("id"), d.get("stack"), res, short(d.get("commit")), when(d.get("finished_at")),
                     d.get("signer") or "-", (d.get("subject") or "")[:60]])
    if not rows:
        return print("배포 기록이 없습니다.")
    table(["id", "스택", "결과", "커밋", "끝난 때", "서명자", "제목"], rows)


def mark(ok):
    """단계의 결과. 출력이 ✓ 를 적지 못하는 코드 페이지면(한국어 Windows 에서 파일로 보낼 때) 둘 다 ? 가 되므로 글자로 적는다."""
    try:
        "✓✗".encode(sys.stdout.encoding or "utf-8")
    except (UnicodeError, LookupError):
        return "성공" if ok else "실패"
    return "✓" if ok else "✗"


def cmd_deploy(a):
    if not re.match(r"^[A-Za-z0-9._-]{1,80}\Z", a.id):
        raise Fail("배포 id 가 올바르지 않습니다(signetctl deploys 의 첫 칸).")
    try:
        d = view(f"/deploys/{quote(a.id, safe='')}")
    except Api as e:
        if e.status == 404 and e.error == "not_found":
            raise Fail(f"배포 기록이 없습니다: {a.id}") from None
        raise
    if a.json:
        return dump(d)
    res = RESULT.get(d.get("result"), d.get("result") or "?")
    print(f"{clean(d.get('stack'))} · {clean(res)} · {short(d.get('commit'))} {clean(d.get('subject') or '')}")
    print(f"시작 {when(d.get('started_at'))} · 끝 {when(d.get('finished_at'))} · 서명자 {clean(d.get('signer') or '-')}")
    if d.get("reason"):
        print(f"사유: {clean(d['reason'])}")
    for s in d.get("steps") or []:
        if isinstance(s, dict):
            print(f"  {mark(s.get('ok'))} {clean(s.get('name'))} ({clean(s.get('seconds'))}초)")
    if isinstance(d.get("log"), str) and d["log"]:
        print()
        print(clean(d["log"], keep_newlines=True).rstrip("\n"))


def print_events(events):
    for e in events:
        if not isinstance(e, dict):
            continue
        mark = {"critical": "!!", "warning": "! ", "info": "  "}.get(e.get("severity"), "  ")
        detail = f" — {clean(e['detail'])}" if e.get("detail") else ""
        print(f"{when(e.get('at'))} {mark} {clean(e.get('title') or e.get('type') or '')}{detail}")


def cmd_events(a):
    # since 없는 첫 요청에 서버는 지금 위치만 준다. tail=1 이면 마지막 limit 건도 같이 준다(명세 4절)
    got = view(f"/events?wait=0&tail=1&limit={a.limit}")
    if a.json and not a.follow:
        return dump(got)
    print_events(got.get("events") or [])
    cursor = got.get("cursor")
    delay = 5
    while a.follow:
        sys.stdout.flush()
        start = time.monotonic()
        try:
            path = "/events?wait=25" + (f"&since={quote(str(cursor), safe='')}" if cursor else "")
            got = view(path, timeout=40)
        except (Api, Fail) as e:
            # 끊김과 5xx(앞단 프록시의 502 포함)는 간격을 늘려 다시 받는다. 4xx 는 멈춘다
            if isinstance(e, Api) and e.status < 500:
                raise
            print(f"({e.message() if isinstance(e, Api) else e} · {delay}초 뒤에 다시 받습니다)", file=sys.stderr)
            time.sleep(delay)
            delay = min(delay * 2, 300)
            continue
        delay = 5
        events = got.get("events") or []
        print_events(events)
        cursor = got.get("cursor") or cursor
        if not events and time.monotonic() - start < 5:
            time.sleep(1)                       # 기다리는 연결이 넘쳐 바로 빈 답이 왔다


def cmd_signers(a):
    got = view("/signers")
    if a.json:
        return dump(got)
    rows = [[s.get("principal"), s.get("key_type"), s.get("fingerprint"), s.get("comment") or ""]
            for s in got.get("signers") or [] if isinstance(s, dict)]
    if not rows:
        return print("허용된 서명 키가 없습니다.")
    table(["이름", "종류", "지문", "설명"], rows)


# ── 등록 ─────────────────────────────────────────────────────────
def read_public_key(path):
    """공개 키 한 줄. 비밀 키 파일은 열지 않는다(.pub 만 받는다)."""
    path = os.path.expanduser(path)
    if not path.endswith(".pub"):
        raise Fail("공개 키 파일(.pub)을 적어 주세요. 비밀 키는 읽지 않습니다.")
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:     # 뒤의 설명에는 아무 글자나 올 수 있다
            line = f.read(4096).strip()
    except OSError:
        raise Fail(f"공개 키를 읽지 못했습니다: {path}\n없다면  ssh-keygen -t ed25519  로 만듭니다.") from None
    if "\n" in line or not KEY_RE.match(line):
        raise Fail("ssh-ed25519 나 sk-ssh-ed25519@openssh.com 공개 키만 됩니다.")
    return os.path.abspath(path), " ".join(line.split(" ")[:2])


def sign_renew(key_path, key, server_id):
    """이미 허용된 키로 조회 토큰을 다시 받을 때 붙이는 승인(명세 6.14 의 token_renew). 그 키로 서명한다.
    ssh-agent 에 키가 있으면 공개 키 파일로, 없으면 옆의 비밀 키 파일로 ssh-keygen 이 서명한다(비밀 키는 이 도구가 읽지 않는다)."""
    if not (isinstance(server_id, str) and re.fullmatch(r"[0-9a-f]{32}", server_id)):
        raise Fail("이 키는 이미 등록돼 있는데, 서버가 서명에 쓸 식별자를 주지 않았습니다. 서버를 0.13 이상으로 올려 주세요.")
    fp = "SHA256:" + base64.b64encode(hashlib.sha256(base64.b64decode(key.split()[1])).digest()).decode().rstrip("=")
    exp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 300))
    payload = (f"signet-approve v1\nserver: {server_id}\naction: token_renew\ntarget: {fp}\n"
               f"nonce: {secrets.token_hex(16)}\nexpires: {exp}\n")
    tries = [key_path] + ([key_path[:-4]] if os.path.exists(key_path[:-4]) else [])
    for f in tries:
        try:
            r = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", f, "-n", "signet-approve"],
                               input=payload.encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if r.returncode == 0 and r.stdout.startswith(b"-----BEGIN SSH SIGNATURE-----"):
            return {"payload": payload, "signature": r.stdout.decode("ascii")}
    raise Fail("이 키는 이미 등록돼 있어 그 키로 서명해야 토큰을 다시 받을 수 있는데, 서명하지 못했습니다.\n"
               "ssh-agent 에 키를 올리거나(ssh-add) 비밀 키 파일을 공개 키 옆에 두세요.")


def cmd_enroll(a):
    base = check_base(a.server)
    if not NAME_RE.match(a.name):
        raise Fail("기기 이름은 영문·숫자·.·_·- 로 32자까지이고, 첫 글자는 영문이나 숫자입니다.")
    key_path, key = read_public_key(a.key)
    old = load_config()

    extra, renew = {}, {}

    def approve():
        extra["approval"] = sign_renew(key_path, key, renew["server"])
        renew["at"] = time.monotonic()

    def send(cred):
        if "otp" not in cred:
            # 같은 이름의 기기가 있으면 그 기기의 조회 토큰이 바뀐다. 먼저 묻는다(옛 서버는 404 다).
            # 이미 허용된 키면 토큰만 다시 받는 등록이고, 그 키로 서명한 승인을 붙인다(서버 0.13).
            try:
                chk = call(base, "POST", "/signers/check", dict(cred, name=a.name, public_key=key))[1]
            except Api as e:
                if e.status != 404:
                    raise
                chk = {}
            if chk.get("same_key"):
                owner = chk.get("key_name")
                if isinstance(owner, str) and owner != a.name:
                    raise Fail(f"이 키는 '{clean(owner)}' 이름으로 등록돼 있습니다.  --name {clean(owner)}  로 다시 해 주세요.")
                renew["server"] = chk.get("server_id")
                approve()
            elif chk.get("in_use") and not a.replace:
                if ask(f"'{a.name}' 이름의 기기가 이미 있습니다. 등록하면 그 기기는 다시 등록해야 합니다. 계속할까요? [y/N] ").lower() != "y":
                    raise Fail("그만두었습니다. 다른 --name 으로 등록할 수 있습니다.")
        elif renew and time.monotonic() - renew["at"] > 200:
            approve()                           # OTP 를 오래 묻는 사이에 승인의 기한(5분)이 다 됐다
        return call(base, "POST", "/signers", dict(cred, name=a.name, public_key=key, **extra))[1]

    user = a.user or ask("아이디: ")
    got = with_login(send, user)
    token = got.get("token")
    if not isinstance(token, str) or not TOKEN_RE.match(token):
        raise Fail("서버가 조회 토큰을 주지 않았습니다.")
    cfg = {"server": base, "token": token, "name": a.name, "account": user, "key": key_path}

    def keep():
        save_config(cfg)
        where = "이 사용자만 읽는 폴더" if os.name == "nt" else "권한 600"
        print(f"조회 토큰을 {config_path()} 에 적었습니다(읽기만 되는 값, {where}).")
        if old.get("server") and old.get("server") != base:
            print(f"(전에 등록한 서버 {clean(old['server'])} 의 설정은 덮어썼습니다.)")

    print(f"등록 요청을 보냈습니다: {a.name} · {clean(got.get('fingerprint') or '')}")
    if renew:                                   # 확인하기 전에 끊겨도 잃지 않게 옆에 적어 둔다(view 가 본다)
        save_config(dict({"server": base}, **{**old, "next": dict(cfg, at=int(time.time()))}))
    else:                                       # 토큰만 다시 받을 때는 유효한 것을 본 뒤에 바꾼다
        keep()
    if got.get("approval") == "pending":
        print("이 키는 관리자의 승인을 기다립니다. 승인된 뒤에 조회와 서명 커밋의 배포가 됩니다.")
    else:
        state = "wait"
        for _ in range(15):                     # 등록은 몇 초 안에 반영된다
            time.sleep(2)
            try:
                seen = call(base, "GET", "/signers", bearer=token)[1].get("signers") or []
            except Api as e:
                if e.error == "signer_declined":
                    state = "refused"
                    break
                state = "wait" if e.status == 401 else "lost"
                continue
            except Fail:                        # 서버에 닿지 못했다
                state = "lost"
                continue
            state = "wait"
            if any(isinstance(s, dict) and s.get("fingerprint") == got.get("fingerprint") for s in seen):
                state = "ok"
                break
        if state == "ok":
            print("서버에 반영됐습니다.")
            if renew:
                keep()
        elif renew and state != "refused":      # 서버가 늦게 반영할 수도 있다. 그러면 전의 토큰은 끊긴다
            raise Fail(("서버에 닿지 못해" if state == "lost" else "서버가 아직 반영하지 않아") + " 새 조회 토큰이 유효한지 확인하지 못했습니다.\n"
                       "전에 쓰던 토큰은 그대로 두었습니다. 새 토큰도 따로 적어 두었으니, 잠시 뒤  signetctl status  를 실행하면 유효한 쪽을 씁니다.\n"
                       "계속 이러면 --name 이 이 키를 처음 등록한 이름인지, 이 PC 의 시계가 맞는지 확인해 주세요.")
        elif renew:
            if old:                             # 유효하지 않는 토큰은 남기지 않는다
                save_config(old)
            else:
                os.unlink(config_path())
            raise Fail("서버가 요청을 거부했습니다. 전에 쓰던 조회 토큰은 그대로 두었습니다.\n"
                       "--name 이 이 키를 처음 등록한 이름인지, 이 PC 의 시계가 맞는지 확인해 주세요.")
        elif state == "refused":
            raise Fail("서버가 등록을 거부했습니다. 이유는 관리자가 서버의 알림에서 볼 수 있습니다.")
        else:
            print("아직 반영되지 않았습니다. 잠시 뒤  signetctl signers  로 확인해 주세요.")
    print("\n커밋에 서명하게 하려면:  signetctl git-config")


def cmd_git_config(a):
    cfg = load_config()
    key = os.path.abspath(os.path.expanduser(cfg.get("key") if isinstance(cfg.get("key"), str) else "~/.ssh/id_ed25519.pub"))
    key = shlex.quote(key) if os.name != "nt" else f'"{key}"' if " " in key else key
    print("git 이 이 키로 커밋에 서명하게 하는 설정입니다. 직접 실행해 주세요.\n")
    print("git config --global gpg.format ssh")
    print(f"git config --global user.signingkey {key}")
    print("git config --global commit.gpgsign true")
    print("\n서명은 git 과 OpenSSH 가 합니다(ssh-agent 에 키가 올라가 있으면 암호를 매번 묻지 않습니다).")
    print("서명한 커밋을 올리면 서버가 등록된 키인지 확인한 뒤에 배포합니다.")


# ── 배포 조작 ────────────────────────────────────────────────────
def operate(path, body, user=None):
    """로그인해서 요청 하나를 보내고 세션을 닫는다. 세션은 이 프로세스 안에만 있다."""
    base, token, cfg = settings()
    user = user or (cfg.get("account") if isinstance(cfg.get("account"), str) else None)

    def login(cred):
        # 등록한 기기는 조회 토큰을 같이 보낸다(남이 계정을 잠가도 이 기기에서는 로그인된다)
        return call(base, "POST", "/session", cred, bearer=token)[1]

    got = with_login(login, user)
    session = got.get("session")
    if not isinstance(session, str) or not session.startswith("sgs_"):
        raise Fail("서버가 세션을 주지 않았습니다.")
    try:
        if got.get("otp_setup_required"):
            raise Api(403, "otp_setup_required")
        return call(base, "POST", path, body, bearer=session)
    finally:
        try:
            call(base, "POST", "/session/end", {"end": True}, bearer=session, timeout=10)
        except (Api, Fail):
            pass


def stack_name(name):
    if not re.match(r"^[a-z0-9][a-z0-9-]{0,31}\Z", name):
        raise Fail("스택 이름이 올바르지 않습니다(signetctl status 의 첫 칸).")
    return name


def accepted(what):
    print(f"{what} 요청을 서버가 받았습니다. 결과는 알림으로 옵니다:  signetctl events")


def cmd_pause(a):
    body = {"name": stack_name(a.stack)}
    if a.reason:
        body["reason"] = a.reason[:200]
    operate("/stacks/pause", body, a.user)
    accepted(f"{a.stack} 일시정지")


def cmd_resume(a):
    operate("/stacks/resume", {"name": stack_name(a.stack)}, a.user)
    accepted(f"{a.stack} 재개")


def cmd_redeploy(a):
    operate("/stacks/redeploy", {"name": stack_name(a.stack)}, a.user)
    accepted(f"{a.stack} 재배포")


def decide(a, action):
    name = stack_name(a.stack)
    st = next((s for s in view("/status").get("stacks") or [] if isinstance(s, dict) and s.get("name") == name), None)
    if st is None:
        raise Fail(f"그런 스택이 없습니다: {name}")
    ap = st.get("approval") or {}
    commit = ap.get("commit")
    if st.get("state") != "waiting_approval" or not (isinstance(commit, str) and re.match(r"^[0-9a-f]{40}\Z", commit)):
        raise Fail(f"{name} 스택에는 승인을 기다리는 커밋이 없습니다.")
    verb = "승인" if action == "approve" else "거부"
    sig = st.get("signature") or {}
    print(f"{name}: {commit[:12]} {clean(st.get('github_tip_subject') or '')}")
    print(f"서명: {clean(signature_text(sig))}")
    if sig.get("via") == "merge":
        head = (sig.get("merge") or {}).get("head")
        print(f"      직접 서명해 올린 커밋이 아니라, 서명된 커밋 {short(head)} 을 GitHub 에서 합친 것입니다. 의도한 병합인지 확인해 주세요.")
    if not a.yes and ask(f"이 커밋의 배포를 {verb}할까요? [y/N] ").lower() != "y":
        raise Fail("그만두었습니다.")
    # 본 커밋을 그대로 보낸다. 그 사이에 마지막 커밋이 바뀌었으면 서버가 받지 않는다
    operate("/deploys/approve", {"name": name, "commit": commit, "action": action}, a.user)
    accepted(f"{name} 배포 {verb}")


def cmd_approve(a):
    decide(a, "approve")


def cmd_reject(a):
    decide(a, "reject")


# ── 명령줄 ───────────────────────────────────────────────────────
def parser():
    ap = argparse.ArgumentParser(prog="signetctl", description="signet 서버를 명령줄에서 보고 다룬다.")
    ap.add_argument("--version", action="version", version=f"signetctl {VERSION}")
    sub = ap.add_subparsers(dest="cmd", metavar="<명령>")
    sub.required = True

    p = sub.add_parser("enroll", help="이 PC 의 서명 키를 서버에 등록하고 조회 토큰을 받는다")
    p.add_argument("server", help="https://<도메인>/ops/v1")
    p.add_argument("--name", required=True, help="기기 이름(서명자 이름이 된다)")
    p.add_argument("--key", default="~/.ssh/id_ed25519.pub", help="공개 키 파일(기본 ~/.ssh/id_ed25519.pub)")
    p.add_argument("--user", help="계정 아이디(적지 않으면 묻는다)")
    p.add_argument("--replace", action="store_true", help="같은 이름의 기기가 있어도 묻지 않고 등록한다")
    p.set_defaults(fn=cmd_enroll)

    for name, fn, text in (("status", cmd_status, "스택과 서버 상태"), ("signers", cmd_signers, "허용된 서명 키")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--json", action="store_true", help="서버의 응답을 그대로 낸다")
        p.set_defaults(fn=fn)
    p = sub.add_parser("deploys", help="최근 배포 기록")
    p.add_argument("--limit", type=int, choices=range(1, 201), default=20, metavar="1..200")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_deploys)
    p = sub.add_parser("deploy", help="배포 기록 하나와 로그")
    p.add_argument("id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_deploy)
    p = sub.add_parser("events", help="최근 알림. --follow 로 계속 받는다")
    p.add_argument("--limit", type=int, choices=range(1, 501), default=30, metavar="1..500")
    p.add_argument("--follow", "-f", action="store_true", help="새 알림을 계속 받는다(Ctrl+C 로 끝낸다)")
    p.add_argument("--json", action="store_true", help="서버의 응답을 그대로 낸다(--follow 일 때는 항상 텍스트로 낸다)")
    p.set_defaults(fn=cmd_events)

    for name, fn, text in (("pause", cmd_pause, "스택의 배포를 멈춘다"), ("resume", cmd_resume, "멈춘 스택을 다시 돌린다"),
                           ("redeploy", cmd_redeploy, "실패했거나 건너뛴 마지막 커밋을 다시 시도한다"),
                           ("approve", cmd_approve, "승인을 기다리는 배포를 승인한다"),
                           ("reject", cmd_reject, "승인을 기다리는 배포를 거부한다")):
        p = sub.add_parser(name, help=text)
        p.add_argument("stack")
        p.add_argument("--user", help="계정 아이디(기본: 등록할 때 쓴 계정)")
        if name == "pause":
            p.add_argument("--reason", help="멈추는 이유(200자까지)")
        if name in ("approve", "reject"):
            p.add_argument("--yes", "-y", action="store_true", help="확인을 묻지 않는다")
        p.set_defaults(fn=fn)

    p = sub.add_parser("git-config", help="커밋 서명에 필요한 git 설정 명령을 보여 준다")
    p.set_defaults(fn=cmd_git_config)
    return ap


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    a = parser().parse_args(argv)
    try:
        a.fn(a)
    except Api as e:
        print(f"signetctl: {e.message()}", file=sys.stderr)
        return 1
    except Fail as e:
        print(f"signetctl: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 0
    except OSError as e:
        print(f"signetctl: 파일을 다루지 못했습니다: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
