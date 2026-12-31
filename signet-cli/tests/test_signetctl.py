"""signetctl 을 명세(docs/ops-api-spec.md)대로 답하는 가짜 API 서버에 붙여 돌려 본다. 표준 라이브러리만 쓴다."""
import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import signetctl as cli  # noqa: E402

EXAMPLES = os.path.join(HERE, "..", "..", "docs", "examples")
TOKEN = "sgt_" + "t" * 43
SESSION = "sgs_" + "s" * 43
PW = "correct horse battery"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJ8l2xkP3mZr0e1yXx0X0m4m0m0m0m0m0m0m0m0m0m0m"
SHA = "c" * 40


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def example(name):
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as f:
        return json.load(f)


class Fake(BaseHTTPRequestHandler):
    """요청을 적어 두고, 명세에 있는 응답만 돌려준다."""
    protocol_version = "HTTP/1.1"
    state = None        # 테스트마다 새로 넣는다

    def log_message(self, *a):
        pass

    def reply(self, code, obj, headers=()):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def note(self, body=None):
        self.state["seen"].append({"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"),
                                   "body": body})

    def do_GET(self):
        s = self.state
        self.note()
        if self.path.startswith("/moved/"):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if not self.path.startswith("/ops/v1/"):
            return self.reply(404, {"error": "not_found"})
        path = self.path[len("/ops/v1"):]
        if s.get("down"):                           # 등록은 받았는데 그 뒤로 닿지 않는다
            return self.reply(502, {})
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self.reply(401, {"error": s.get("token_error", "unauthorized")})
        if path == "/status":
            return self.reply(200, s["status"])
        if path.startswith("/deploys?"):
            return self.reply(200, example("deploys.json"))
        if path.startswith("/deploys/"):
            return self.reply(200, s["detail"]) if path == "/deploys/" + s["detail"]["id"] else self.reply(404, {"error": "not_found"})
        if path == "/signers":
            return self.reply(200, s["signers"])
        if path == "/events" or path.startswith("/events?"):
            return self.events(parse_qs(urlsplit(path).query))
        return self.reply(404, {"error": "not_found"})

    def events(self, q):
        """4절: since 없이 처음 오면 지금 위치만, tail=1 이면 마지막 limit 건도, since 가 있으면 그 뒤의 것만.

        state["follow"] 에 이어 받기 요청마다 낼 것을 차례로 넣어 둘 수 있다:
        상태 코드(오류), "drop"(답 없이 연결을 끊는다), 이벤트 dict(새로 생긴 이벤트).
        """
        s = self.state
        script = s.get("follow")
        if "since" in q and script:
            step = script.pop(0)
            if step == "drop":
                self.close_connection = True
                return
            if isinstance(step, int):
                if step >= 500:                     # 앞단 프록시의 502 처럼 JSON 이 아닌 본문
                    raw = b"<html>bad gateway</html>"
                    self.send_response(step)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                return self.reply(step, {"error": {401: "unauthorized", 403: "forbidden"}.get(step, "bad_request")})
            s.setdefault("new_events", []).append(step)
        evs = example("events.json")["events"] + s.get("new_events", [])
        cursor = evs[-1]["id"]
        limit = int(q.get("limit", ["100"])[0])
        if q.get("tail") == ["1"]:
            return self.reply(200, {"events": evs[-limit:], "cursor": cursor})
        if "since" not in q:
            return self.reply(200, {"events": [], "cursor": cursor})
        since = q["since"][0]
        if not since.isdigit() or int(since) > int(cursor):     # 기록이 초기화됨 → 처음부터 다시
            return self.reply(200, {"events": evs[-limit:], "cursor": cursor})
        new = [e for e in evs if int(e["id"]) > int(since)][:limit]
        return self.reply(200, {"events": new, "cursor": new[-1]["id"] if new else cursor})

    def login(self, b):
        """5절·6.1절의 순서: 비밀번호 → (켰으면) OTP."""
        s = self.state
        if b.get("username") != "alice" or b.get("password") != PW:
            self.reply(401, {"error": "invalid_credentials"})
            return False
        if s.get("otp"):
            if "otp" not in b:
                self.reply(401, {"error": "otp_required"})
                return False
            if b["otp"] != s["otp"]:
                self.reply(401, {"error": "otp_invalid"})
                return False
        return True

    def do_POST(self):
        s = self.state
        n = int(self.headers.get("Content-Length") or 0)
        try:
            b = json.loads(self.rfile.read(n).decode()) if 0 < n <= 4096 else None
        except ValueError:
            b = None
        self.note(b)
        path = self.path[len("/ops/v1"):] if self.path.startswith("/ops/v1/") else ""
        if path == "/session/end":
            s["ended"] = self.headers.get("Authorization") == f"Bearer {SESSION}"
            return self.reply(200, {"status": "ok"})
        if not isinstance(b, dict):
            return self.reply(400, {"error": "bad_request"})
        if path == "/signers/check":
            if s.get("old_server"):
                return self.reply(404, {"error": "not_found"})
            if b.get("username") != "alice" or b.get("password") != PW:
                return self.reply(401, {"error": "invalid_credentials"})
            return self.reply(200, {"name": b.get("name"), "in_use": b.get("name") in s.get("devices", ()),
                                    "pending": False, "same_key": b.get("public_key") in s.get("allowed", ()),
                                    "server_id": "ab" * 16, **({"key_name": s["key_name"]} if s.get("key_name") else {})})
        if path == "/signers":
            if not self.login(b):
                return
            if not cli.KEY_RE.match(b.get("public_key") or ""):
                return self.reply(400, {"error": "invalid_key"})
            if s.get("revoked"):
                return self.reply(400, {"error": "key_revoked"})
            if s.get("refuse"):                     # 받았다고 답하지만 root 프로세스가 거부하는 요청(이름이나 승인의 기한이 틀렸다)
                return self.reply(202, {"status": "accepted", "principal": b["name"], "fingerprint": "SHA256:abc", "token": "sgt_" + "n" * 43})
            s["signers"] = {"signers": [{"principal": b["name"], "key_type": "ssh-ed25519", "fingerprint": "SHA256:abc", "comment": ""}]}
            res = {"status": "accepted", "principal": b["name"], "fingerprint": "SHA256:abc", "token": TOKEN}
            if s.get("approval"):
                res["approval"] = "pending"
            return self.reply(202, res)
        if path == "/session":
            if s.get("locked"):
                return self.reply(429, {"error": "otp_locked"}, [("Retry-After", "1200")])
            if not self.login(b):
                return
            return self.reply(200, {"status": "ok", "session": SESSION, "expires_in": 600, "account": "alice", "role": "deployer",
                                    "can": {"signer": True, "redeploy": True, "stacks": False},
                                    "otp_setup_required": bool(s.get("otp_setup"))})
        if path in ("/stacks/pause", "/stacks/resume", "/stacks/redeploy", "/deploys/approve"):
            if self.headers.get("Authorization") != f"Bearer {SESSION}":
                return self.reply(401, {"error": "session_required"})
            if s.get("forbidden"):
                return self.reply(403, {"error": "forbidden"})
            return self.reply(202, {"status": "accepted", "name": b.get("name")})
        return self.reply(404, {"error": "not_found"})


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        status = example("status.json")
        self.state = Fake.state = {"seen": [], "status": status, "signers": example("signers.json"),
                                   "detail": example("deploy-detail.json")}
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_port}/ops/v1"
        self.cfg = os.path.join(self.tmp.name, "cfg", "config.json")
        saved = {k: os.environ.get(k) for k in ("SIGNETCTL_CONFIG", "SIGNET_SERVER", "SIGNET_TOKEN", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in saved.items()])
        os.environ["SIGNETCTL_CONFIG"] = self.cfg
        os.environ.pop("SIGNET_SERVER", None)
        os.environ.pop("SIGNET_TOKEN", None)
        self.pub = os.path.join(self.tmp.name, "id_ed25519.pub")
        write(self.pub, KEY + " me@pc\n")
        self.answers, self.secrets, self.asked = [], [], []
        orig = (cli.ask, cli.ask_secret, cli.time.sleep)
        self.addCleanup(lambda: (setattr(cli, "ask", orig[0]), setattr(cli, "ask_secret", orig[1]), setattr(cli.time, "sleep", orig[2])))
        cli.ask = lambda prompt: (self.asked.append(prompt), self.answers.pop(0))[1]
        cli.ask_secret = lambda prompt: (self.asked.append(prompt), self.secrets.pop(0))[1]
        self.slept, self.sleep_limit = [], None
        cli.time.sleep = self.fake_sleep

    def fake_sleep(self, seconds):
        """기다리지 않고 적어 두기만 한다. sleep_limit 번째에서 Ctrl+C 를 누른 것처럼 끝낸다(--follow 를 멈추려고)."""
        self.slept.append(seconds)
        if self.sleep_limit and len(self.slept) >= self.sleep_limit:
            raise KeyboardInterrupt

    def enrolled(self):
        cli.save_config({"server": self.base, "token": TOKEN, "name": "dev-pc", "account": "alice", "key": self.pub})

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def posts(self, path):
        return [x for x in self.state["seen"] if x["method"] == "POST" and x["path"] == "/ops/v1" + path]

    # ── 조회 ──
    def test_status(self):
        self.enrolled()
        code, out, err = self.run_cli("status")
        self.assertEqual((code, err), (0, ""))
        for st in self.state["status"]["stacks"]:
            self.assertIn(st["name"], out)
        self.assertIn("signet 0.12.0", out)
        self.assertIn("확인됨 (alice)", out)                          # signature.status 와 principal
        self.state["status"]["stacks"][1]["host"] = "git.example.com:2222"
        self.assertIn("git.example.com:2222/", self.run_cli("status")[1])  # GitHub 밖의 저장소는 호스트를 붙인다
        self.state["status"]["stacks"][1]["host"] = None
        self.assertNotIn("받지 못하고", out)
        self.state["status"]["stacks"][1]["watch_error"] = {"since": "2026-12-24T00:00:00Z", "reason": "조회 실패: 배포 키가 거부됨"}
        self.assertIn("새 커밋을 받지 못하고 있습니다. 조회 실패: 배포 키가 거부됨", self.run_cli("status")[1])
        del self.state["status"]["stacks"][1]["watch_error"]
        self.assertIn("오래됐습니다", out)                            # 예시의 generated_at 은 지난 시각이다
        self.state["status"]["generated_at"] = cli.time.strftime("%Y-%m-%dT%H:%M:%SZ", cli.time.gmtime())
        self.assertNotIn("오래됐습니다", self.run_cli("status")[1])
        code, out, _ = self.run_cli("status", "--json")
        self.assertEqual(json.loads(out), self.state["status"])
        self.assertTrue(all(x["auth"] == f"Bearer {TOKEN}" for x in self.state["seen"]))

    def test_other_views(self):
        self.enrolled()
        code, out, _ = self.run_cli("deploys", "--limit", "5")
        self.assertEqual(code, 0)
        self.assertIn(example("deploys.json")["deploys"][0]["id"], out)
        self.assertEqual(self.state["seen"][-1]["path"], "/ops/v1/deploys?limit=5")
        code, out, _ = self.run_cli("deploy", self.state["detail"]["id"])
        self.assertEqual(code, 0)
        self.assertIn(self.state["detail"]["stack"], out)
        code, out, _ = self.run_cli("events")
        self.assertEqual(code, 0)
        self.assertIn(example("events.json")["events"][0]["title"], out)
        code, out, _ = self.run_cli("signers")
        self.assertIn(example("signers.json")["signers"][0]["fingerprint"], out)
        code, _, err = self.run_cli("deploy", "../status")           # 경로로 읽힐 id 는 보내지 않는다
        self.assertEqual(code, 1)
        self.assertNotIn("/ops/v1/deploys/..", [x["path"] for x in self.state["seen"]][-1])

    def test_events(self):
        """since 없는 첫 요청에 서버는 빈 목록을 준다. tail=1 로 최근 것을 받아야 보인다."""
        self.enrolled()
        code, out, _ = self.run_cli("events", "--limit", "1")
        self.assertEqual(code, 0)
        self.assertEqual(self.state["seen"][-1]["path"], "/ops/v1/events?wait=0&tail=1&limit=1")
        self.assertIn(example("events.json")["events"][-1]["title"], out)
        self.assertNotIn(example("events.json")["events"][0]["title"], out)
        code, out, _ = self.run_cli("events", "--json")
        self.assertEqual(json.loads(out), example("events.json"))

    def test_events_follow(self):
        """이어 받기: 받은 cursor 를 since 로 보낸다. 끊김과 5xx 는 간격을 늘려 다시, 성공하면 처음 간격으로, 4xx 는 멈춘다."""
        self.enrolled()
        first = {"id": "000005", "at": "2026-12-19T07:00:00Z", "severity": "critical", "type": "deploy_failed",
                 "title": "shop: 배포 실패", "detail": "build"}
        self.state["follow"] = [502, "drop", 503, first, 500, 403]
        code, out, err = self.run_cli("events", "--follow")
        self.assertEqual(code, 1)
        self.assertIn("할 수 없는 일", err)                          # 403 은 다시 받지 않는다
        self.assertIn(example("events.json")["events"][0]["title"], out)
        self.assertIn("shop: 배포 실패", out)
        self.assertEqual(self.slept, [5, 10, 20, 5])                   # 새 이벤트를 받은 뒤 간격이 처음으로
        follows = [x["path"] for x in self.state["seen"] if "since=" in x["path"]]
        self.assertEqual(follows[0], "/ops/v1/events?wait=25&since=000004")
        self.assertEqual(follows[-1], "/ops/v1/events?wait=25&since=000005")
        self.assertEqual(out.count("shop: 배포 실패"), 1)             # 같은 이벤트를 두 번 내지 않는다
        # 새 이벤트가 없으면 빈 답과 같은 cursor 가 온다. Ctrl+C 로 끝낸다
        self.slept, self.sleep_limit = [], 2
        self.state["new_events"] = []
        code, out, _ = self.run_cli("events", "--follow", "--json")
        self.assertEqual(code, 130)
        self.assertIn(example("events.json")["events"][0]["title"], out)  # --follow 는 --json 이어도 텍스트로 낸다
        self.assertEqual(self.slept, [1, 1])                           # 바로 빈 답이 오면 1초 쉬고 다시
        follows = [x["path"] for x in self.state["seen"] if "since=" in x["path"]]
        self.assertEqual(follows[-2:], ["/ops/v1/events?wait=25&since=000004"] * 2)

    def test_unknown_deploy(self):
        self.enrolled()
        code, _, err = self.run_cli("deploy", "1797682463-nope")
        self.assertEqual(code, 1)
        self.assertIn("배포 기록이 없습니다", err)

    def test_new_token_answers_are_shown_as_they_are(self):
        """새 토큰이 유효했는데 다른 이유로 실패했으면 그 이유를 보인다. 옛 토큰의 401 로 다시 등록하라고 하지 않는다."""
        new = {"server": self.base, "token": TOKEN, "name": "dev-pc"}
        saved = {"server": self.base, "token": "sgt_" + "o" * 43, "next": dict(new, at=1)}
        cli.save_config(saved)
        code, _, err = self.run_cli("deploy", "1797682463-nope")
        self.assertEqual(code, 1)
        self.assertIn("배포 기록이 없습니다", err)
        self.assertEqual(json.loads(read(self.cfg)), new)              # 유효한 토큰이다
        cli.save_config(dict(saved, next=dict(new, token="sgt_" + "n" * 43)))
        self.assertIn("유효하지 않습니다", self.run_cli("status")[2])      # 둘 다 모르는 토큰
        self.state["token_error"] = "signer_pending"
        self.assertIn("승인을 기다리고", self.run_cli("status")[2])
        self.state.pop("token_error")
        orig = cli.call
        self.addCleanup(setattr, cli, "call", orig)

        def call(base, method, path, body=None, bearer=None, timeout=30):
            if bearer == TOKEN:
                raise cli.Api(503, "not_ready")
            return orig(base, method, path, body, bearer, timeout)
        cli.call = call
        cli.save_config(saved)
        self.assertIn("첫 수집 전", self.run_cli("status")[2])
        self.assertEqual(json.loads(read(self.cfg)), saved)

    def test_renewal_at_another_server(self):
        """다른 서버에서 토큰을 다시 받다가 확인하지 못했다. 그쪽이 받아 주면 옮기고, 아니면 쓰던 서버를 계속 쓴다."""
        other = self.base.replace("127.0.0.1", "localhost")
        new = {"server": other, "token": TOKEN, "name": "dev-pc"}
        saved = {"server": self.base, "token": TOKEN, "name": "old", "next": dict(new, token="sgt_" + "n" * 43, at=int(cli.time.time()))}
        cli.save_config(saved)
        self.assertEqual(self.run_cli("status")[0], 0)                  # 아직 유효하지 않는다
        self.assertEqual(json.loads(read(self.cfg)), saved)
        saved["next"]["token"] = TOKEN
        cli.save_config(saved)
        os.environ["SIGNET_SERVER"] = self.base
        self.assertEqual(self.run_cli("status")[0], 0)                  # 주소를 정해 부르면 그 서버만
        self.assertEqual(json.loads(read(self.cfg)), saved)
        os.environ.pop("SIGNET_SERVER")
        cli.save_config(dict(saved, next=dict(saved["next"], at=1)))    # 하루가 지났다
        self.run_cli("status")
        self.assertEqual(json.loads(read(self.cfg))["server"], self.base)
        cli.save_config(saved)
        code, _, err = self.run_cli("status")
        self.assertEqual((code, json.loads(read(self.cfg))), (0, new))
        self.assertIn(other, err)

    def test_cut_error_body(self):
        """프록시가 오류 본문을 보내다 끊어도 상태 코드로 다룬다(--follow 가 죽지 않게)."""
        self.enrolled()

        class Cut(io.BytesIO):
            def read(self, *a):
                raise cli.http.client.IncompleteRead(b"")

        class Opener:
            def open(self, req, timeout=None):
                raise cli.urllib.error.HTTPError(req.full_url, 502, "x", {}, Cut())
        self.addCleanup(setattr, cli, "LOCAL_OPENER", cli.LOCAL_OPENER)
        cli.LOCAL_OPENER = Opener()
        code, _, err = self.run_cli("status")
        self.assertEqual(code, 1)
        self.assertIn("502", err)

    def test_this_pc_is_not_reached_through_a_proxy(self):
        """http_proxy 가 있어도 이 PC 의 평문 API 서버로 가는 토큰을 프록시에 넘기지 않는다."""
        import subprocess
        self.enrolled()
        env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "no_proxy")}
        env.update(http_proxy="http://127.0.0.1:9", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run([sys.executable, cli.__file__, "status"], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))

    def test_step_marks_survive_the_code_page(self):
        """✓ 를 적지 못하는 출력(한국어 Windows 에서 파일로 보낼 때)에서도 된 단계와 안 된 단계가 갈린다."""
        for enc, want in (("cp949", ("성공", "실패")), ("utf-8", ("✓", "✗"))):
            with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding=enc)):
                got = cli.mark(True), cli.mark(False)
            self.assertEqual(got, want)

    def test_no_server_and_bad_token(self):
        code, _, err = self.run_cli("status")
        self.assertEqual(code, 1)
        self.assertIn("enroll", err)
        cli.save_config({"server": self.base, "token": "sgt_" + "x" * 43})
        self.state["token_error"] = "signer_pending"
        code, _, err = self.run_cli("status")
        self.assertEqual(code, 1)
        self.assertIn("승인", err)

    def test_server_text_is_not_sent_to_the_terminal_raw(self):
        self.enrolled()
        self.state["status"]["stacks"][0]["github_tip_subject"] = "x"
        self.state["status"]["server_name"] = "ho\x1b[31mme\x07"
        self.state["detail"]["log"] = "12:00:00 ok\n12:00:01 \x1b]0;title\x07 \x1b[2J done\r\n"
        _, out, _ = self.run_cli("status")
        self.assertNotIn("\x1b", out)
        _, out, _ = self.run_cli("deploy", self.state["detail"]["id"])
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertNotIn("\r", out)
        self.assertIn("12:00:00 ok\n", out)
        # 표 밖에 따로 찍는 값(결과, 커밋, 걸린 시간, 컨테이너 수)도 거른다
        self.state["detail"].update(result="\x1b[2Jok", commit="\x1b[31mabc", steps=[{"name": "빌드", "ok": True, "seconds": "\x1b[1m3"}])
        self.state["status"]["containers"] = {"total": 2, "running": "\x1b[5m2", "unhealthy": []}
        for argv in (("deploy", self.state["detail"]["id"]), ("status",)):
            _, out, _ = self.run_cli(*argv)
            self.assertNotIn("\x1b", out, argv)

    def test_json_output_keeps_the_terminal_safe(self):
        """--json 은 서버의 응답을 그대로 내되, 터미널을 움직이거나 보이는 텍스트를 바꾸는 글자는 \\u 표기로 낸다. 읽으면 같은 값이다."""
        self.enrolled()
        name = "a\x9b31mb\u202ec\x7fd\U000e0041e 가\n나"
        self.state["status"]["server_name"] = name
        _, out, _ = self.run_cli("status", "--json")
        self.assertEqual(json.loads(out), self.state["status"])
        for ch in ("\x9b", "\u202e", "\x7f", "\U000e0041"):
            self.assertNotIn(ch, out)
        self.assertIn("\\u009b31mb\\u202ec\\u007fd\\udb40\\udc41e 가\\n나", out)

    # ── 주소 ──
    def test_only_https_except_this_pc(self):
        self.assertEqual(cli.check_base("https://example.com/ops/v1/"), "https://example.com/ops/v1")
        self.assertEqual(cli.check_base("http://127.0.0.1:8787/ops/v1"), "http://127.0.0.1:8787/ops/v1")
        for bad in ("https://[::1/ops/v1", "https://example.com:abc/ops/v1", "https://example.com:99999/ops/v1", "http://example.com/ops/v1", "https://example.com", "https://user:pw@example.com/ops/v1",
                    "ftp://example.com/ops/v1", "https://example.com/ops/v1?x=1", "example.com/ops/v1",
                    "http://127.0.0.1.example.com/ops/v1", "https://example..com/ops/v1", "https://" + "a" * 64 + ".com/ops/v1"):
            with self.assertRaises(cli.Fail, msg=bad):
                cli.check_base(bad)

    def test_saved_token_goes_only_to_its_server(self):
        """SIGNET_SERVER 로 다른 서버를 가리키면, 저장해 둔 토큰은 보내지 않는다."""
        cli.save_config({"server": "https://a.example.com/ops/v1", "token": TOKEN})
        self.assertEqual(cli.settings()[:2], ("https://a.example.com/ops/v1", TOKEN))
        os.environ["SIGNET_SERVER"] = self.base
        self.assertEqual(cli.settings()[:2], (self.base, None))
        self.assertEqual(self.run_cli("status")[0], 1)
        self.assertEqual(self.state["seen"], [])
        os.environ["SIGNET_TOKEN"] = TOKEN
        self.assertEqual(self.run_cli("status")[0], 0)
        os.environ.pop("SIGNET_TOKEN")
        os.environ["SIGNET_SERVER"] = "https://a.example.com/ops/v1/"    # 같은 서버면 쓴다
        self.assertEqual(cli.settings()[1], TOKEN)

    def test_files(self):
        """폴더 없이 적은 설정 파일, 한글이 든 공개 키 설명, 쓸 수 없는 곳."""
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.tmp.name)
        os.environ["SIGNETCTL_CONFIG"] = "config.json"
        cli.save_config({"server": self.base, "token": TOKEN})
        self.assertEqual(cli.load_config()["token"], TOKEN)
        write(self.pub, KEY + " 윤의 노트북\n")
        self.assertEqual(cli.read_public_key("id_ed25519.pub"), (os.path.abspath("id_ed25519.pub"), KEY))
        os.environ["SIGNETCTL_CONFIG"] = os.path.join(self.pub, "config.json")       # 파일 밑에는 만들 수 없다
        self.secrets = [PW]
        code, _, err = self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", self.pub, "--user", "alice")
        self.assertEqual(code, 1)
        self.assertIn("파일을 다루지 못했습니다", err)

    def test_redirects_are_not_followed(self):
        """다른 주소로 넘기는 응답을 따라가면 토큰이 그쪽으로 간다."""
        base = f"http://127.0.0.1:{self.srv.server_port}/moved/ops/v1"
        cli.save_config({"server": base, "token": TOKEN})
        code, _, err = self.run_cli("status")
        self.assertEqual(code, 1)
        self.assertIn("따라가지 않습니다", err)
        self.assertEqual([x["path"] for x in self.state["seen"]], ["/moved/ops/v1/status"])

    # ── 등록 ──
    def test_enroll(self):
        self.state["otp"] = "123456"
        self.answers, self.secrets = ["123456"], [PW]
        code, out, err = self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", self.pub, "--user", "alice")
        self.assertEqual((code, err), (0, ""))
        sent = self.posts("/signers")
        self.assertEqual(len(sent), 2)                                  # OTP 없이 한 번, 코드를 넣어 한 번
        self.assertNotIn("otp", sent[0]["body"])
        self.assertEqual(sent[1]["body"], {"username": "alice", "password": PW, "otp": "123456", "name": "dev-pc", "public_key": KEY})
        self.assertEqual(len(self.posts("/signers/check")), 1)          # OTP 코드는 한 번만 쓸 수 있어 확인은 한 번만
        self.assertNotIn("otp", self.posts("/signers/check")[0]["body"])
        cfg = json.loads(read(self.cfg))
        self.assertEqual((cfg["server"], cfg["token"], cfg["account"]), (self.base, TOKEN, "alice"))
        self.assertNotIn(PW, read(self.cfg))    # 비밀번호는 어디에도 적지 않는다
        self.assertNotIn(PW, out)
        self.assertNotIn(TOKEN, out)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(self.cfg).st_mode), 0o600)
        self.assertIn("반영됐습니다", out)
        self.assertEqual(self.run_cli("status")[0], 0)                   # 받은 토큰으로 바로 조회된다

    def test_enroll_asks_before_replacing_a_device(self):
        self.state["devices"] = ["dev-pc"]
        self.answers, self.secrets = ["n"], [PW]
        code, _, err = self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", self.pub, "--user", "alice")
        self.assertEqual(code, 1)
        self.assertEqual(self.posts("/signers"), [])
        self.assertFalse(os.path.exists(self.cfg))
        self.answers, self.secrets = ["y"], [PW]
        self.assertEqual(self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", self.pub, "--user", "alice")[0], 0)
        self.state["old_server"] = True                                  # 확인 경로가 없는 옛 서버: 묻지 않고 등록한다
        self.answers, self.secrets = [], [PW]
        self.assertEqual(self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", self.pub, "--user", "alice")[0], 0)

    def test_enroll_again_signs_with_the_key(self):
        """이미 등록된 키로 다시 등록하면(토큰을 잃었을 때) 그 키로 token_renew 에 서명해 보낸다."""
        import shutil
        import subprocess
        if not shutil.which("ssh-keygen"):
            self.skipTest("ssh-keygen 없음")
        priv = os.path.join(self.tmp.name, "real")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", priv], check=True)
        pub = priv + ".pub"
        key = " ".join(read(pub).split()[:2])
        self.state["allowed"] = [key]
        self.secrets = [PW]
        code, _, err = self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", pub, "--user", "alice")
        self.assertEqual((code, err), (0, ""))
        ap = self.posts("/signers")[-1]["body"]["approval"]
        lines = ap["payload"].split("\n")
        self.assertEqual(lines[:3], ["signet-approve v1", "server: " + "ab" * 16, "action: token_renew"])
        fp = subprocess.run(["ssh-keygen", "-lf", pub], capture_output=True, text=True).stdout.split()[1]
        self.assertEqual(lines[3], "target: " + fp)
        allowed = os.path.join(self.tmp.name, "allowed")
        write(allowed, f"dev-pc {key}\n")
        sig = os.path.join(self.tmp.name, "sig")
        write(sig, ap["signature"])
        with open(os.path.join(self.tmp.name, "msg"), "w", newline="") as f:
            f.write(ap["payload"])
        with open(os.path.join(self.tmp.name, "msg"), "rb") as f:
            v = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", allowed, "-I", "dev-pc", "-n", "signet-approve",
                                "-s", sig], stdin=f, capture_output=True, text=True)
        self.assertEqual(v.returncode, 0, v.stderr)
        self.assertNotIn("OPENSSH PRIVATE KEY", json.dumps(self.state["seen"]))   # 비밀 키는 보내지 않는다
        # 다른 이름으로는 토큰을 다시 받지 못한다. 서버가 알려 준 이름을 보이고, 등록은 보내지 않는다
        before = read(self.cfg)
        self.state["key_name"] = "dev-pc"
        self.secrets, n = [PW], len(self.posts("/signers"))
        code, _, err = self.run_cli("enroll", self.base, "--name", "new-pc", "--key", pub, "--user", "alice")
        self.assertEqual((code, len(self.posts("/signers"))), (1, n))
        self.assertIn("--name dev-pc", err)
        # 받았다고 해 놓고 반영하지 않으면(이름을 알려 주지 않는 옛 서버) 쓰던 토큰을 덮어쓰지 않는다
        self.state.update(key_name=None, refuse=True)
        self.secrets = [PW]
        code, _, err = self.run_cli("enroll", self.base, "--name", "new-pc", "--key", pub, "--user", "alice")
        self.assertEqual(code, 1)
        self.assertIn("그대로 두었습니다", err)
        self.assertEqual({k: v for k, v in json.loads(read(self.cfg)).items() if k != "next"}, json.loads(before))
        self.assertEqual(json.loads(read(self.cfg))["next"]["token"], "sgt_" + "n" * 43)     # 늦게 반영될 수도 있다
        self.assertEqual(self.run_cli("status")[0], 0)
        self.assertEqual(json.loads(read(self.cfg))["token"], TOKEN)
        # 거부됐다고 알려 주면(0.15.7) 새 토큰은 버린다
        write(self.cfg, before)
        self.state["token_error"], self.secrets = "signer_declined", [PW]
        code, _, err = self.run_cli("enroll", self.base, "--name", "new-pc", "--key", pub, "--user", "alice")
        self.assertEqual((code, json.loads(read(self.cfg))), (1, json.loads(before)))
        self.assertIn("거부했습니다", err)
        self.state.pop("token_error")
        # 받아 놓고 확인하기 전에 끊기면 새 토큰을 따로 적어 두고, 쓰던 것이 유효하지 않을 때 그것으로 바꾼다
        self.state.update(refuse=False, down=True)
        cli.save_config(dict(json.loads(before), token="sgt_" + "o" * 43))
        self.secrets = [PW]
        code, _, err = self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", pub, "--user", "alice")
        self.assertEqual(code, 1)
        self.assertIn("따로 적어 두었으니", err)
        cfg = json.loads(read(self.cfg))
        self.assertEqual((cfg["token"], cfg["next"]["token"]), ("sgt_" + "o" * 43, TOKEN))
        self.state["down"] = False
        self.assertEqual(self.run_cli("status")[0], 0)
        cfg = json.loads(read(self.cfg))
        self.assertEqual((cfg["token"], cfg.get("next")), (TOKEN, None))
        # OTP 를 오래 묻는 사이에 기한이 지나면 다시 서명한다
        self.state.update(refuse=False, otp="123456")
        now = [cli.time.monotonic()]
        orig, ask = cli.time.monotonic, cli.ask
        self.addCleanup(setattr, cli.time, "monotonic", orig)
        cli.time.monotonic = lambda: now[0]
        cli.ask = lambda prompt: (now.__setitem__(0, now[0] + 280), ask(prompt))[1]
        self.answers, self.secrets, n = ["123456"], [PW], len(self.posts("/signers"))
        self.assertEqual(self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", pub, "--user", "alice")[0], 0)
        first, second = [x["body"]["approval"]["payload"] for x in self.posts("/signers")[n:]]
        self.assertNotEqual(first, second)

    def test_enroll_pending_and_refusals(self):
        self.state["approval"] = True
        self.secrets = [PW]
        code, out, _ = self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", self.pub, "--user", "alice")
        self.assertEqual(code, 0)
        self.assertIn("승인을 기다립니다", out)
        self.secrets = ["wrong"]
        code, _, err = self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", self.pub, "--user", "alice")
        self.assertEqual(code, 1)
        self.assertIn("비밀번호", err)
        before = read(self.cfg)
        self.state["revoked"], self.secrets = True, [PW]                 # 폐기한 키: 유효하지 않을 토큰을 적지 않는다
        code, _, err = self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", self.pub, "--user", "alice")
        self.assertEqual((code, read(self.cfg)), (1, before))
        self.assertIn("폐기한 키", err)
        # 비밀 키 파일은 열지 않는다. 다른 종류의 키도 보내지 않는다
        before = len(self.state["seen"])
        priv = self.pub[:-4]
        write(priv, "-----BEGIN OPENSSH PRIVATE KEY-----\n")
        self.assertEqual(self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", priv, "--user", "alice")[0], 1)
        write(self.pub, "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQC7 me@pc\n")
        self.assertEqual(self.run_cli("enroll", self.base, "--name", "dev-pc", "--key", self.pub, "--user", "alice")[0], 1)
        self.assertEqual(self.run_cli("enroll", self.base, "--name=-bad", "--key", self.pub, "--user", "alice")[0], 1)
        self.assertEqual(self.run_cli("enroll", "http://example.com/ops/v1", "--name", "pc", "--key", self.pub)[0], 1)
        self.assertEqual(len(self.state["seen"]), before)

    # ── 배포 조작 ──
    def test_pause_resume_redeploy(self):
        self.enrolled()
        self.secrets = [PW]
        code, out, err = self.run_cli("pause", "shop", "--reason", "DB 점검")
        self.assertEqual((code, err), (0, ""))
        login = self.posts("/session")[0]
        self.assertEqual(login["body"], {"username": "alice", "password": PW})
        self.assertEqual(login["auth"], f"Bearer {TOKEN}")              # 등록한 기기는 조회 토큰을 같이 보낸다
        sent = self.posts("/stacks/pause")[0]
        self.assertEqual((sent["auth"], sent["body"]), (f"Bearer {SESSION}", {"name": "shop", "reason": "DB 점검"}))
        self.assertTrue(self.state["ended"])                             # 세션은 명령이 끝나면 닫는다
        self.assertNotIn(SESSION, out + read(self.cfg))
        for cmd in ("resume", "redeploy"):
            self.secrets = [PW]
            self.assertEqual(self.run_cli(cmd, "shop")[0], 0)
            self.assertEqual(self.posts(f"/stacks/{cmd}")[0]["body"], {"name": "shop"})
        self.assertEqual(self.run_cli("pause", "Bad/Name")[0], 1)

    def test_session_is_closed_when_the_request_is_refused(self):
        self.enrolled()
        self.state["forbidden"] = True
        self.secrets = [PW]
        code, _, err = self.run_cli("redeploy", "shop")
        self.assertEqual(code, 1)
        self.assertIn("할 수 없는 일", err)
        self.assertTrue(self.state["ended"])
        self.state.update(forbidden=False, otp_setup=True, ended=False)  # OTP 필수 서버의 OTP 없는 계정: 요청을 보내지 않는다
        self.secrets = [PW]
        before = len(self.posts("/stacks/redeploy"))
        code, _, err = self.run_cli("redeploy", "shop")
        self.assertEqual(code, 1)
        self.assertIn("OTP", err)
        self.assertEqual(len(self.posts("/stacks/redeploy")), before)
        self.assertTrue(self.state["ended"])
        self.state["locked"] = True
        self.secrets = [PW]
        code, _, err = self.run_cli("redeploy", "shop")
        self.assertIn("20분", err)

    def test_approve(self):
        self.enrolled()
        code, _, err = self.run_cli("approve", "shop", "--yes")          # 기다리는 커밋이 없으면 로그인도 하지 않는다
        self.assertEqual(code, 1)
        self.assertEqual(self.posts("/session"), [])
        st = self.state["status"]["stacks"][0]
        st.update(name="shop", state="waiting_approval", github_tip=SHA,
                  approval={"required": True, "state": "pending", "commit": SHA, "since": "2026-12-19T06:00:00Z",
                            "by": None, "approvers": None})
        self.answers, self.secrets = ["n"], []
        self.assertEqual(self.run_cli("approve", "shop")[0], 1)          # 되물어서 아니라고 하면 보내지 않는다
        self.assertEqual(self.posts("/session"), [])
        self.answers, self.secrets = ["y"], [PW]
        code, out, err = self.run_cli("approve", "shop")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(SHA[:12], out)
        self.assertIn("서명: 확인됨 (alice)\n", out)
        # GitHub 에서 병합한 커밋은 직접 서명한 커밋과 다르게 보인다
        st["signature"] = {"status": "valid", "principal": "alice", "via": "merge", "merge": {"base": "a" * 40, "head": "b" * 40}}
        self.answers = ["n"]
        code, out, _ = self.run_cli("approve", "shop")
        self.assertIn("서명: 확인됨 (alice) · GitHub 병합", out)
        self.assertIn("서명된 커밋 bbbbbbb 을 GitHub 에서 합친 것", out)
        self.assertIn("확인됨 (alice) · GitHub 병합", self.run_cli("status")[1])
        self.assertEqual(self.posts("/deploys/approve")[0]["body"], {"name": "shop", "commit": SHA, "action": "approve"})
        self.secrets = [PW]
        self.assertEqual(self.run_cli("reject", "shop", "-y")[0], 0)
        self.assertEqual(self.posts("/deploys/approve")[1]["body"]["action"], "reject")
        self.assertEqual(self.run_cli("approve", "nope", "-y")[0], 1)

    def test_windows_config_stays_on_this_pc(self):
        """Windows 에서는 로밍 프로필(%APPDATA%)이 아니라 %LOCALAPPDATA% 에 둔다. 예전 위치의 파일은 읽고, 저장할 때 지운다."""
        os.environ.pop("SIGNETCTL_CONFIG")
        os.environ["APPDATA"] = os.path.join(self.tmp.name, "roaming")
        os.environ["LOCALAPPDATA"] = os.path.join(self.tmp.name, "local")
        os.environ["XDG_CONFIG_HOME"] = os.path.join(self.tmp.name, "xdg")
        orig = cli.os.name
        cli.os.name = "nt"
        try:
            self.assertEqual(cli.config_path(), os.path.join(self.tmp.name, "local", "signetctl", "config.json"))
            old = cli.legacy_config_path()
            os.makedirs(os.path.dirname(old))
            write(old, json.dumps({"server": self.base, "token": TOKEN}))
            self.assertEqual(cli.load_config()["token"], TOKEN)          # 예전 위치를 읽는다
            cli.save_config(cli.load_config())
            self.assertFalse(os.path.exists(old))                       # 로밍 프로필에 남기지 않는다
            self.assertEqual(cli.load_config()["token"], TOKEN)
        finally:
            cli.os.name = orig

    def test_git_config_only_prints(self):
        self.enrolled()
        code, out, _ = self.run_cli("git-config")
        self.assertEqual(code, 0)
        self.assertIn("gpg.format ssh", out)
        self.assertIn(self.pub, out)
        cli.save_config({"server": self.base, "token": TOKEN, "key": os.path.join(self.tmp.name, "my keys", "k.pub")})
        out = self.run_cli("git-config")[1]
        self.assertRegex(out, r"signingkey (['\"]).*my keys.*k\.pub\1\n")      # 빈칸이 든 경로는 따옴표로 묶는다


if __name__ == "__main__":
    unittest.main()
