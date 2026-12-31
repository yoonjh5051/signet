"""API 서버: 기록 파일을 읽어 응답한다. signet-ops 계정으로 상주.

계정이 없으면(/etc/signet/accounts.json) 조회만 받는다. 서버에 무언가를 시키는 길이 없다.

계정이 있으면 앱의 등록·로그인 요청(POST)도 받는다. 아이디·비밀번호·OTP 를 확인한 뒤
요청을 파일로 내려놓을 뿐이고, 무엇을 허용할지는 root 프로세스(enroll)가 다시 판단한다.
이 프로세스는 허용 키 목록에도 설정에도 쓰지 못한다.
"""
import base64
import secrets
import hashlib
import hmac
import ipaddress
import json
import re
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

from . import accounts
from . import common as c
from . import qr

STATE = "/var/lib/signet/state"
ENROLL = "/var/lib/signet/enroll"
TOKENS = "/etc/signet/ops-tokens"
PREFIX = c.OPS_PREFIX
MAX_WAIT = 25
MAX_STREAMS = 16
_waiting = threading.BoundedSemaphore(MAX_STREAMS)


SESSION_TTL = 600
LIMITS = dict(c.LIMITS)          # main 에서 [limits] 로 덮는다. 바꾸면 API 서버를 다시 시작해야 반영된다
FAIL_WINDOW, FAIL_IP, FAIL_ACCOUNT = 600, 5, 20
BODY_MAX = 16384      # 요청 본문의 한도(저장소 64개를 고른 목록이 들어간다). enroll.REQUEST_MAX 는 이것보다 커야 한다
FAIL_KEYS = 4096      # 틀린 시도를 세는 주소의 한도(넘으면 오래된 것부터 비운다)
REFRESH_GAP = 60      # 저장소 목록 새로 받기를 root 프로세스에 부탁하는 최소 간격(초)
_last_refresh = [0.0]
KEY_RE = re.compile(r"^(ssh-ed25519|sk-ssh-ed25519@openssh\.com) (AAAA[A-Za-z0-9+/]{40,700}={0,2})\Z")
SIGNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}\Z")
STACK_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")
REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}\Z")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}\Z")
SESSION_RE = re.compile(r"^Bearer (sgs_[A-Za-z0-9_-]{20,100})\Z")
# ── 기본 웹 페이지([ops] web = true 일 때만). 꺼져 있으면 아래 경로는 전부 404 다 ──
WEB = {"on": False, "ttl": 3600, "require_otp": False}
ADMIN = {"on": True}             # [ops] remote_admin: 앱의 관리 요청(계정·GitHub·키·설정)을 받는가
DEV_COOKIE = "__Secure-signet_dev"       # "이 브라우저에서 OTP 요구 안 함" 표
DEV_DAYS = 30
#    # admin: 웹 화면에서 관리(계정·GitHub·스택·키)를 받는가
GH_TOKEN_RE = re.compile(r"^(?:ghp_|gho_|ghs_|github_pat_)[A-Za-z0-9_]{20,250}\Z")
def require_otp():
    """서버 전체가 OTP 필수인가. 앱에서 고른 값이 있으면 그것, 없으면 [ops] web_require_otp(시작할 때 읽은 값).
    root 프로세스(enroll.authorize)도 같은 함수(accounts.require_otp)로 본다."""
    return accounts.require_otp(c.ETC, WEB["require_otp"])


def otp_due(role):
    """그 역할의 계정이 OTP 를 확인한 세션이어야 일할 수 있는가. admin 은 서버 설정과 상관없이 항상 그렇다."""
    return accounts.otp_due(role, require_otp())


# OTP 필수인 서버에서 OTP 없이 로그인한 웹 세션이 쓸 수 있는 경로(OTP 를 켜는 데 필요한 것뿐)
SETUP_GET = ("/web/me",)

_otp_setup = {}        # 계정 → (만료 시각, 아직 저장하지 않은 OTP 키, 확인 시도 수, 현재 비밀번호). 메모리에만 둔다
FP_RE = re.compile(r"^SHA256:[A-Za-z0-9+/]{43}\Z")
OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\Z")
ROLLBACK = {"on": False}        # [ops] remote_rollback
WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
UI = "/ops/ui"
# 주소에서 파일 경로를 만들지 않는다. 주소 셋을 파일 셋에 고정한다.
UI_FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
            "/app.css": ("app.css", "text/css; charset=utf-8")}
UI_HEADERS = (
    ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store"))
COOKIE = "__Secure-signet_web"
COOKIE_RE = re.compile(r"(?:^|;\s*)" + re.escape(COOKIE) + r"=(sgw_[A-Za-z0-9_-]{20,100})(?:;|$)")
_web = {}             # sha256(웹 세션) → (만료 시각, 계정, OTP 를 확인했는지, cred_stamp). 앱의 관리 세션과 다른 표다
# 웹 세션 표를 적어 두는 파일. API 서버를 다시 시작해도 브라우저가 로그아웃되지 않게 한다(main 이 정한다).
# systemd 가 준 실행 폴더(/run/signet-ops, 이 계정만 읽는다) 안에 두므로 서버를 다시 켜면 사라지고,
# `systemctl stop` 으로 멈춰도 사라진다. 세션 값이 아니라 그 sha256 만 적는다. None 이면 메모리에만 둔다.
WEB_STORE = {"path": None}
_lock = threading.Lock()
_sessions = {}        # sha256(세션) → (만료 시각, 계정, OTP 를 확인했는지, (cred_stamp, …)). 메모리에만 둔다 — 다시 뜨면 사라진다
_fails = {}           # "ip:…" / "acct:…" → [실패 시각]
_otp_used = {}        # 계정 → 마지막으로 받은 시간 칸 (같은 코드를 두 번 받지 않는다)
_otp_fails = {}       # 계정 → [연속으로 틀린 횟수, 잠금이 풀리는 시각, 잠근 횟수]. 비밀번호는 맞았는데 OTP 가 틀린 경우만 센다
_reported = {}        # 알린 대상 → 마지막으로 알린 시각 (같은 대상은 FAIL_WINDOW 에 한 번만 알린다)
OTP_TRIES, OTP_LOCK, OTP_LOCK_MAX = 5, 600, 86400
REPORT_AT, REPORT_MAX = 3, 30     # 이만큼 틀리면 알린다 / 한 FAIL_WINDOW 에 알리는 한도
# X-Forwarded-For 를 믿어 줄 상대(리버스 프록시). [ops] trusted_proxies 에 적은 주소가 더해진다.
TRUSTED = [ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")]


def attempt(*keys):
    """시도 하나를 미리 틀린 것으로 센다. 한도를 넘었으면 세지 않고 None, 아니면 forgive 에 줄 값.

    비밀번호 계산은 오래 걸린다. 틀린 뒤에 세면, 그사이 함께 보낸 요청이 모두 한도 검사를 지나간다.
    """
    now = time.time()
    with _lock:
        for k in list(_fails):
            _fails[k] = [t for t in _fails[k] if now - t < FAIL_WINDOW]
            if not _fails[k]:
                del _fails[k]
        if any(len(_fails.get(k, [])) >= (FAIL_IP if k.startswith("ip:") else FAIL_ACCOUNT) for k in keys):
            return None
        note_fail(keys, now)
    return now


def forgive(at, *keys):
    """맞은 시도를 다시 뺀다."""
    with _lock:
        for k in keys:
            if at in _fails.get(k, []):
                _fails[k].remove(at)
                if not _fails[k]:
                    del _fails[k]


def note_fail(keys, now):
    """틀린 시도를 센다. _lock 을 잡은 채 부른다. 계정 칸은 있는 계정만 받으므로(login) 수가 정해져 있고 항상 센다.

    주소 칸이 가득 차면 마지막으로 틀린 지 가장 오래된 주소부터 비운다. 가득 찼다고 처음 보는 주소를
    모두 막으면, 주소를 많이 가진 쪽이 표를 채워 모든 사람의 로그인을 막을 수 있다. 비운 주소는
    다시 시도할 수 있게 되지만, 계정마다 세는 한도(FAIL_ACCOUNT)는 그대로 남는다.
    """
    for k in keys:
        if k.startswith("ip:") and k not in _fails:
            ips = [x for x in _fails if x.startswith("ip:")]
            for old in sorted(ips, key=lambda x: _fails[x][-1])[:max(0, len(ips) - FAIL_KEYS + 1)]:
                del _fails[old]
        _fails.setdefault(k, []).append(now)


def report(kind, account, ip, count):
    """틀린 시도가 쌓였음을 root 프로세스에 알린다(이벤트로 남는다). 같은 대상은 FAIL_WINDOW 에 한 번.

    OTP 실패는 REPORT_MAX 에 넣지 않는다. 비밀번호가 샜다는 뜻이라 가장 급한데, 없는 이름으로 실패를 잔뜩 내면
    한도가 차서 묻힌다. 있는 계정만 오므로 그 수는 계정 수를 넘지 않는다.
    """
    now = time.time()
    otp = kind.startswith("otp")
    key = f"{kind}:{account or rate_key(ip)}"
    with _lock:
        for k in [k for k, t in _reported.items() if now - t >= FAIL_WINDOW]:
            del _reported[k]
        if key in _reported or not otp and sum(not k.startswith("otp") for k in _reported) >= REPORT_MAX:
            return
        _reported[key] = now
    try:
        drop({"action": "auth_report", "kind": kind, "account": account[:32], "ip": ip, "count": count,
              "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    except OSError:
        pass


def cred_stamp(rec):
    """그 계정의 비밀번호와 OTP 를 가리키는 값. 로그인할 때 세션에 적어 두고 쓸 때마다 견준다.

    누가 어디서 바꾸든(앱, 서버 명령) 비밀번호나 OTP 가 바뀌면 그 전의 세션은 끝난다.
    비밀번호를 바꾸는 이유는 흔히 새어 나갔기 때문이라, 이미 들어와 있는 쪽도 내보내야 한다.
    """
    rec = rec if isinstance(rec, dict) else {}
    pw, otp = (rec.get("pw") or {}).get("hash"), (rec.get("otp") or {}).get("secret")
    return hashlib.sha256(f"signet-session|{pw or ''}|{otp or ''}".encode()).hexdigest()


def otp_locked(name):
    """남은 잠금 시간(초). 잠겨 있지 않으면 0."""
    with _lock:
        rec = _otp_fails.get(name)
        return max(0, int(rec[1] - time.time())) if rec else 0


def otp_failed(name):
    """비밀번호는 맞았는데 OTP 가 틀렸다. OTP_TRIES 번 이어지면 잠그고, 잠글 때마다 시간을 두 배로 늘린다.
    반환: (이번에 잠갔는지, 이어서 틀린 횟수)"""
    with _lock:
        if name not in _otp_fails and len(_otp_fails) >= 64:
            return False, 0
        rec = _otp_fails.setdefault(name, [0, 0.0, 0])
        rec[0] += 1
        if rec[0] < OTP_TRIES:
            return False, rec[0]
        rec[1] = time.time() + min(OTP_LOCK * 2 ** rec[2], OTP_LOCK_MAX)
        rec[0], rec[2] = 0, rec[2] + 1
        return True, OTP_TRIES


def per_account():
    """한 계정이 가질 수 있는 관리 세션 수(전체 한도의 4분의 1, 적어도 2)."""
    return max(2, LIMITS["sessions"] // 4)


def reset_needs_signature(name, acc):
    """그 계정의 비밀번호·OTP 를 남이 바꾸려면 서명한 승인이 필요한가(admin, 또는 어느 스택의 승인자).
    판단은 root 프로세스가 다시 한다. 여기서는 서명 없이 온 요청을 일찍 돌려보낸다."""
    if accounts.role_of(acc.get(name)) == "admin":
        return True
    for st in (read_json("status.json") or {}).get("stacks", []):
        ap = (st.get("approval") or {}).get("approvers") if isinstance(st, dict) else None
        if isinstance(ap, list) and name in ap:
            return True
    return False


def any_signer():
    """허용했거나 폐기했거나 승인을 기다리는 서명 키가 하나라도 있는가(그러면 첫 키가 아니다).
    판단은 root 프로세스(enroll.apply 의 first)이 한다. 여기서는 앱에 미리 알려 주려고 본다.

    대기 중인 키는 root 만 읽는 pending_signers.json 대신 root 프로세스가 내보낸 state/signers.json 의
    pending 으로 본다. 그 파일을 읽지 못하거나 깨졌으면 첫 키가 아니라고 본다(승인 대기를 알리는 쪽이 안전하다).
    """
    sg = read_json("signers.json")
    if not (isinstance(sg, dict) and isinstance(sg.get("pending", []), list)) or sg.get("pending"):
        return True
    for fn in ("allowed_signers", "revoked_signers"):
        try:
            with open(f"{c.ETC}/{fn}", encoding="utf-8") as f:
                if any(ln.strip() and not ln.lstrip().startswith("#") for ln in f):
                    return True
        except OSError:
            pass
    return False


def key_owner(key):
    """이미 허용 목록에 있는 키면 그 이름(그러면 조회 토큰만 다시 받는 요청이다). 없거나 읽지 못하면 None."""
    try:
        with open(f"{c.ETC}/allowed_signers", encoding="utf-8") as f:
            return next((ln.split()[0] for ln in f if ln.strip() and not ln.startswith("#") and key in ln.split()), None)
    except OSError:
        return None


def key_revoked(key):
    """폐기한 키인가. root 프로세스는 이런 키를 받지 않는다."""
    try:
        with open(f"{c.ETC}/revoked_signers", encoding="utf-8") as f:
            return any(key in ln.split() for ln in f if not ln.startswith("#"))
    except OSError:
        return False


def addr(text):
    """주소 문자열을 읽는다. IPv4 를 감싼 IPv6(::ffff:1.2.3.4)는 IPv4 로 본다. 주소가 아니면 None."""
    try:
        a = ipaddress.ip_address(text.strip())
    except (ValueError, AttributeError):
        return None
    return (a.ipv4_mapped or a) if a.version == 6 else a


def rate_key(ip):
    """시도 횟수를 세는 단위. IPv6 는 회선 하나가 /64 를 통째로 쓰므로 그 단위로 묶는다."""
    a = addr(ip)
    if a is None:
        return "ip:?"
    if a.version == 6:
        return f"ip:{ipaddress.IPv6Network((int(a) >> 64 << 64, 64))}"
    return f"ip:{a}"


def approval_of(b):
    """요청 본문의 서명한 승인 {"payload", "signature"}. 모양과 길이만 본다. 없거나 틀리면 None."""
    a = b.get("approval")
    if (isinstance(a, dict) and isinstance(a.get("payload"), str) and isinstance(a.get("signature"), str)
            and 0 < len(a["payload"]) <= 1000 and 0 < len(a["signature"]) <= 4000):
        return {"payload": a["payload"], "signature": a["signature"]}
    return None


def drop(obj):
    """요청을 root 프로세스가 읽는 곳에 내려놓는다. 점으로 시작하는 이름에 다 쓴 뒤 옮긴다."""
    try:                # 파일을 만들기 전에 바꾼다. 적지 못할 글자(짝 없는 대리 문자)에 빈 파일을 남기지 않는다
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    except UnicodeEncodeError as e:
        raise OSError(f"요청을 적을 수 없음: {e.reason}") from None
    rid = f"{int(time.time() * 1000)}-{secrets.token_hex(6)}"
    tmp = f"{ENROLL}/.{rid}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.rename(tmp, f"{ENROLL}/{rid}.json")
    except BaseException:
        c.discard(tmp)
        raise


# 현재 비밀번호를 root 프로세스에 보이는 자리. systemd 가 준 실행 폴더(/run, 메모리에만 있다)다. main 이 정한다.
PROOF_DIR = {"path": None}


def drop_proof(name):
    """읽힐 일이 없어진 임시 파일을 지운다."""
    if PROOF_DIR["path"] and name:
        c.discard(f"{PROOF_DIR['path']}/{name}")


def sweep():
    """기한이 지난 비밀번호를 정리한다: 끝내지 않은 OTP 설정, 읽히지 않은 임시 파일. API 서버가 30초마다 부른다."""
    now = time.time()
    with _lock:
        for k in [k for k, v in _otp_setup.items() if v[0] <= now]:
            del _otp_setup[k]
    d = PROOF_DIR["path"]
    try:
        names = os.listdir(d) if d else []
    except OSError:
        names = []
    for fn in names:
        try:
            if fn.startswith("proof-") and now - os.stat(f"{d}/{fn}").st_mtime > 120:
                os.unlink(f"{d}/{fn}")
        except OSError:
            pass
    try:                # 쓰다가 죽어 남은 요청 파일. root 프로세스는 점으로 시작하는 이름을 읽지 않아서 그대로 쌓인다
        names = os.listdir(ENROLL)
    except OSError:
        names = []
    for fn in names:
        try:
            if fn.startswith(".") and fn.endswith(".tmp") and now - os.lstat(f"{ENROLL}/{fn}").st_mtime > 120:
                os.unlink(f"{ENROLL}/{fn}")
        except OSError:
            pass


def leave_proof(password):
    """자기 비밀번호·OTP 를 바꾸는 요청에 붙일, 현재 비밀번호를 담은 임시 파일. 반환: 임시 파일 이름.

    API 서버가 확인했다는 말만으로는 root 프로세스가 믿을 수 없다. API 서버가 뚫리면 남의 계정을 "자기 것"이라며 바꿀 수 있다.
    그래서 root 프로세스가 비밀번호를 직접 맞춰 본다. 원문이 디스크에 남지 않게 메모리의 폴더에 두고, 읽은 쪽이 지운다.
    """
    d = PROOF_DIR["path"]
    if not d:
        raise OSError("실행 폴더가 없음")
    sweep()
    name = f"proof-{secrets.token_hex(16)}"
    fd = os.open(f"{d}/{name}", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(password)
    return name


def web_store_save():
    """웹 세션 표를 파일에 적는다. _lock 을 잡은 채 부른다. 적지 못해도 로그인은 그대로 된다."""
    p = WEB_STORE["path"]
    if not p:
        return
    tmp = p + ".tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            json.dump({k: [v[0], v[1], bool(v[2]), v[3]] for k, v in _web.items()}, f)
        os.replace(tmp, p)
    except OSError as e:
        print(f"웹 세션 표를 적지 못함: {e}", file=sys.stderr)


def web_store_load():
    """적어 둔 웹 세션 표를 읽어 들인다(시작할 때 한 번). 반환: 되살린 세션 수.

    파일은 믿지 않는다. 모양이 맞고, 아직 만료되지 않았고, 만료 시각이 지금 설정의 세션 길이를 넘지 않는
    것만 받는다(먼 뒷날로 적힌 것은 버린다). 계정이 아직 있는지와 역할은 쓸 때마다 다시 본다(web_session).
    """
    p = WEB_STORE["path"]
    if not p:
        return 0
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            d = json.loads(f.read(256 * 1024).decode("ascii"))
    except (OSError, ValueError):
        return 0
    now = time.time()
    good = {}
    for k, v in d.items() if isinstance(d, dict) else ():
        if not (isinstance(k, str) and re.fullmatch(r"[0-9a-f]{64}", k) and isinstance(v, list) and len(v) == 4):
            continue
        exp, name, otp, stamp = v
        if not (isinstance(exp, (int, float)) and not isinstance(exp, bool) and now < exp <= now + WEB["ttl"]):
            continue
        if not (isinstance(name, str) and c.NAME_RE.match(name) and isinstance(otp, bool)
                and isinstance(stamp, str) and re.fullmatch(r"[0-9a-f]{64}", stamp)):
            continue
        good[k] = (float(exp), name, otp, stamp)
    keep = sorted(good.items(), key=lambda kv: kv[1][0])[-LIMITS["web_sessions"]:]     # 한도를 넘으면 늦게 끝나는 것부터
    with _lock:
        _web.update(keep)
    return len(keep)


def tokens():
    """줄마다 '<sha256 hex> <기기 이름> [등록한 계정 [키의 지문]]'. 반환: {해시: (기기, 계정 또는 None)}"""
    res = {}
    try:
        with open(TOKENS, encoding="utf-8") as f:
            for line in f:
                p = line.split()
                if len(p) >= 2 and not line.startswith("#"):
                    res[p[0]] = (p[1], p[2] if len(p) >= 3 else None)
    except OSError:
        pass
    return res


def read_json(name):
    try:
        with open(f"{STATE}/{name}", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def read_log(did, keep=60000):
    """배포 기록의 끝부분. 이름은 deploys.jsonl 에 있는 id 만 받는다."""
    if not re.match(r"^[0-9]{1,12}-[A-Za-z0-9._-]{1,64}\Z", did):
        return None
    try:
        with open(f"{STATE}/deploy-logs/{did}.log", "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - keep))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return None


def read_lines(name):
    res = []
    try:
        with open(f"{STATE}/{name}", encoding="utf-8") as f:
            for line in f:
                try:
                    res.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return res


def mtime(name):
    try:
        return os.stat(f"{STATE}/{name}").st_mtime_ns
    except OSError:
        return 0


def clamp(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


class H(BaseHTTPRequestHandler):
    server_version = "signet-ops"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 40

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.peer() if getattr(self, "headers", None) else "-",
                                      fmt % args))

    def send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in getattr(self, "extra_headers", None) or ():
            self.send_header(k, v)
        self.extra_headers = None
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def end_headers(self):
        # 끊을 연결이면 그렇게 알린다. 앞의 프록시가 그 연결에 다음 요청을 싣지 않게
        if self.close_connection and not any(h.lower().startswith(b"connection:") for h in getattr(self, "_headers_buffer", ())):
            self.send_header("Connection", "close")
        super().end_headers()

    def parse_request(self):
        """본문의 길이를 하나로 읽을 수 없는 요청은 받지 않고, 본문을 읽지 않을 요청은 답한 뒤 연결을 끊는다.

        남은 본문을 다음 요청으로 읽으면, 프록시가 본 적 없는 요청이 프록시가 적은 것처럼 들어온다(주소까지 지어낼 수 있다).
        """
        if not super().parse_request():
            return False
        size = self.headers.get_all("Content-Length") or []
        if (self.headers.get_all("Transfer-Encoding") or self.headers.defects or len(size) > 1
                or any(not re.fullmatch(r"[0-9]{1,10}", x.strip(" \t")) for x in size)):
            self.send_error(400)
            return False
        if self.command != "POST" and size and int(size[0]):
            self.close_connection = True
        return True

    # ── 웹 세션 ──

    def web_session(self):
        """쿠키의 웹 세션. 반환: (계정, OTP 확인 여부, 역할) 또는 None. 쓸 때마다 계정과 역할을 다시 본다."""
        if not WEB["on"]:
            return None
        m = COOKIE_RE.search(self.headers.get("Cookie", ""))
        if not m:
            return None
        now = time.time()
        with _lock:
            for k in [k for k, v in _web.items() if v[0] <= now]:
                del _web[k]
            hit = _web.get(hashlib.sha256(m.group(1).encode()).hexdigest())
        if not hit:
            return None
        rec = accounts.load().get(hit[1])
        if rec is None or hit[3] != cred_stamp(rec):
            return None
        return hit[1], hit[2], accounts.role_of(rec)

    def web_post_ok(self):
        """쿠키로 인증하는 POST 가 이 화면의 스크립트에서 온 것인가.

        다른 사이트의 폼이나 단순 요청은 X-Signet-Web 헤더를 붙이지 못하고, JSON 본문도 보내지 못한다.
        Origin 이 있으면 이 요청이 온 호스트와 같아야 한다.
        """
        if self.headers.get("X-Signet-Web") != "1":
            return False
        if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
            return False
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        return origin is None or origin in (f"https://{host}", f"http://{host}")

    def cookie(self, value, max_age):
        return (f"{COOKIE}={value}; HttpOnly; Secure; SameSite=Strict; Path=/ops; Max-Age={max_age}")

    def static(self, path):
        hit = UI_FILES.get(path[len(UI):])
        if not WEB["on"] or not hit:
            return self.send(404, {"error": "not_found"})
        try:
            with open(os.path.join(WEB_DIR, hit[0]), "rb") as f:
                body = f.read()
        except OSError:
            return self.send(404, {"error": "not_found"})
        self.send_response(200)
        self.send_header("Content-Type", hit[1])
        self.send_header("Content-Length", str(len(body)))
        for k, v in UI_HEADERS:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def authed(self):
        h = self.headers.get("Authorization", "")
        if not h.startswith("Bearer "):
            return None
        digest = hashlib.sha256(h[7:].strip().encode()).hexdigest()
        for known, (device, account) in tokens().items():
            if hmac.compare_digest(known, digest):
                self.token_account = account
                return device
        return None

    def scope(self, account):
        """그 계정에 보이는 저장소(소문자 집합). None 이면 전부. 지워진 계정의 기기에는 아무 저장소도 보이지 않는다."""
        if account is None:
            return None            # 계정을 적어 두기 전에 등록한 기기
        rec = accounts.load().get(account)
        return set() if rec is None else accounts.scope_of(rec)

    def token_wait(self):
        """유효하지 않는 조회 토큰이 승인을 기다리는 요청의 것인지, 거부된 요청의 것인지. 둘 다 아니면 None.

        승인 전의 PC 는 조회를 못 하므로 이벤트로는 거부를 알 수 없다. 그래서 401 의 error 로 알려 준다.
        """
        h = self.headers.get("Authorization", "")
        if not h.startswith("Bearer sgt_"):
            return None
        digest = hashlib.sha256(h[7:].strip().encode()).hexdigest()
        d = read_json(".signer-tokens.json") or {}
        if any(isinstance(x, str) and hmac.compare_digest(x, digest) for x in d.get("pending") or []):
            return "signer_pending"
        if any(hmac.compare_digest(x, digest) for x in (d.get("declined") or {})):
            return "signer_declined"
        return None

    def do_HEAD(self):
        self.do_GET()

    # ── 계정이 필요한 요청 ──

    def peer(self):
        """요청한 쪽 주소.

        바로 붙은 쪽이 믿기로 한 프록시(이 서버 자신, 그리고 [ops] trusted_proxies 에 적은 주소)일 때만
        그쪽이 붙인 X-Forwarded-For 의 마지막 값을 쓴다. 그 밖의 상대가 적어 보낸 값은 믿지 않는다 —
        같은 사설 대역의 다른 컨테이너가 주소를 꾸며 시도 제한을 피하지 못하게 하려는 것이다.
        """
        direct = addr(self.client_address[0])
        if direct is None:
            return "?"
        # 프록시가 줄을 합치지 않고 하나 더 붙이면 첫 줄은 요청한 쪽이 적은 것이다. 모두 이어서 마지막을 본다
        xff = ",".join(self.headers.get_all("X-Forwarded-For") or [])
        if xff and any(direct.version == n.version and direct in n for n in TRUSTED):
            fwd = addr(xff.split(",")[-1])
            return str(fwd) if fwd else "?"
        return str(direct)

    def body(self):
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return None
        if not 0 < n <= BODY_MAX:
            return None
        try:
            obj = json.loads(self.rfile.read(n).decode("utf-8"))
            # "\ud800" 처럼 짝 없는 대리 문자는 읽히기는 해도 파일이나 응답에 적지 못한다. 여기서 거른다
            json.dumps(obj, ensure_ascii=False).encode("utf-8")
        except (ValueError, OSError, RecursionError):       # 너무 깊게 겹친 JSON 은 RecursionError
            return None
        return obj if isinstance(obj, dict) else None

    def route(self):
        """요청 줄의 경로. 읽을 수 없는 주소(http://[/ 등)면 404 를 보내고 None."""
        try:
            return urlsplit(self.path)
        except ValueError:
            self.close_connection = True
            self.send(404, {"error": "not_found"})
            return None

    @staticmethod
    def device_mac(name, rec, exp):
        """이 브라우저를 믿는다는 표의 서명. OTP 를 켜지 않은 계정에는 없다(None).

        열쇠는 그 계정의 OTP 비밀 값과 비밀번호 기록에서 만든다. 둘 중 하나가 바뀌면 예전 표는 못 쓰게 된다.
        """
        otp, pw = (rec.get("otp") or {}).get("secret"), (rec.get("pw") or {}).get("hash")
        if not (isinstance(otp, str) and otp and isinstance(pw, str) and pw):
            return None
        key = hashlib.sha256(f"signet-dev|{otp}|{pw}".encode()).digest()
        return hmac.new(key, f"{name}|{exp}".encode(), hashlib.sha256).hexdigest()

    def device_cookie(self, name, acc):
        exp = int(time.time()) + DEV_DAYS * 86400
        mac = self.device_mac(name, acc.get(name) or {}, exp)
        if not mac:
            return None
        return f"{DEV_COOKIE}={name}.{exp}.{mac}; HttpOnly; Secure; SameSite=Strict; Path=/ops; Max-Age={DEV_DAYS * 86400}"

    def device_ok(self, name, acc):
        """이 브라우저가 그 계정으로 OTP 를 확인한 적이 있는가(30일 안, 그 뒤로 비밀번호·OTP 가 그대로일 때)."""
        m = re.search(r"(?:^|;\s*)" + re.escape(DEV_COOKIE) + r"=([A-Za-z0-9._-]{1,32})\.([0-9]{9,11})\.([0-9a-f]{64})(?:;|$)",
                      self.headers.get("Cookie", ""))
        if not m or m.group(1) != name or not isinstance(acc.get(name), dict) or int(m.group(2)) < time.time():
            return False
        mac = self.device_mac(name, acc[name], int(m.group(2)))
        return bool(mac) and hmac.compare_digest(mac, m.group(3))

    def count_fail(self, kind, account, ip, keys):
        """틀린 시도(attempt 가 이미 셌다)가 쌓였으면 알린다."""
        with _lock:
            n = max(len(_fails.get(k, [])) for k in keys)
        if n >= REPORT_AT:
            report(kind, account, ip, n)

    def recheck(self, acc, name, password):
        """세션을 가진 사람에게 현재 비밀번호를 다시 묻는다. 틀린 시도는 로그인과 같은 표에 센다
        (훔친 세션으로 비밀번호를 맞혀 보는 길이 되지 않게). 통과하면 True, 아니면 응답을 보내고 False."""
        keys = (rate_key(self.peer()), f"acct:{name}")
        at = attempt(*keys)
        if at is None:
            self.send(429, {"error": "rate_limited"})
            return False
        if accounts.check_password(acc, name, password):
            forgive(at, *keys)
            return True
        self.count_fail("login", name, self.peer(), keys)
        time.sleep(1)
        self.send(403, {"error": "invalid_credentials"})
        return False

    def login(self, acc, b, trusted=False):
        """계정 확인. OTP 는 켠 계정에만 묻는다. 통과하면 (계정 이름, OTP 를 확인했는지), 아니면 응답을 보내고 None."""
        ip = self.peer()
        name = b.get("username") if isinstance(b.get("username"), str) else ""
        # 계정 칸은 있는 계정에만 만든다. 없는 이름을 바꿔 가며 보내 표를 채우지 못하게(지킬 계정도 없다).
        keys = (rate_key(ip), f"acct:{name}") if name in acc else (rate_key(ip),)
        # 이미 등록한 기기(조회 토큰을 붙인 요청)는 계정 단위 제한에 걸리지 않는다. 남이 틀린 비밀번호를
        # 계속 보내 계정을 잠가도 소유자의 기기는 로그인된다. 주소 단위 제한은 그대로 받는다.
        # 앱은 로그인할 때 자기 조회 토큰을 Authorization: Bearer sgt_… 로 같이 보낸다.
        if (self.headers.get("Authorization", "").startswith("Bearer sgt_") and self.authed()
                and self.token_account == name):          # 그 계정이 등록한 기기의 토큰일 때만
            keys = keys[:1]
        at = attempt(*keys)
        if at is None:
            self.send_response(429)
            self.send_header("Retry-After", str(FAIL_WINDOW))
            body = b'{"error": "rate_limited"}'
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return None
        if not accounts.check_password(acc, name, b.get("password")):
            self.count_fail("login", name if name in acc else "", ip, keys)
            self.send(401, {"error": "invalid_credentials"})
            return None
        forgive(at, *keys)
        otp = (acc[name].get("otp") or {}).get("secret")
        if not otp:
            return name, False
        if trusted:                      # 이 브라우저에서 OTP 를 확인한 적이 있다(웹 로그인만)
            return name, True
        code = b.get("otp")
        if not (isinstance(code, str) and code):       # 아직 안 보낸 것은 틀린 시도로 세지 않는다
            self.send(401, {"error": "otp_required"})
            return None
        left = otp_locked(name)
        if left:                         # 비밀번호가 맞은 요청에만 알려 준다
            self.send_response(429)
            self.send_header("Retry-After", str(left))
            body = b'{"error": "otp_locked"}'
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return None
        with _lock:
            step = accounts.totp_match(otp, code, _otp_used.get(name, 0))
            if step:
                _otp_used[name] = step
        if not step:
            with _lock:
                note_fail(keys, time.time())
            locked, n = otp_failed(name)
            if locked or n >= REPORT_AT:     # 비밀번호가 맞았다 = 비밀번호가 새어 나갔을 수 있다
                report("otp_locked" if locked else "otp", name, ip, n)
            self.send(401, {"error": "otp_invalid"})
            return None
        with _lock:
            _otp_fails.pop(name, None)
        return name, True

    def session(self):
        m = SESSION_RE.match(self.headers.get("Authorization", ""))
        if not m:
            return None
        now = time.time()
        with _lock:
            for k in [k for k, v in _sessions.items() if v[0] <= now]:
                del _sessions[k]
            hit = _sessions.get(hashlib.sha256(m.group(1).encode()).hexdigest())
        if not hit:
            return None
        # 세션에 역할을 넣어 두지 않는다. 쓸 때마다 계정이 아직 있는지와 지금 역할을 다시 본다.
        # 그래야 계정을 지우거나 역할을 내리면 로그인해 있던 세션에도 바로 반영된다.
        rec = accounts.load().get(hit[1])
        if rec is None or cred_stamp(rec) not in hit[3]:
            return None
        return hit[1], hit[2], accounts.role_of(rec)

    def keep_session(self, rec, **new):
        """자기 비밀번호나 OTP 를 바꾸는 요청을 보낸 바로 이 세션은 바뀐 뒤에도 이어 쓰게 한다.

        반영은 root 프로세스가 조금 뒤에 하므로, 지금 값과 바뀐 뒤의 값을 둘 다 받는다. 다른 세션은 끊긴다.
        """
        m = SESSION_RE.match(self.headers.get("Authorization", ""))
        k = hashlib.sha256(m.group(1).encode()).hexdigest() if m else None
        with _lock:
            hit = _sessions.get(k)
            if hit:
                _sessions[k] = hit[:3] + ((cred_stamp(rec), cred_stamp({**rec, **new})),)

    def do_POST(self):
        u = self.route()
        if u is None:
            return
        path = u.path[len(PREFIX):] if u.path.startswith(PREFIX + "/") else ""
        acc = accounts.load()
        if not acc or path not in c.OPS_POST or (path.startswith("/web/") and not WEB["on"]):
            self.close_connection = True          # 본문을 읽지 않고 끊는다
            return self.send(404, {"error": "not_found"})

        if path.startswith("/web/"):
            if not self.web_post_ok():
                self.close_connection = True
                return self.send(403, {"error": "forbidden"})
            if path == "/web/logout":
                m = COOKIE_RE.search(self.headers.get("Cookie", ""))
                if m:
                    with _lock:
                        _web.pop(hashlib.sha256(m.group(1).encode()).hexdigest(), None)
                        web_store_save()
                self.close_connection = True
                self.extra_headers = [("Set-Cookie", self.cookie("", 0))]
                return self.send(200, {"status": "ok"})
            b = self.body()
            if b is None:
                self.close_connection = True
                return self.send(400, {"error": "bad_request"})
            # 웹 화면이 보내는 것은 로그인과 로그아웃뿐이다. 요청은 전부 앱에서 한다.
            name = b.get("username") if isinstance(b.get("username"), str) else ""
            known = self.device_ok(name, acc)
            got = self.login(acc, b, trusted=known)
            if not got:
                return
            # OTP 필수인 서버에서도 로그인은 받는다. OTP 를 켜기 전에는 계정 화면만 열린다(아래 SETUP_*).
            token = "sgw_" + secrets.token_urlsafe(32)
            now = time.time()
            with _lock:
                for k in [k for k, v in _web.items() if v[0] <= now]:
                    del _web[k]
                mine = [k for k, v in _web.items() if v[1] == got[0]]      # 한 계정은 표의 일부만 쓴다(C3 과 같다)
                while mine and (len(mine) >= max(2, LIMITS["web_sessions"] // 4) or len(_web) >= LIMITS["web_sessions"]):
                    del _web[mine.pop(0)]
                while len(_web) >= LIMITS["web_sessions"]:
                    del _web[next(iter(_web))]
                _web[hashlib.sha256(token.encode()).hexdigest()] = (now + WEB["ttl"], got[0], got[1], cred_stamp(acc.get(got[0])))
                web_store_save()
            # 세션 값은 쿠키로만 준다(스크립트가 읽지 못한다). 본문에는 싣지 않는다.
            self.extra_headers = [("Set-Cookie", self.cookie(token, WEB["ttl"]))]
            # "이 브라우저에서 OTP 요구 안 함": OTP 코드를 넣어 로그인했을 때만 30일짜리 표를 준다.
            # 이미 표가 있어 OTP 를 묻지 않은 로그인에는 새로 주지 않는다. 주면 표 하나로 기한을 끝없이 늘린다.
            if b.get("remember") is True and got[1] and not known:
                dev = self.device_cookie(got[0], acc)
                if dev:
                    self.extra_headers.append(("Set-Cookie", dev))
            return self.send(200, {"status": "ok"})

        if path == "/session/end":
            m = SESSION_RE.match(self.headers.get("Authorization", ""))
            if m:
                with _lock:
                    _sessions.pop(hashlib.sha256(m.group(1).encode()).hexdigest(), None)
            self.close_connection = True
            return self.send(200, {"status": "ok"})

        if path == "/stacks/rollback" and not ROLLBACK["on"]:
            self.close_connection = True
            return self.send(404, {"error": "not_found"})
        if path.startswith("/stacks") or path == "/deploys/approve":
            who = self.session()           # 앱의 관리 세션으로만 받는다. 웹 화면은 보기만 한다
            if not who:
                self.close_connection = True
                return self.send(401, {"error": "session_required"})
            via = "session"
            if not who[1] and otp_due(who[2]):
                self.close_connection = True
                return self.send(403, {"error": "otp_setup_required"})
            if not accounts.can(who[2], "stacks" if path in ("/stacks", "/stacks/remove", "/stacks/rollback")
                                else "redeploy"):
                self.close_connection = True
                return self.send(403, {"error": "forbidden"})
        b = self.body()
        if b is None:
            self.close_connection = True
            return self.send(400, {"error": "bad_request"})
        ip, at = self.peer(), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        text = lambda k: b.get(k) if isinstance(b.get(k), str) else ""    # noqa: E731

        if path.startswith("/manage/"):
            who = self.session()
            if not who:
                return self.send(401, {"error": "session_required"})
            # OTP 필수인 서버나 admin 계정: OTP 없이 로그인한 세션은 OTP 를 켜는 것과 자기 비밀번호만 된다
            if not who[1] and path not in ("/manage/otp", "/manage/password") and otp_due(who[2]):
                return self.send(403, {"error": "otp_setup_required"})
            return self.manage(path, acc, b, who)

        if path == "/signers/check":
            # 등록하기 전에 그 기기 이름이 이미 쓰이는지 묻는다. 비밀번호만 본다(OTP 코드는 한 번만 쓸 수 있어서
            # 여기서 쓰면 바로 이어지는 등록에 쓸 수 없다). 알려 주는 것은 이름이 쓰이는지와 이 키가 이미 등록됐는지뿐이다.
            name = text("username")
            keys = (rate_key(ip), f"acct:{name}") if name in acc else (rate_key(ip),)
            at = attempt(*keys)
            if at is None:
                self.extra_headers = [("Retry-After", str(FAIL_WINDOW))]
                return self.send(429, {"error": "rate_limited"})
            if not accounts.check_password(acc, name, b.get("password")):
                self.count_fail("login", name if name in acc else "", ip, keys)
                return self.send(401, {"error": "invalid_credentials"})
            forgive(at, *keys)
            if not accounts.can(accounts.role_of(acc.get(name)), "signer"):
                return self.send(403, {"error": "forbidden"})
            if not SIGNER_RE.match(text("name")):
                return self.send(400, {"error": "invalid_name"})
            m = KEY_RE.match(" ".join(text("public_key").split()[:2]))
            sg = read_json("signers.json") or {}
            taken = (any(d == text("name") for d, _ in tokens().values())
                     or any(x.get("principal") == text("name") for x in sg.get("signers", [])))
            owner = key_owner(m.group(2)) if m else None
            return self.send(200, {"name": text("name"), "in_use": taken,
                                   "pending": any(x.get("principal") == text("name") for x in sg.get("pending", [])),
                                   "same_key": owner is not None,
                                   # 그 키는 이 이름으로만 토큰을 다시 받는다
                                   **({"key_name": owner} if owner is not None else {}),
                                   # 이미 허용된 키로 토큰을 다시 받을 때 서명할 서버 식별자(로그인을 한 번 더 하지 않게)
                                   "server_id": c.server_id()})

        if path == "/signers":
            got = self.login(acc, b)
            if not got:
                return
            if not accounts.can(accounts.role_of(acc.get(got[0])), "signer"):
                return self.send(403, {"error": "forbidden"})     # viewer 는 서명 키를 등록하지 못한다
            if not got[1] and otp_due(accounts.role_of(acc.get(got[0]))):
                return self.send(403, {"error": "otp_setup_required"})
            if not SIGNER_RE.match(text("name")):
                return self.send(400, {"error": "invalid_name"})
            m = KEY_RE.match(" ".join(text("public_key").split()[:2]))
            if not m:
                return self.send(400, {"error": "invalid_key"})
            # 이미 허용된 키로 토큰을 다시 받으려면 그 키로 서명한 승인(token_renew)을 붙인다(키를 가졌다는 증명)
            ap = b.get("approval")
            renew = None
            if key_revoked(m.group(2)):
                return self.send(400, {"error": "key_revoked"})
            owner = key_owner(m.group(2))
            if owner is not None:
                if owner != text("name"):       # root 프로세스가 받지 않을 요청이다. 쓰지 못할 토큰을 주지 않는다
                    return self.send(400, {"error": "key_name", "name": owner})
                if not (isinstance(ap, dict) and isinstance(ap.get("payload"), str) and isinstance(ap.get("signature"), str)
                        and 0 < len(ap["payload"]) <= 1000 and 0 < len(ap["signature"]) <= 4000):
                    return self.send(400, {"error": "signature_required"})
                renew = {"payload": ap["payload"], "signature": ap["signature"]}
            try:
                blob = base64.b64decode(m.group(2), validate=True)
            except ValueError:
                return self.send(400, {"error": "invalid_key"})
            fp = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
            if owner is None and any(x.get("fingerprint") == fp and (x.get("principal"), x.get("account")) != (text("name"), got[0])
                                     for x in (read_json("signers.json") or {}).get("pending", []) if isinstance(x, dict)):
                return self.send(400, {"error": "key_pending"})       # root 프로세스가 받지 않는다(기다리는 이름을 바꾸는 요청)
            token = "sgt_" + secrets.token_urlsafe(32)
            try:
                drop({"principal": text("name"), "key_type": m.group(1), "key": m.group(2),
                      "fingerprint": fp, "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                      "ip": ip, "otp": got[1], "account": got[0], "at": at, **({"approval": renew} if renew else {})})
            except OSError:
                return self.send(500, {"error": "unavailable"})
            res = {"status": "accepted", "principal": text("name"), "fingerprint": fp, "token": token}
            # 새 키가 서버의 승인을 기다리게 될 요청이면 앱에 미리 알려 준다(판단은 root 프로세스가 한다).
            # 승인 전에는 이 토큰으로 조회되지 않으므로, 앱이 아무 알림 없이 실패한 것처럼 보이지 않게 하려는 것이다.
            if owner is None:
                first = not any_signer() and accounts.role_of(acc.get(got[0])) == "admin"    # 첫 키는 승인 없이 등록된다
                if not first:                   # 그 밖의 새 키는 이미 허용된 키의 서명 승인을 기다린다
                    res["approval"] = "pending"
                # 같은 이름의 기기가 이미 있다. 이 키가 허용되면 그 기기의 조회 토큰이 바뀐다(앱이 미리 알린다).
                if any(d == text("name") for d, _ in tokens().values()):
                    res["replaces"] = True
            return self.send(202, res)

        if path == "/session":
            got = self.login(acc, b)
            if not got:
                return
            # OTP 필수인 서버에서 OTP 가 없는 계정도 로그인은 받는다. 그 세션은 자기 OTP 켜기·비밀번호·`GET /manage/me` 만
            # 된다(`/manage/*` 와 `/stacks` 가 `otp_setup_required` 로 막는다). 앱은 `otp_setup_required` 를 보고 OTP 를 켜는 화면만 연다.
            setup = not got[1] and otp_due(accounts.role_of(acc.get(got[0])))
            token = "sgs_" + secrets.token_urlsafe(32)
            now = time.time()
            with _lock:
                for k in [k for k, v in _sessions.items() if v[0] <= now]:
                    del _sessions[k]
                # 한 계정은 표의 일부만 쓴다. 같은 계정의 오래된 세션부터 비워, 한 계정이 로그인을 반복해
                # 다른 사람의 세션을 밀어내지 못하게 한다.
                mine = [k for k, v in _sessions.items() if v[1] == got[0]]
                while mine and (len(mine) >= per_account() or len(_sessions) >= LIMITS["sessions"]):
                    del _sessions[mine.pop(0)]
                while len(_sessions) >= LIMITS["sessions"]:
                    del _sessions[next(iter(_sessions))]
                _sessions[hashlib.sha256(token.encode()).hexdigest()] = (now + SESSION_TTL, got[0], got[1], (cred_stamp(acc.get(got[0])),))
                refresh = (not setup and now - _last_refresh[0] >= REFRESH_GAP
                           and accounts.role_of(acc.get(got[0])) == "admin")     # 목록은 admin 만 본다
                if refresh:
                    _last_refresh[0] = now
            if refresh:
                try:                               # 저장소 목록을 새로 받아 두게 한다(실패해도 로그인은 된다)
                    drop({"action": "repos_refresh", "ip": ip, "account": got[0], "at": at})
                except OSError:
                    pass
            role = accounts.role_of(acc.get(got[0]))
            return self.send(200, {"status": "ok", "session": token, "expires_in": SESSION_TTL, "account": got[0],
                                   "role": role, "can": {k: accounts.can(role, k) for k in accounts.NEEDS},
                                   "otp_setup_required": setup})

        sc = self.scope(who[0])
        if sc is not None and path != "/stacks":
            repo = next((x.get("repo") for x in (read_json("status.json") or {}).get("stacks", [])
                         if x.get("name") == text("name")), None)
            if not (isinstance(repo, str) and repo.lower() in sc):
                return self.send(403, {"error": "forbidden"})
        action = {"/stacks": "stack_add", "/stacks/remove": "stack_remove", "/stacks/redeploy": "stack_redeploy",
                  "/stacks/pause": "stack_pause", "/stacks/resume": "stack_resume",
                  "/stacks/rollback": "stack_rollback", "/stacks/accept-history": "history_accept",
                  "/deploys/approve": "deploy_approve"}[path]
        # 새로 만드는 이름은 좁게 받는다. 이미 있는 스택은 서버에서 손으로 적은 이름(대문자, 밑줄, 점)일 수 있다
        if not (STACK_RE if action == "stack_add" else c.NAME_RE).match(text("name")):
            return self.send(400, {"error": "invalid_name"})
        req = {"action": action, "name": text("name"), "ip": ip, "otp": who[1], "account": who[0], "at": at}
        if action == "stack_add":
            repo, branch = text("repo"), text("branch") or "main"
            if not REPO_RE.match(repo) or ".." in repo:
                return self.send(400, {"error": "invalid_repo"})
            if not BRANCH_RE.match(branch) or ".." in branch:
                return self.send(400, {"error": "invalid_branch"})
            req.update(repo=repo, branch=branch, template="compose")
        if action in ("stack_rollback", "deploy_approve", "history_accept"):
            if not c.SHA_RE.match(text("commit")):
                return self.send(400, {"error": "invalid_commit"})
            req["commit"] = text("commit")
        if action == "stack_remove":
            # 제외하면서 무엇을 정리할지: none(자동 배포만 멈춤)·containers(컨테이너를 내림)·all(배포 폴더까지 지움)
            cleanup = text("cleanup") or "none"
            if cleanup not in ("none", "containers", "all"):
                return self.send(400, {"error": "bad_request"})
            req["cleanup"] = cleanup
        if action in ("history_accept", "stack_add", "stack_remove"):
            # 이 PC 의 서명 키로 서명한 승인. 서명은 root 프로세스가 확인한다(API 서버는 만들어 낼 수 없다).
            # 스택 추가와 제외도 받는다(0.16): API 서버만 뚫어서는 서비스를 올리거나 내리지 못한다
            ap = approval_of(b)
            if not ap:
                return self.send(400, {"error": "signature_required"})
            req["approval"] = ap
        if action == "deploy_approve":
            if text("action") not in ("approve", "reject"):
                return self.send(400, {"error": "bad_request"})
            req.update(decision=text("action"), via=via)
        if action == "stack_pause":
            req["reason"] = "".join(ch for ch in text("reason") if ch.isprintable())[:200]
        try:
            drop(req)
        except OSError:
            return self.send(500, {"error": "unavailable"})
        return self.send(202, {"status": "accepted", "action": action, "name": text("name")})

    def manage(self, path, acc, b, who):
        """앱의 관리 요청. 여기서는 세션·역할·형식만 보고 요청을 내려놓는다. 반영은 root 프로세스가 다시 검사한 뒤에 한다.

        비밀번호는 여기서 scrypt 로 계산한 값만 넘긴다(원문은 파일에 닿지 않는다).
        믿는 범위를 넓히는 요청(서명 키 승인, 저장소 소유자 추가, 보안 설정 끄기)은 허용된 서명 키로 서명한
        승인(approval)이 붙어야 한다. 서명은 root 프로세스가 확인한다. API 서버는 만들어 낼 수 없다.
        """
        def approval():
            return approval_of(b)
        text = lambda k: b.get(k) if isinstance(b.get(k), str) else ""    # noqa: E731
        req = {"action": "manage", "account": who[0], "ip": self.peer(), "otp": who[1],
               "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

        def pw(value):
            return accounts.hash_password(value) if 10 <= len(value) <= 200 else None

        if path == "/manage/password":                # 자기 비밀번호: 역할과 무관하게 누구나
            if not self.recheck(acc, who[0], text("current")):
                return
            rec = pw(text("new"))
            if not rec:
                return self.send(400, {"error": "weak_password"})
            try:
                req.update(op="passwd", name=who[0], pw=rec, proof=leave_proof(text("current")))
            except (OSError, UnicodeError):
                return self.send(500, {"error": "unavailable"})
            with _lock:                 # 하던 OTP 설정에는 이제 틀린 비밀번호가 들어 있다. 처음부터 다시 하게 한다
                _otp_setup.pop(who[0], None)
            self.keep_session(acc.get(who[0]) or {}, pw=rec)
        elif path == "/manage/otp":                   # 자기 OTP 켜기: 역할과 무관하게 누구나
            now = time.time()
            if text("op") == "begin":
                # 이미 켠 계정은 OTP 로 로그인한 세션에서만 새것으로 바꾼다
                if (acc.get(who[0]) or {}).get("otp") and not who[1]:
                    return self.send(403, {"error": "otp_setup_required"})
                if not self.recheck(acc, who[0], text("current")):
                    return
                secret = accounts.new_secret()
                with _lock:
                    _otp_setup[who[0]] = (now + 600, secret, 0, text("current"))
                uri = accounts.otp_uri(who[0], secret, "Signet")
                return self.send(200, {"secret": secret, "uri": uri, "qr": qr.make(uri)})
            with _lock:
                hit = _otp_setup.get(who[0])
                if hit and (hit[0] <= now or hit[2] >= 5):
                    hit = _otp_setup.pop(who[0], None) and None
                if hit:
                    _otp_setup[who[0]] = (hit[0], hit[1], hit[2] + 1, hit[3])
            if text("op") != "confirm" or not hit:
                return self.send(400, {"error": "bad_request"})
            if not accounts.totp_match(hit[1], text("code")):
                return self.send(400, {"error": "otp_invalid"})
            with _lock:
                _otp_setup.pop(who[0], None)
            # 그사이 비밀번호가 바뀌었으면(서버 명령, 다른 기기) root 프로세스가 거부한다. 202 를 주면 켜진 줄 안다
            if not accounts.check_password(acc, who[0], hit[3]):
                return self.send(400, {"error": "bad_request"})
            try:
                req.update(op="set_otp", name=who[0], secret=hit[1], code=text("code"), proof=leave_proof(hit[3]))
            except (OSError, UnicodeError):
                return self.send(500, {"error": "unavailable"})
            self.keep_session(acc.get(who[0]) or {}, otp={"secret": hit[1]})
        elif not ADMIN["on"]:
            return self.send(404, {"error": "not_found"})
        elif not accounts.can(who[2], "accounts"):
            return self.send(403, {"error": "forbidden"})
        elif path == "/manage/accounts":
            op, name = text("op"), text("name")
            if op not in ("add", "role", "passwd", "clear_otp", "remove", "repos") or not accounts.NAME_RE.match(name):
                return self.send(400, {"error": "invalid_name" if op else "bad_request"})
            if name == who[0] and op in ("role", "remove", "passwd", "clear_otp"):
                # 자기 역할을 내리거나 자신을 지워 잠기는 일을 막는다. 자기 비밀번호·OTP 는 현재 비밀번호를
                # 확인하는 /manage/password, /manage/otp 로만 바꾼다(훔친 세션으로 계정을 아주 가져가지 못하게).
                return self.send(400, {"error": "self"})
            req.update(op=op, name=name)
            if op in ("add", "role"):
                if text("role") not in accounts.ROLES:
                    return self.send(400, {"error": "invalid_role"})
                req["role"] = text("role")
            if op == "repos":                      # 이 계정에 보일 저장소. null 이면 전부
                rp = b.get("repos")
                if rp is not None and not (isinstance(rp, list) and len(rp) <= 64 and all(
                        isinstance(x, str) and REPO_RE.match(x) for x in rp)):
                    return self.send(400, {"error": "invalid_repo"})
                req["repos"] = rp
            # 서명이 필요한 일: 계정 만들기(발급), admin 으로 올리기, 다른 admin·배포 승인자의 비밀번호·OTP 바꾸기.
            # 승인은 그 일 하나에 묶이고(명세 6.14), 비밀번호는 앱이 계산한 scrypt 기록(pw)의 해시까지 묶는다.
            if (op == "add" or (op == "role" and text("role") == "admin")
                    or (op in ("passwd", "clear_otp") and reset_needs_signature(name, acc))):
                req["approval"] = approval()
                if not req["approval"]:
                    return self.send(400, {"error": "signature_required"})
            if op in ("add", "passwd"):
                rec = b.get("pw") if accounts.valid_pw_record(b.get("pw")) else pw(text("password"))
                if not rec:
                    return self.send(400, {"error": "weak_password"})
                req["pw"] = {k: rec[k] for k in ("salt", "hash", "n", "r", "p")}
        elif path == "/manage/github":
            op = text("op")
            if op == "token":
                if not GH_TOKEN_RE.match(text("token")):
                    return self.send(400, {"error": "invalid_token"})
                req.update(op="gh_token", token=text("token"))
            elif op in ("owner_add", "owner_remove"):
                if not OWNER_RE.match(text("owner")):
                    return self.send(400, {"error": "invalid_name"})
                req.update(op=op, owner=text("owner"))
                if op == "owner_add":              # 믿는 저장소의 범위를 넓힌다: 서명한 승인이 필요하다
                    req["approval"] = approval()
                    if not req["approval"]:
                        return self.send(400, {"error": "signature_required"})
            else:
                return self.send(400, {"error": "bad_request"})
        elif path == "/manage/settings":              # 사이트 설정: 키 등록 승인, OTP 필수
            if text("key") not in ("signer_approval", "require_otp") or not isinstance(b.get("value"), bool):
                return self.send(400, {"error": "bad_request"})
            if text("key") == "signer_approval":       # 새 키는 항상 서명 승인으로 넣는다(0.13). 끌 수 없다
                return self.send(400 if b["value"] is False else 200,
                                 {"error": "fixed"} if b["value"] is False else {"status": "ok"})
            req.update(op="setting", key=text("key"), value=b["value"])
            if b["value"] is False:                # 끄는 것(느슨하게 바꾸는 것)은 서명한 승인이 필요하다
                req["approval"] = approval()
                if not req["approval"]:
                    return self.send(400, {"error": "signature_required"})
        elif path == "/manage/signers/approve":       # 대기 중인 키의 승인·거부
            if text("action") not in ("approve", "reject") or not FP_RE.match(text("fingerprint")):
                return self.send(400, {"error": "bad_request"})
            req.update(op="signer_" + text("action"), fingerprint=text("fingerprint"))
            if text("action") == "approve":        # 서명 키를 늘린다: 이미 허용된 키로 서명한 승인이 필요하다
                req["approval"] = approval()
                if not req["approval"]:
                    return self.send(400, {"error": "signature_required"})
        else:                                      # /manage/signers/remove
            if not SIGNER_RE.match(text("name")):
                return self.send(400, {"error": "invalid_name"})
            req.update(op="signer_remove", name=text("name"))
            if b.get("fingerprint") is not None:   # 이름이 같은 키가 둘일 수 있다. 앱은 고른 키의 지문을 보낸다
                if not FP_RE.match(text("fingerprint")):
                    return self.send(400, {"error": "bad_request"})
                req["fingerprint"] = text("fingerprint")
        try:
            drop(req)
        except OSError:
            drop_proof(req.get("proof"))
            return self.send(500, {"error": "unavailable"})
        return self.send(202, {"status": "accepted", "op": req["op"]})

    def do_GET(self):
        u = self.route()
        if u is None:
            return
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == UI and WEB["on"]:
            self.send_response(308)
            self.send_header("Location", UI + "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if u.path.startswith(UI + "/"):
            return self.static(u.path)
        if not u.path.startswith(PREFIX + "/"):
            return self.send(404, {"error": "not_found"})
        path = u.path[len(PREFIX):]
        self.token_account = None
        web = None if self.authed() else self.web_session()
        if path == "/web/me" and WEB["on"]:
            if not web:
                return self.send(401, {"error": "unauthorized"})
            sc = self.scope(web[0])
            # 웹 화면은 보기만 한다. 요청은 앱에서 보낸다
            return self.send(200, {"account": web[0], "role": web[2], "otp": web[1], "otp_required": otp_due(web[2]),
                                   "otp_set": bool((accounts.load().get(web[0]) or {}).get("otp")),
                                   "repos": None if sc is None else sorted(sc)})
        if web and not web[1] and path not in SETUP_GET and otp_due(web[2]):
            return self.send(403, {"error": "otp_setup_required"})
        if path.startswith("/manage/"):            # 앱의 관리 세션으로 읽는 것들
            who = self.session()
            if not who:
                return self.send(401, {"error": "session_required"})
            mine = accounts.load().get(who[0]) or {}
            need = otp_due(who[2])
            if path == "/manage/me":
                sc = self.scope(who[0])
                return self.send(200, {"account": who[0], "role": who[2], "otp": who[1], "otp_required": need,
                                       "otp_set": bool(mine.get("otp")), "repos": None if sc is None else sorted(sc),
                                       "can": {k: accounts.can(who[2], k) for k in ("redeploy", "stacks", "accounts")},
                                       "remote_admin": ADMIN["on"], "rollback": ROLLBACK["on"],
                                       "server_id": c.server_id()})
            if not who[1] and need:
                return self.send(403, {"error": "otp_setup_required"})
            if not (ADMIN["on"] and accounts.can(who[2], "accounts")):
                return self.send(403, {"error": "forbidden"})
            if path == "/manage/accounts":
                return self.send(200, {"accounts": [
                    {"name": n, "role": accounts.role_of(r), "otp": bool(isinstance(r, dict) and r.get("otp")),
                     "repos": r.get("repos") if isinstance(r, dict) and isinstance(r.get("repos"), list) else None,
                     "created_at": r.get("created_at") if isinstance(r, dict) else None, "me": n == who[0]}
                    for n, r in sorted(accounts.load().items())], "max": LIMITS["accounts"]})
            if path == "/manage/settings":
                return self.send(200, {"signer_approval": True,
                                       "require_otp": bool(require_otp())})
            return self.send(404, {"error": "not_found"})
        # 웹 세션으로는 조회만 받는다. 저장소 목록(/repos)은 스택 추가에 쓰는 것이라 주지 않는다.
        if not self.authed() and not (web and path != "/repos"):
            time.sleep(0.5)
            return self.send(401, {"error": self.token_wait() or "unauthorized"})

        # 저장소 범위를 정해 둔 계정에는 그 저장소의 스택과 그 스택의 배포·알림만 내보낸다.
        sc = self.repos = self.scope(web[0] if web else self.token_account)
        who = web[0] if web else self.token_account
        # 계정을 적어 두기 전에 등록한 기기는 예전처럼 전부 받는다
        self.role = None if who is None else accounts.role_of(accounts.load().get(who) or {"role": "viewer"})
        self.me = who
        self.full = self.role in (None, "admin")
        self.seen = None           # 보이는 스택 이름들. None 이면 전부
        if sc is not None:
            self.seen = {x.get("name") for x in (read_json("status.json") or {}).get("stacks", [])
                         if str(x.get("repo", "")).lower() in sc}

        if path == "/status":
            st = read_json("status.json")
            if st and not self.full:
                # 서버 관리에 쓰는 값은 admin 에게만: 막은 주소, 조회 토큰 상태, 백업, 업데이트, 저장소 소유자
                for k in ("github", "backups", "remote_stacks"):
                    st.pop(k, None)
                if isinstance(st.get("host"), dict):
                    for k in ("ssh_banned", "updates"):
                        st["host"].pop(k, None)
            if st and self.seen is not None:
                st["stacks"] = [x for x in st.get("stacks", []) if x.get("name") in self.seen]
                if isinstance(st.get("containers"), dict):
                    st["containers"]["unhealthy"] = []
            return self.send(200, st) if st else self.send(503, {"error": "not_ready"})

        if path == "/deploys":
            limit = clamp(q.get("limit"), 1, 200, 20)
            return self.send(200, {"deploys": [d for d in read_lines("deploys.jsonl") if self.seen is None
                                               or d.get("stack") in self.seen][-limit:][::-1]})

        if path.startswith("/deploys/"):
            want = path[len("/deploys/"):]
            for d in read_lines("deploys.jsonl"):
                if d.get("id") == want and (self.seen is None or d.get("stack") in self.seen):
                    d["log"] = read_log(want)
                    return self.send(200, d)
            return self.send(404, {"error": "not_found"})

        if path == "/repos":
            if not self.full:                  # 스택을 더하는 화면에서만 쓴다(admin)
                return self.send(403, {"error": "forbidden"})
            data = read_json("repos.json") or {"fetched_at": None, "owner": None,
                                               "error": "not_ready", "repos": []}
            st = read_json("status.json") or {}
            used = {}
            for x in st.get("stacks", []):
                used.setdefault(x.get("repo", "").lower(), []).append(
                    {"name": x.get("name"), "branch": x.get("branch")})
            if sc is not None:
                data["repos"] = [r for r in data.get("repos", []) if (r.get("full_name") or "").lower() in sc]
            for r in data.get("repos", []):
                r["stacks"] = used.get((r.get("full_name") or "").lower(), [])
            return self.send(200, data)

        if path == "/signers":
            data = read_json("signers.json") or {"signers": []}
            if not self.full:                  # 기다리는 키를 보낸 주소와 계정은 admin 에게만
                data["pending"] = [{k: v for k, v in p.items() if k not in ("ip", "account")}
                                   for p in data.get("pending") or [] if isinstance(p, dict)]
            return self.send(200, data)

        if path == "/events":
            return self.events(q)

        return self.send(404, {"error": "not_found"})

    def events(self, q):
        since = q.get("since", "")
        wait = clamp(q.get("wait"), 0, MAX_WAIT, MAX_WAIT)
        limit = clamp(q.get("limit"), 1, 500, 100)
        after = c.event_no(since)       # 이벤트 번호는 숫자로 비교한다

        seen, full = getattr(self, "seen", None), getattr(self, "full", True)
        role, me = getattr(self, "role", None), getattr(self, "me", None)
        repos = getattr(self, "repos", None) or ()

        def mine(lst):
            """역할이 받을 알림만 내보낸다(accounts.EVENT_ROLE). 범위를 정해 둔 계정에는 보이는 스택의 것만.

            요청한 주소는 admin 에게만 간다(설명 텍스트에 든 것도 뺀다). 배포 승인 대기는 승인할 수 있는 사람에게만 눈에 띄게 보낸다.
            """
            if seen is not None:
                # 방금 추가했거나 뺀 스택은 status.json 에 없다. 그 이벤트에는 저장소가 적혀 있다
                lst = [e for e in lst if e.get("stack") in seen or accounts.event_self(e, me)
                       or isinstance(e.get("repo"), str) and e["repo"].lower() in repos]
            if full:
                return lst
            out, who_ok = [], None
            for e in lst:
                if not accounts.event_for(e, role, me):
                    continue
                addr_ = e.get("ip")
                e = {k: v for k, v in e.items() if k != "ip"}
                if c.is_address(addr_) and isinstance(e.get("detail"), str):       # "local" 은 주소가 아니다
                    e["detail"] = e["detail"].replace(f"{addr_}에서 ", "").replace(addr_, "-")
                if e.get("type") == "deploy_approval_pending":
                    if who_ok is None:
                        who_ok = {x.get("name"): (x.get("approval") or {}).get("approvers")
                                  for x in (read_json("status.json") or {}).get("stacks", [])}
                    ap = who_ok.get(e.get("stack"))
                    if not (isinstance(ap, list) and me in ap):       # 승인자가 아니다: 알고만 있으면 된다
                        e["severity"] = "info"
                out.append(e)
            return out

        def fresh():
            evs = read_lines("events.jsonl")
            cursor = evs[-1]["id"] if evs else "000000"
            if q.get("tail") == "1":   # 최근 것부터 보여 줄 화면용: 마지막 limit 건과 지금 위치
                return mine(evs)[-limit:], cursor, True
            if since == "":            # 처음 연결: 과거는 건너뛰고 지금 위치만 알려 준다
                return [], cursor, True
            if after is None or after > (c.event_no(cursor) or 0):
                return mine(evs)[-limit:], cursor, True    # 번호가 아니거나 서버 기록이 초기화됨 → 처음부터 다시
            new = [e for e in evs if (c.event_no(e.get("id")) or 0) > after]
            # 걸러서 남은 것이 없으면 다음 묶음을 바로 본다. 볼 것이 뒤에 있는데 기다리게 하지 않는다.
            # 끝까지 없어도 위치는 앞으로 간다(다음 조회가 같은 이벤트를 다시 읽지 않게)
            for i in range(0, len(new), limit):
                got = mine(new[i:i + limit])
                if got:
                    return got, new[i:i + limit][-1]["id"], True
            return [], cursor, False

        evs, cursor, done = fresh()
        if not done and wait and _waiting.acquire(blocking=False):
            try:
                stamp = mtime("events.jsonl")         # seen(보이는 스택)과 이름이 겹치지 않게
                end = time.monotonic() + wait
                while time.monotonic() < end:
                    time.sleep(1)
                    m = mtime("events.jsonl")
                    if m != stamp:
                        stamp = m
                        evs, cursor, done = fresh()
                        if done:
                            break
            finally:
                _waiting.release()
        self.send(200, {"events": evs, "cursor": cursor})


def main():
    # systemd 유닛의 RuntimeDirectory= 가 주는 폴더. 없으면(손으로 띄웠거나 예전 유닛) 자기 비밀번호·OTP 를 바꾸지 못한다.
    run_dir = os.environ.get("RUNTIME_DIRECTORY", "").split(":")[0]
    if run_dir.startswith("/"):
        PROOF_DIR["path"] = run_dir
    # /etc/signet/projects.toml 의 [ops] listen = "주소:포트". 없으면 이 서버 안에서만 받는다.
    try:
        import tomllib
        with open("/etc/signet/projects.toml", "rb") as f:
            ops = tomllib.load(f).get("ops", {})
        listen = ops.get("listen", "127.0.0.1:3300")
        LIMITS.update(c.limits())
        WEB["on"] = ops.get("web") is True
        wm = ops.get("web_session_minutes")
        WEB["ttl"] = 60 * (wm if isinstance(wm, int) and not isinstance(wm, bool) and 5 <= wm <= 720 else 60)
        WEB["require_otp"] = ops.get("web_require_otp") is True
        # 웹 세션 표도 그 폴더에 둔다. 없으면 메모리에만 둔다.
        if WEB["on"] and ops.get("web_keep_sessions") is not False and run_dir.startswith("/"):
            WEB_STORE["path"] = os.path.join(run_dir, "web-sessions.json")
            n = web_store_load()
            if n:
                print(f"웹 세션 {n}개를 이어 받음", file=sys.stderr)
        ROLLBACK["on"] = ops.get("remote_rollback") is True
        ADMIN["on"] = ops.get("remote_admin", ops.get("web_admin")) is not False
        for t in ops.get("trusted_proxies", []) or []:
            try:
                TRUSTED.append(ipaddress.ip_network(t, strict=False))
            except (ValueError, TypeError):
                print(f"trusted_proxies: 주소가 아님: {t!r}", file=sys.stderr)
    except FileNotFoundError:
        listen = "127.0.0.1:3300"
    except (OSError, ValueError) as e:
        # 무엇을 꺼 두었는지 알 수 없다. 관리·되돌리기·웹은 끄고 조회만 한다
        print(f"projects.toml 을 읽지 못해 원격 관리를 끔: {e}", file=sys.stderr)
        listen = "127.0.0.1:3300"
        ADMIN["on"] = ROLLBACK["on"] = WEB["on"] = False
        WEB["require_otp"] = True           # root 프로세스도 읽지 못하면 필수로 본다(accounts.require_otp)
    host, _, port = listen.rpartition(":")
    host = os.environ.get("SIGNET_OPS_HOST", host)
    port = int(os.environ.get("SIGNET_OPS_PORT", port))
    srv = Bounded((host, port), H)
    srv.daemon_threads = True
    print(f"signet-ops 대기 중: {host}:{port}", file=sys.stderr)
    srv.serve_forever()


class Bounded(ThreadingHTTPServer):
    """동시에 붙드는 연결 수에 상한을 둔다. 넘으면 바로 닫는다(느린 연결을 많이 열어 스레드를 쌓지 못하게)."""
    MAX = 64

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.slots = threading.BoundedSemaphore(self.MAX)
        self.swept = time.monotonic()

    def service_actions(self):          # serve_forever 가 0.5초마다 부른다
        if time.monotonic() - self.swept >= 30:
            self.swept = time.monotonic()
            sweep()

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


if __name__ == "__main__":
    main()
