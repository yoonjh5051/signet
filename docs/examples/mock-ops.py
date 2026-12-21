#!/usr/bin/env python3
"""가짜 창구: 이 폴더의 응답 예시로 웹 화면을 띄워 본다. 화면 사진을 다시 찍거나 화면을 고칠 때 쓴다.

    python docs/examples/mock-ops.py            # http://127.0.0.1:8787/ops/ui/
    python docs/examples/mock-ops.py --port 9000 --role admin

진짜 서버가 아니다. 이 PC 안(127.0.0.1)에서만 듣고, 로그인은 아무 값이나 통과하며, 아무것도 바꾸지 않는다.
웹 화면의 파일은 signet-server/web 의 것을 그대로 내보내고, 진짜 창구와 같은 보안 헤더(CSP)를 붙인다.
그래서 CSP 에 걸리는 코드를 넣으면 여기서도 똑같이 걸린다.

예시의 시각은 고정된 날짜다. 기본으로는 status.json 의 generated_at 이 지금이 되도록 모든 시각을 같은
만큼 옮겨서 "2시간 전" 같은 표시가 찍을 때마다 같게 나온다(--no-shift 로 끈다).

화면 사진은 헤드리스 브라우저로 찍는다. 화면이 새 사건을 기다리는 요청을 계속 걸어 두므로 --hold 0 으로
띄워야 브라우저가 "다 그렸다"고 본다:

    python docs/examples/mock-ops.py --hold 0 --role admin
    msedge --headless=new --hide-scrollbars --window-size=1280,1100 --virtual-time-budget=5000 \
           --screenshot=web-overview.png http://127.0.0.1:8787/ops/ui/

표준 라이브러리만 쓴다.
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(HERE, "..", "..", "signet-server", "web")
API, UI = "/ops/v1", "/ops/ui"
UI_FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
            "/app.css": ("app.css", "text/css; charset=utf-8")}
# signet/serve.py 의 UI_HEADERS 와 같게 둔다.
UI_HEADERS = (
    ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store"))
ROLES = {
    "viewer": {"redeploy": False, "pause": False, "approve": False, "rollback": False, "admin": False},
    "deployer": {"redeploy": True, "pause": True, "approve": True, "rollback": False, "admin": False},
    "admin": {"redeploy": True, "pause": True, "approve": True, "rollback": True, "admin": True},
}
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$")
OPT = {"status": "status.json", "role": "deployer", "shift": timedelta(0), "hold": 25}


def load(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return json.load(f)


def shifted(obj):
    """예시 안의 모든 시각을 OPT["shift"] 만큼 옮긴 사본."""
    if isinstance(obj, dict):
        return {k: shifted(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [shifted(v) for v in obj]
    if isinstance(obj, str) and ISO_RE.match(obj) and OPT["shift"]:
        try:
            t = datetime.fromisoformat(obj.replace("Z", "+00:00")) + OPT["shift"]
        except ValueError:
            return obj
        return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return obj


def example(name):
    return shifted(load(name))


class H(BaseHTTPRequestHandler):
    server_version = "signet-mock"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s\n" % (fmt % args))

    def send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def static(self, path):
        hit = UI_FILES.get(path[len(UI):])
        if not hit:
            return self.send(404, {"error": "not_found"})
        with open(os.path.join(WEB_DIR, hit[0]), "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", hit[1])
        self.send_header("Content-Length", str(len(body)))
        for k, v in UI_HEADERS:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urlsplit(self.path)
        if u.path == UI:
            self.send_response(308)
            self.send_header("Location", UI + "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if u.path.startswith(UI + "/"):
            return self.static(u.path)
        path = u.path[len(API):] if u.path.startswith(API + "/") else ""
        q = parse_qs(u.query)
        if path == "/web/me":
            me = load("web-me.json")
            me.update({"role": OPT["role"], "can": ROLES[OPT["role"]]})
            return self.send(200, me)
        if path == "/status":
            return self.send(200, example(OPT["status"]))
        if path == "/deploys":
            return self.send(200, example("deploys.json"))
        if path.startswith("/deploys/"):
            return self.send(200, example("deploy-detail.json"))
        if path == "/signers":
            return self.send(200, example("signers.json"))
        if path == "/repos":
            return self.send(200, example("repos.json"))
        if path == "/events":
            ev = example("events.json")
            if "since" in q:        # 이어 받기: 새 사건은 없다. 진짜 창구처럼 기다렸다가 빈 답을 준다
                try:
                    wait = max(0, min(OPT["hold"], int(q.get("wait", ["0"])[0])))
                except ValueError:
                    wait = 0
                time.sleep(wait)
                return self.send(200, {"events": [], "cursor": q["since"][0]})
            return self.send(200, ev)
        return self.send(404, {"error": "not_found"})

    def do_POST(self):
        u = urlsplit(self.path)
        try:
            self.rfile.read(min(4096, int(self.headers.get("Content-Length", "0"))))
        except ValueError:
            pass
        if u.path in (API + "/web/login", API + "/web/logout"):
            return self.send(200, {})
        return self.send(404, {"error": "not_found"})       # 웹 화면은 보기만 한다. 다른 요청은 진짜 창구도 받지 않는다


def main():
    ap = argparse.ArgumentParser(description="응답 예시로 웹 화면을 띄운다 (이 PC 안에서만)")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--status", default="status.json", help="개요에 쓸 예시. /status 응답 전체가 든 파일이어야 한다")
    ap.add_argument("--role", choices=sorted(ROLES), default="deployer", help="로그인한 계정의 역할")
    ap.add_argument("--hold", type=int, default=25,
                    help="새 사건을 기다리는 요청을 붙잡아 두는 초(기본 25). 헤드리스 브라우저로 사진을 찍을 때는 0")
    ap.add_argument("--no-shift", action="store_true", help="예시의 시각을 지금에 맞춰 옮기지 않는다")
    a = ap.parse_args()
    if os.path.basename(a.status) != a.status or not os.path.isfile(os.path.join(HERE, a.status)):
        sys.exit(f"이 폴더에 없는 예시: {a.status}")
    if "generated_at" not in load(a.status):
        sys.exit(f"/status 응답 전체가 아닌 예시: {a.status}")
    OPT.update(status=a.status, role=a.role, hold=max(0, min(25, a.hold)))
    if not a.no_shift:
        at = load(a.status).get("generated_at")
        if isinstance(at, str) and ISO_RE.match(at):
            OPT["shift"] = datetime.now(timezone.utc) - datetime.fromisoformat(at.replace("Z", "+00:00"))
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    srv.daemon_threads = True
    print(f"http://127.0.0.1:{a.port}{UI}/  (Ctrl+C 로 끝낸다)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
