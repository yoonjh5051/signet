"""조회 창구: 기록 파일을 읽어 응답한다. 읽기 전용, signet-ops 계정으로 상주.

여기에는 서버에 무언가를 시키는 길이 없다. GET 만 받는다.
"""
import hashlib
import hmac
import json
import re
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

STATE = "/var/lib/signet/state"
TOKENS = "/etc/signet/ops-tokens"
PREFIX = "/ops/v1"
MAX_WAIT = 25
MAX_STREAMS = 16
_waiting = threading.BoundedSemaphore(MAX_STREAMS)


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
        sys.stderr.write("%s %s\n" % (self.headers.get("X-Forwarded-For", "-") if
                                      getattr(self, "headers", None) else "-", fmt % args))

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
            listen = tomllib.load(f).get("ops", {}).get("listen", "127.0.0.1:3300")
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
