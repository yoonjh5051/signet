"""계정: 앱(signet-client)이 서명 키를 등록하고 스택을 관리할 때 확인하는 아이디·비밀번호·OTP.

계정은 서버에서 root 가 명령으로 만든다(signet add-account, signet set-otp). API 서버는 이 파일을
읽기만 한다. 계정이 하나도 없으면 API 서버는 조회만 받는다.

    /etc/signet/accounts.json   root:signet-ops 640
    {"accounts": {"<이름>": {"pw": {"salt": hex, "hash": hex, "n": 32768, "r": 8, "p": 1},
                             "otp": {"secret": base32, "enabled_at": "…"} 또는 null,
                             "role": "viewer" | "deployer" | "admin" (없으면 admin),
                             "created_at": "…"}}}

비밀번호는 scrypt 로, OTP 는 RFC 6238(SHA-1, 30초, 6자리)로 다룬다. 표준 라이브러리만 쓴다.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import struct
import threading
import time
import unicodedata

FILE = "/etc/signet/accounts.json"
NAME_RE = re.compile(r"^[a-z][a-z0-9._-]{0,31}\Z")
PW_MIN, PW_MAX = 10, 256
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
MAXMEM = 96 * 1024 * 1024
STEP, DIGITS, WINDOW = 30, 6, 1
_scrypt_lock = threading.Lock()         # 한 번에 32MB 를 쓴다 — 동시에 여러 개 돌리지 않는다
_DUMMY = {"salt": "00" * 16, "hash": "00" * 32, **SCRYPT}


MAX_ACCOUNTS = 16

# 역할. 뒤로 갈수록 할 수 있는 일이 는다.
#   viewer    조회만 (앱은 조회 토큰을 키 등록으로 받으므로, viewer 는 조회 토큰을 따로 받은 기기나 웹 화면에서 본다)
#   deployer  + 자기 서명 키 등록, 재배포 요청
#   admin     + 스택 추가·제외
ROLES = ("viewer", "deployer", "admin")
ADMIN_OTP = True     # admin 계정은 서버 설정과 상관없이 OTP 를 확인한 세션에서만 일한다(API 서버와 root 프로세스 둘 다)


def otp_due(role, site_required):
    """그 역할의 계정이 OTP 를 확인한 세션이어야 일할 수 있는가."""
    return bool(site_required) or (ADMIN_OTP and role == "admin")


NEEDS = {"signer": "deployer", "redeploy": "deployer", "stacks": "admin", "accounts": "admin"}
ROLE_KO = {"viewer": "조회", "deployer": "배포", "admin": "관리"}


def role_of(rec):
    """계정 기록의 역할. role 이 없는 기록은 admin 이다(역할이 생기기 전에 만든 계정은 전부 할 수 있었다).

    모르는 값은 가장 낮은 viewer 로 읽는다.
    """
    r = rec.get("role") if isinstance(rec, dict) else None
    if r is None:
        return "admin"
    return r if r in ROLES else "viewer"


def can(role, what):
    """그 역할이 what("signer" | "redeploy" | "stacks")을 할 수 있는가."""
    need = NEEDS.get(what)
    return need is not None and role in ROLES and ROLES.index(role) >= ROLES.index(need)
REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}\Z")


# 알림을 받을 가장 낮은 역할. "그 알림을 받고 할 수 있는 일이 있는 사람"에게만 보낸다.
# 여기에 없는 종류는 admin 에게만 간다(새 알림을 더하다가 모두에게 새지 않게).
EVENT_ROLE = {
    # 배포와 배포 조작, 스택 구성, 서비스 상태: 보는 사람 모두
    "commit_seen": "viewer", "deploy_started": "viewer", "deploy_retry": "viewer", "deploy_observed": "viewer",
    "deploy_succeeded": "viewer", "deploy_failed": "viewer", "deploy_rejected": "viewer", "deploy_skipped": "viewer",
    "deploy_rollback": "viewer", "signature_rejected": "viewer", "non_fast_forward": "viewer",
    "stack_paused": "viewer", "stack_resumed": "viewer", "stack_rejected": "viewer", "rollback_rejected": "viewer",
    "deploy_approval_pending": "viewer", "deploy_approved": "viewer", "deploy_approval_declined": "viewer",
    "approval_rejected": "viewer", "stack_added": "viewer", "stack_removed": "viewer",
    "stack_cleaned": "viewer", "stack_cleanup_failed": "viewer", "history_accepted": "viewer",
    "container_unhealthy": "viewer", "container_recovered": "viewer",
    "watch_failed": "viewer", "watch_recovered": "viewer",
    # 이력 이어 받기를 요청했다: 스택 요청을 하는 사람부터
    "history_accept_requested": "deployer",
    # 서명 키가 늘거나 줄었다: 커밋에 서명하는 사람부터
    "signer_added": "deployer", "signer_removed": "deployer",
}
# 자기 계정에 생긴 일은 역할과 무관하게 본인에게 간다(계정이 털린 것을 본인이 가장 먼저 알아챈다)
# admin_rejected 의 account 는 요청한 사람이다. 자기 비밀번호·OTP 를 바꾸는 요청이 거부된 것을 본인이 알아야 한다
EVENT_SELF = ("account_changed", "login_failed", "otp_failed", "admin_rejected")


def event_self(e, me):
    """그 계정 자신에게 생긴 일인가. 역할과 저장소 범위에 상관없이 본인에게 간다."""
    return bool(me) and e.get("type") in EVENT_SELF and e.get("account") == me


def event_for(e, role, me=None):
    """이 알림이 그 역할의 계정에 가는가. role 이 None 이면 전부(계정을 적어 두기 전에 등록한 기기)."""
    if role is None or role == "admin":
        return True
    kind = e.get("type")
    if event_self(e, me):
        return True
    need = EVENT_ROLE.get(kind) if isinstance(kind, str) else None
    return need is not None and ROLES.index(role) >= ROLES.index(need)


def scope_of(rec):
    """이 계정에 보이는 저장소. None 이면 전부다. admin 은 항상 전부 본다.

    기록의 repos 는 "소유자/저장소" 목록이다. 나중에 저장소마다 다른 권한을 주게 되면 같은 자리에
    {"소유자/저장소": 권한} 형식으로 넓힌다(목록은 "보인다"로 읽는다).
    """
    if role_of(rec) == "admin" or not isinstance(rec, dict):
        return None
    r = rec.get("repos")
    if isinstance(r, dict):
        r = list(r)
    if not isinstance(r, list):
        return None
    return {x.lower() for x in r if isinstance(x, str)}


def sees(rec, repo):
    sc = scope_of(rec)
    return sc is None or (isinstance(repo, str) and repo.lower() in sc)


SECRET_RE = re.compile(r"^[A-Z2-7]{16,64}\Z")


def valid_pw_record(rec):
    """앱이 계산해 넘긴 비밀번호 해시(서명이 비밀번호에 묶이는 요청)를 받아도 되는지. API 서버가 감당할 크기만 받는다."""
    try:
        return (isinstance(rec, dict) and rec["n"] in (2 ** 14, 2 ** 15, 2 ** 16)       # 2^17 은 MAXMEM 을 넘어 로그인할 수 없다
                and rec["r"] == 8 and rec["p"] == 1
                and isinstance(rec["salt"], str) and re.fullmatch(r"(?:[0-9a-f]{2}){16,64}", rec["salt"])
                and isinstance(rec["hash"], str) and re.fullmatch(r"[0-9a-f]{64}", rec["hash"]) is not None)
    except (KeyError, TypeError):
        return False


def load(path=None):
    try:
        with open(path or FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    acc = data.get("accounts") if isinstance(data, dict) else None
    return {k: v for k, v in (acc or {}).items()
            if isinstance(k, str) and NAME_RE.match(k) and isinstance(v, dict)}


def save(accounts, path=None, gid=None):
    """root 가 부른다. 임시 파일에 쓰고 바꿔치기한다."""
    path = path or FILE
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"accounts": accounts}, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.chmod(tmp, 0o640)
    if gid is not None:
        os.chown(tmp, 0, gid)
    os.replace(tmp, path)


def _derive(password, rec):
    pw = unicodedata.normalize("NFC", password).encode("utf-8")
    with _scrypt_lock:
        return hashlib.scrypt(pw, salt=bytes.fromhex(rec["salt"]), n=int(rec["n"]), r=int(rec["r"]),
                              p=int(rec["p"]), maxmem=MAXMEM, dklen=32)


def hash_password(password):
    if not isinstance(password, str) or not PW_MIN <= len(password) <= PW_MAX:
        raise ValueError(f"비밀번호는 {PW_MIN}자 이상이어야 합니다.")
    rec = {"salt": os.urandom(16).hex(), **SCRYPT}
    rec["hash"] = _derive(password, rec).hex()
    return rec


def check_password(accounts, name, password):
    """없는 계정도 같은 시간을 쓴다."""
    rec = (accounts.get(name) or {}).get("pw") if isinstance(name, str) else None
    ok = isinstance(rec, dict)
    if not isinstance(password, str) or len(password) > PW_MAX:
        password, ok = "", False
    try:
        got = _derive(password, rec if ok else _DUMMY)
        want = bytes.fromhex((rec if ok else _DUMMY)["hash"])
    except (KeyError, ValueError, TypeError):
        return False
    return hmac.compare_digest(got, want) and ok


def new_secret():
    return base64.b32encode(os.urandom(20)).decode()


def totp_at(secret, step):
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    return f"{(struct.unpack('>I', mac[off:off + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS:0{DIGITS}d}"


def totp_match(secret, code, after=0, now=None):
    """맞으면 그 시간 칸 번호, 아니면 0. after 이하의 칸은 받지 않는다(같은 코드 재사용 방지)."""
    if not isinstance(code, str):
        return 0
    code = code.replace(" ", "")
    if not re.fullmatch(rf"[0-9]{{{DIGITS}}}", code):
        return 0
    cur = int((time.time() if now is None else now) // STEP)
    hit = 0
    for step in range(cur - WINDOW, cur + WINDOW + 1):
        try:
            same = hmac.compare_digest(totp_at(secret, step), code)
        except (ValueError, TypeError):
            return 0
        if same and step > after and not hit:
            hit = step
    return hit


def otp_uri(name, secret, issuer="signet"):
    from urllib.parse import quote
    return (f"otpauth://totp/{quote(issuer)}:{quote(name)}?secret={secret}"
            f"&issuer={quote(issuer)}&algorithm=SHA1&digits={DIGITS}&period={STEP}")


def settings(etc="/etc/signet"):
    """계정에 관한 사이트 설정. 지금은 OTP 필수 여부뿐이다(앱의 설정 탭에서 고르고 root 프로세스가 settings.json 에 쓴다).

    새 서명 키는 첫 키를 빼고 전부 이미 허용된 키의 서명 승인으로 들어간다(0.13). 예전의
    [accounts] signer_requires = "otp"(OTP 만으로 바로 허용)와 관리 화면의 계정 요청(web_requests,
    default_role, web_roles)은 더 읽지 않는다.
    """
    return {"require_otp": site_settings(etc).get("require_otp")}


def require_otp(etc="/etc/signet", ops_value=None):
    """서버 전체가 OTP 필수인가. settings.json 에 고른 값이 있으면 그것, 없으면 [ops] web_require_otp.

    API 서버와 root 프로세스가 둘 다 이것으로 본다. ops_value: 이미 읽어 둔 [ops] web_require_otp 값(API 서버는 시작할 때
    읽은 값을 넘긴다). None 이면 etc/projects.toml 에서 읽는다. 그 파일이 없으면 꺼짐, 있는데 읽지 못하면 켜짐으로 본다.
    """
    v = site_settings(etc).get("require_otp")
    if v is not None:
        return v
    if ops_value is None:
        import tomllib
        try:
            with open(f"{etc}/projects.toml", "rb") as f:
                ops = tomllib.load(f).get("ops")
        except FileNotFoundError:
            return False
        except (OSError, ValueError):
            return True
        ops_value = isinstance(ops, dict) and ops.get("web_require_otp") is True
    return ops_value is True


def site_settings(etc="/etc/signet"):
    """웹 설정 탭에서 고른 값(root 프로세스가 settings.json 에 쓴다). 아는 키와 값만 읽는다."""
    try:
        with open(f"{etc}/settings.json", encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    if isinstance(d, dict):
        if isinstance(d.get("require_otp"), bool):
            out["require_otp"] = d["require_otp"]
    return out

