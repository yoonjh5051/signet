"""창구: 기록 파일을 읽어 응답한다. signet-ops 계정으로 상주.

계정이 없으면(/etc/signet/accounts.json) 조회만 받는다. 서버에 무언가를 시키는 길이 없다.

계정이 있으면 앱의 등록·로그인 요청(POST)도 받는다. 아이디·비밀번호·OTP 를 확인한 뒤
요청을 파일로 내려놓을 뿐이고, 무엇을 허락할지는 root 부품(enroll)이 다시 판단한다.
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

STATE = "/var/lib/signet/state"
ENROLL = "/var/lib/signet/enroll"
TOKENS = "/etc/signet/ops-tokens"
PREFIX = c.OPS_PREFIX
MAX_WAIT = 25
MAX_STREAMS = 16
_waiting = threading.BoundedSemaphore(MAX_STREAMS)


SESSION_TTL, SESSION_MAX = 600, 8
FAIL_WINDOW, FAIL_IP, FAIL_ACCOUNT = 600, 5, 20
FAIL_KEYS = 4096      # 틀린 시도를 세는 주소·계정의 한도
KEY_RE = re.compile(r"^(ssh-ed25519|sk-ssh-ed25519@openssh\.com) (AAAA[A-Za-z0-9+/]{40,700}={0,2})$")
SIGNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
STACK_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
SESSION_RE = re.compile(r"^Bearer (sgs_[A-Za-z0-9_-]{20,100})$")
_lock = threading.Lock()
_sessions = {}        # sha256(세션) → (만료 시각, 계정, OTP 를 확인했는지). 메모리에만 둔다 — 다시 뜨면 사라진다
_fails = {}           # "ip:…" / "acct:…" → [실패 시각]
_otp_used = {}        # 계정 → 마지막으로 받은 시간 칸 (같은 코드를 두 번 받지 않는다)
_otp_fails = {}       # 계정 → [연속으로 틀린 횟수, 잠금이 풀리는 시각, 잠근 횟수]. 비밀번호는 맞았는데 OTP 가 틀린 경우만 센다
_reported = {}        # 알린 대상 → 마지막으로 알린 시각 (같은 대상은 FAIL_WINDOW 에 한 번만 알린다)
OTP_TRIES, OTP_LOCK, OTP_LOCK_MAX = 5, 600, 86400
REPORT_AT, REPORT_MAX = 3, 30     # 이만큼 틀리면 알린다 / 한 FAIL_WINDOW 에 알리는 한도
# X-Forwarded-For 를 믿어 줄 상대(리버스 프록시). [ops] trusted_proxies 에 적은 주소가 더해진다.
TRUSTED = [ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")]


def throttled(*keys):
    now = time.time()
    with _lock:
        for k in list(_fails):
            _fails[k] = [t for t in _fails[k] if now - t < FAIL_WINDOW]
            if not _fails[k]:
                del _fails[k]
        if len(_fails) >= FAIL_KEYS and any(k not in _fails for k in keys):
            return True       # 표가 가득 차서 더 셀 수 없다. 세지 못하는 시도는 받지 않는다
        return any(len(_fails.get(k, [])) >= (FAIL_IP if k.startswith("ip:") else FAIL_ACCOUNT)
                   for k in keys)


def note_fail(*keys):
    now = time.time()
    with _lock:
        for k in keys:                # 이미 세고 있는 쪽은 표가 가득 차도 계속 센다
            if k in _fails or len(_fails) < FAIL_KEYS:
                _fails.setdefault(k, []).append(now)


def report(kind, account, ip, count):
    """틀린 시도가 쌓였음을 root 부품에 알린다(사건으로 남는다). 같은 대상은 FAIL_WINDOW 에 한 번."""
    now = time.time()
    key = f"{kind}:{account or ip}"
    with _lock:
        for k in [k for k, t in _reported.items() if now - t >= FAIL_WINDOW]:
            del _reported[k]
        if key in _reported or len(_reported) >= REPORT_MAX:
            return
        _reported[key] = now
    try:
        drop({"action": "auth_report", "kind": kind, "account": account[:32], "ip": ip, "count": count,
              "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    except OSError:
        pass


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


def key_allowed(key):
    """이미 허용 목록에 있는 키인가(그러면 조회 토큰만 다시 받는 요청이다). 읽지 못하면 아니라고 본다."""
    try:
        with open(f"{c.ETC}/allowed_signers", encoding="utf-8") as f:
            return any(key in ln.split() for ln in f if ln.strip() and not ln.startswith("#"))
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


def drop(obj):
    """요청을 root 부품이 읽는 곳에 내려놓는다. 점으로 시작하는 이름에 다 쓴 뒤 옮긴다."""
    rid = f"{int(time.time() * 1000)}-{secrets.token_hex(6)}"
    tmp = f"{ENROLL}/.{rid}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")
    os.rename(tmp, f"{ENROLL}/{rid}.json")


def tokens():
    """줄마다 '<sha256 hex> <기기 이름>'."""
    res = {}
    try:
        with open(TOKENS, encoding="utf-8") as f:
            for line in f:
                p = line.split()
                if len(p) >= 2 and not line.startswith("#"):
                    res[p[0]] = p[1]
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
    if not re.match(r"^[0-9]{1,12}-[A-Za-z0-9._-]{1,64}$", did):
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
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def authed(self):
        h = self.headers.get("Authorization", "")
        if not h.startswith("Bearer "):
            return None
        digest = hashlib.sha256(h[7:].strip().encode()).hexdigest()
        for known, device in tokens().items():
            if hmac.compare_digest(known, digest):
                return device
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
        xff = self.headers.get("X-Forwarded-For")
        if xff and any(direct.version == n.version and direct in n for n in TRUSTED):
            fwd = addr(xff.split(",")[-1])
            return str(fwd) if fwd else "?"
        return str(direct)

    def body(self):
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return None
        if not 0 < n <= 4096:
            return None
        try:
            obj = json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, OSError):
            return None
        return obj if isinstance(obj, dict) else None

    def login(self, acc, b):
        """계정 확인. OTP 는 켠 계정에만 묻는다. 통과하면 (계정 이름, OTP 를 확인했는지), 아니면 응답을 보내고 None."""
        ip = self.peer()
        name = b.get("username") if isinstance(b.get("username"), str) else ""
        keys = (rate_key(ip), f"acct:{name[:32]}")
        # 이미 등록한 기기(조회 토큰을 붙인 요청)는 계정 단위 제한에 걸리지 않는다. 남이 틀린 비밀번호를
        # 계속 보내 계정을 잠가도 주인의 기기는 로그인된다. 주소 단위 제한은 그대로 받는다.
        # 앱은 로그인할 때 자기 조회 토큰을 Authorization: Bearer sgt_… 로 같이 보낸다.
        if self.headers.get("Authorization", "").startswith("Bearer sgt_") and self.authed():
            keys = keys[:1]
        if throttled(*keys):
            self.send_response(429)
            self.send_header("Retry-After", str(FAIL_WINDOW))
            body = b'{"error": "rate_limited"}'
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return None
        if not accounts.check_password(acc, name, b.get("password")):
            note_fail(*keys)
            with _lock:
                n = max(len(_fails.get(k, [])) for k in keys)
            if n >= REPORT_AT:
                report("login", name if name in acc else "", ip, n)
            self.send(401, {"error": "invalid_credentials"})
            return None
        otp = (acc[name].get("otp") or {}).get("secret")
        if not otp:
            return name, False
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
            note_fail(*keys)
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
        return (hit[1], hit[2]) if hit else None

    def do_POST(self):
        u = urlsplit(self.path)
        path = u.path[len(PREFIX):] if u.path.startswith(PREFIX + "/") else ""
        acc = accounts.load()
        if not acc or path not in c.OPS_POST:
            self.close_connection = True          # 본문을 읽지 않고 끊는다
            return self.send(404, {"error": "not_found"})

        if path == "/session/end":
            m = SESSION_RE.match(self.headers.get("Authorization", ""))
            if m:
                with _lock:
                    _sessions.pop(hashlib.sha256(m.group(1).encode()).hexdigest(), None)
            self.close_connection = True
            return self.send(200, {"status": "ok"})

        if path.startswith("/stacks"):
            who = self.session()
            if not who:
                self.close_connection = True
                return self.send(401, {"error": "session_required"})
        b = self.body()
        if b is None:
            self.close_connection = True
            return self.send(400, {"error": "bad_request"})
        ip, at = self.peer(), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        text = lambda k: b.get(k) if isinstance(b.get(k), str) else ""    # noqa: E731

        if path == "/signers":
            got = self.login(acc, b)
            if not got:
                return
            if not SIGNER_RE.match(text("name")):
                return self.send(400, {"error": "invalid_name"})
            m = KEY_RE.match(" ".join(text("public_key").split()[:2]))
            if not m:
                return self.send(400, {"error": "invalid_key"})
            try:
                blob = base64.b64decode(m.group(2), validate=True)
            except ValueError:
                return self.send(400, {"error": "invalid_key"})
            fp = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
            token = "sgt_" + secrets.token_urlsafe(32)
            try:
                drop({"principal": text("name"), "key_type": m.group(1), "key": m.group(2),
                      "fingerprint": fp, "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                      "ip": ip, "otp": got[1], "account": got[0], "at": at})
            except OSError:
                return self.send(500, {"error": "unavailable"})
            res = {"status": "accepted", "principal": text("name"), "fingerprint": fp, "token": token}
            # 새 키가 서버의 승인을 기다리게 될 요청이면 앱에 미리 알려 준다(판단은 root 부품이 한다).
            # 승인 전에는 이 토큰으로 조회되지 않으므로, 앱이 말없이 실패한 것처럼 보이지 않게 하려는 것이다.
            if not key_allowed(m.group(2)) and accounts.signer_wait(
                    got[1], acc.get(got[0]) or {}, accounts.settings(c.ETC)["signer_requires"]):
                res["approval"] = "pending"
            return self.send(202, res)

        if path == "/session":
            got = self.login(acc, b)
            if not got:
                return
            token = "sgs_" + secrets.token_urlsafe(32)
            now = time.time()
            with _lock:
                for k in [k for k, v in _sessions.items() if v[0] <= now]:
                    del _sessions[k]
                while len(_sessions) >= SESSION_MAX:
                    del _sessions[next(iter(_sessions))]
                _sessions[hashlib.sha256(token.encode()).hexdigest()] = (now + SESSION_TTL, got[0], got[1])
            try:                                   # 저장소 목록을 새로 받아 두게 한다(실패해도 로그인은 된다)
                drop({"action": "repos_refresh", "ip": ip, "account": got[0], "at": at})
            except OSError:
                pass
            return self.send(200, {"status": "ok", "session": token, "expires_in": SESSION_TTL})

        action = {"/stacks": "stack_add", "/stacks/remove": "stack_remove",
                  "/stacks/redeploy": "stack_redeploy"}[path]
        if not STACK_RE.match(text("name")):
            return self.send(400, {"error": "invalid_name"})
        req = {"action": action, "name": text("name"), "ip": ip, "otp": who[1], "account": who[0], "at": at}
        if action == "stack_add":
            repo, branch = text("repo"), text("branch") or "main"
            if not REPO_RE.match(repo) or ".." in repo:
                return self.send(400, {"error": "invalid_repo"})
            if not BRANCH_RE.match(branch) or ".." in branch:
                return self.send(400, {"error": "invalid_branch"})
            req.update(repo=repo, branch=branch, template="compose")
        try:
            drop(req)
        except OSError:
            return self.send(500, {"error": "unavailable"})
        return self.send(202, {"status": "accepted", "action": action, "name": text("name")})

    def do_GET(self):
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if not u.path.startswith(PREFIX + "/"):
            return self.send(404, {"error": "not_found"})
        if not self.authed():
            time.sleep(0.5)
            return self.send(401, {"error": "unauthorized"})
        path = u.path[len(PREFIX):]

        if path == "/status":
            st = read_json("status.json")
            return self.send(200, st) if st else self.send(503, {"error": "not_ready"})

        if path == "/deploys":
            limit = clamp(q.get("limit"), 1, 200, 20)
            return self.send(200, {"deploys": read_lines("deploys.jsonl")[-limit:][::-1]})

        if path.startswith("/deploys/"):
            want = path[len("/deploys/"):]
            for d in read_lines("deploys.jsonl"):
                if d.get("id") == want:
                    d["log"] = read_log(want)
                    return self.send(200, d)
            return self.send(404, {"error": "not_found"})

        if path == "/repos":
            data = read_json("repos.json") or {"fetched_at": None, "owner": None,
                                               "error": "not_ready", "repos": []}
            st = read_json("status.json") or {}
            used = {}
            for x in st.get("stacks", []):
                used.setdefault(x.get("repo", "").lower(), []).append(
                    {"name": x.get("name"), "branch": x.get("branch")})
            for r in data.get("repos", []):
                r["stacks"] = used.get((r.get("full_name") or "").lower(), [])
            return self.send(200, data)

        if path == "/signers":
            return self.send(200, read_json("signers.json") or {"signers": []})

        if path == "/events":
            return self.events(q)

        return self.send(404, {"error": "not_found"})

    def events(self, q):
        since = q.get("since", "")
        wait = clamp(q.get("wait"), 0, MAX_WAIT, MAX_WAIT)
        limit = clamp(q.get("limit"), 1, 500, 100)

        def fresh():
            evs = read_lines("events.jsonl")
            cursor = evs[-1]["id"] if evs else "000000"
            if since == "":            # 처음 연결: 과거는 건너뛰고 지금 위치만 알려 준다
                return [], cursor, True
            new = [e for e in evs if e.get("id", "") > since]
            if since > cursor:         # 서버 기록이 초기화됨 → 처음부터 다시
                return evs[-limit:], cursor, True
            return new[:limit], (new[:limit][-1]["id"] if new else cursor), bool(new)

        evs, cursor, done = fresh()
        if not done and wait and _waiting.acquire(blocking=False):
            try:
                seen = mtime("events.jsonl")
                end = time.monotonic() + wait
                while time.monotonic() < end:
                    time.sleep(1)
                    m = mtime("events.jsonl")
                    if m != seen:
                        seen = m
                        evs, cursor, done = fresh()
                        if done:
                            break
            finally:
                _waiting.release()
        self.send(200, {"events": evs, "cursor": cursor})


def main():
    # /etc/signet/projects.toml 의 [ops] listen = "주소:포트". 없으면 이 서버 안에서만 받는다.
    try:
        import tomllib
        with open("/etc/signet/projects.toml", "rb") as f:
            ops = tomllib.load(f).get("ops", {})
        listen = ops.get("listen", "127.0.0.1:3300")
        for t in ops.get("trusted_proxies", []) or []:
            try:
                TRUSTED.append(ipaddress.ip_network(t, strict=False))
            except (ValueError, TypeError):
                print(f"trusted_proxies: 주소가 아님: {t!r}", file=sys.stderr)
    except (OSError, ValueError):
        listen = "127.0.0.1:3300"
    host, _, port = listen.rpartition(":")
    host = os.environ.get("SIGNET_OPS_HOST", host)
    port = int(os.environ.get("SIGNET_OPS_PORT", port))
    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    print(f"signet-ops 대기 중: {host}:{port}", file=sys.stderr)
    srv.serve_forever()


if __name__ == "__main__":
    main()
