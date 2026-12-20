"""계정 시험: 비밀번호·OTP 계산, 관리 명령, 창구의 등록·로그인 흐름."""
import glob
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import accounts as a, admin, common as c, enroll, serve  # noqa: E402

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPp6Ucyo9rkOXH9hDzmaT2AmgD1Xb6f2c1oG4E0b3Yq1 pc"
PW = "correct horse battery"


class AccountsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        for p in ("state", "enroll", "accounts/requests"):
            os.makedirs(f"{d}/{p}")
        admin.LIST, enroll.ACCOUNT_REQUESTS = f"{d}/accounts/list.json", f"{d}/accounts/requests"
        c.STATE, c.EVENTS = f"{d}/state", f"{d}/state/events.jsonl"
        a.FILE, serve.ENROLL, serve.STATE, serve.TOKENS = f"{d}/accounts.json", f"{d}/enroll", f"{d}/state", f"{d}/tok"
        c.ETC = d
        with open(f"{d}/projects.toml", "w") as f:
            f.write("[accounts]\nweb_requests = true\n")
        serve._sessions.clear(), serve._fails.clear(), serve._otp_used.clear()
        serve._otp_fails.clear(), serve._reported.clear()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def post(self, path, body=None, auth=None, raw=None, xff=None):
        h = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        data = raw if raw is not None else json.dumps(body or {}).encode()
        hd = {"Content-Type": "application/json"}
        if auth:
            hd["Authorization"] = f"Bearer {auth}"
        if xff:
            hd["X-Forwarded-For"] = xff
        h.request("POST", f"/ops/v1{path}", data, hd)
        r = h.getresponse()
        res = r.status, json.loads(r.read() or b"{}")
        h.close()
        return res

    def dropped(self):
        out = []
        for fn in sorted(glob.glob(f"{self.d}/enroll/*.json")):
            with open(fn) as f:
                out.append(json.load(f))
            os.unlink(fn)
        return out

    def code(self, secret, shift=0):
        return a.totp_at(secret, int(time.time() // 30) + shift)

    def test_totp_vectors(self):
        sec = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"            # RFC 6238 의 시험 키("1234…890")
        self.assertEqual(a.totp_at(sec, 59 // 30), "287082")
        self.assertEqual(a.totp_at(sec, 1111111109 // 30), "081804")
        self.assertEqual(a.totp_match(sec, "287082", now=59), 1)
        self.assertEqual(a.totp_match(sec, "287082", now=59 + 30), 1)       # 한 칸 늦어도 받는다
        self.assertEqual(a.totp_match(sec, "287082", now=59 + 90), 0)
        self.assertEqual(a.totp_match(sec, "287082", after=1, now=59), 0)   # 이미 쓴 칸
        for bad in ("28708", "abcdef", "", None, 287082):
            self.assertEqual(a.totp_match(sec, bad, now=59), 0)

    def test_password(self):
        rec = a.hash_password(PW)
        acc = {"alice": {"pw": rec}}
        self.assertTrue(a.check_password(acc, "alice", PW))
        for name, pw in (("alice", PW + "x"), ("bob", PW), ("alice", ""), ("alice", None), (None, PW)):
            self.assertFalse(a.check_password(acc, name, pw))
        self.assertNotEqual(rec["hash"], a.hash_password(PW)["hash"])
        for bad in ("short", "x" * 300, None):
            with self.assertRaises(ValueError):
                a.hash_password(bad)

    def test_admin_commands(self):
        self.assertIn("계정이 없습니다", admin.list_accounts())
        admin.add_account("alice", PW)
        admin.add_account("bob", PW + "2")
        self.assertEqual(oct(os.stat(a.FILE).st_mode & 0o777), "0o640")
        for bad in ("Alice", "a b", "", "x" * 40, "../x"):
            with self.assertRaises(ValueError):
                admin.add_account(bad, PW)
        with self.assertRaises(ValueError):
            admin.add_account("alice", PW)                # 이미 있음
        with self.assertRaises(ValueError):
            admin.set_otp("carol", code="000000")         # 없는 계정
        sec = a.new_secret()
        with self.assertRaises(ValueError):
            admin.set_otp("alice", code="000000" if self.code(sec) != "000000" else "111111", secret=sec)
        self.assertIsNone(a.load()["alice"]["otp"])       # 코드가 틀리면 저장하지 않는다
        admin.set_otp("alice", code=self.code(sec), secret=sec)
        self.assertEqual(a.load()["alice"]["otp"]["secret"], sec)
        self.assertIn("켜짐", admin.list_accounts().split("\n")[0])
        admin.passwd("bob", "another password 1")
        self.assertTrue(a.check_password(a.load(), "bob", "another password 1"))
        admin.clear_otp("alice")
        admin.remove_account("bob")
        self.assertEqual(list(a.load()), ["alice"])
        with open(c.EVENTS) as f:
            types = [json.loads(l)["type"] for l in f]
        self.assertEqual(types.count("account_added"), 2)
        self.assertIn("account_removed", types)
        self.assertNotIn(PW, open(a.FILE).read() + open(c.EVENTS).read())

    def ask(self, rid, **req):
        with open(f"{self.d}/accounts/requests/{rid}.json", "w") as f:
            json.dump(req, f)
        enroll.account_requests()
        with open(admin.LIST) as f:
            data = json.load(f)
        return data, data["recent"][-1]

    def test_requests_from_admin_screen(self):
        """관리 화면이 내려놓은 요청: 해시와 확인된 OTP 키를 받는다."""
        pw = a.hash_password(PW)
        data, last = self.ask("r1", action="account_add", name="alice", pw=pw)
        self.assertEqual((last["id"], last["ok"], last["action"]), ("r1", True, "account_add"))
        self.assertTrue(a.load()["alice"]["unconfirmed"] and data["accounts"][0]["unconfirmed"])
        self.assertIn("확인했습니다", admin.confirm_account("alice"))        # 서버에서 확인하면 풀리고
        self.assertNotIn("unconfirmed", a.load()["alice"])
        self.assertEqual([(x["name"], x["otp"]) for x in data["accounts"]], [("alice", False)])
        self.assertTrue(a.check_password(a.load(), "alice", PW))
        self.assertNotIn(pw["hash"], open(admin.LIST).read())               # 목록에는 비밀 값이 없다
        self.assertEqual(oct(os.stat(admin.LIST).st_mode & 0o777), "0o644")
        sec = a.new_secret()
        data, last = self.ask("r2", action="account_set_otp", name="alice", secret=sec)
        self.assertTrue(last["ok"] and data["accounts"][0]["otp"])
        self.assertTrue(a.load()["alice"]["unconfirmed"])                   # 화면에서 다시 바꾸면 도로 걸린다
        self.assertNotIn(sec, open(admin.LIST).read())
        self.assertEqual(a.load()["alice"]["otp"]["secret"], sec)
        _, last = self.ask("r3", action="account_passwd", name="alice", pw=a.hash_password(PW + "!"))
        self.assertTrue(last["ok"] and a.check_password(a.load(), "alice", PW + "!"))
        bad = [dict(action="account_add", name="alice", pw=pw),                       # 이미 있음
               dict(action="account_add", name="Bob", pw=pw),
               dict(action="account_add", name="bob", pw=dict(pw, n=2 ** 30)),         # 창구가 감당 못 할 크기
               dict(action="account_add", name="bob", pw=dict(pw, hash="zz")),
               dict(action="account_add", name="bob", pw="x"),
               dict(action="account_add", name="bob", password=PW),                    # 원문은 받지 않는다
               dict(action="account_set_otp", name="alice", secret="short"),
               dict(action="account_set_otp", name="nobody", secret=sec),
               dict(action="account_remove", name="nobody"),
               dict(action="stack_add", name="app", repo="me/app"),                    # 이 폴더에서는 계정 요청만
               dict(name="pc", key_type="ssh-ed25519", key="AAAA")]
        for i, req in enumerate(bad):
            _, last = self.ask(f"b{i}", **req)
            self.assertFalse(last["ok"], req)
        self.assertEqual(list(a.load()), ["alice"])
        _, last = self.ask("r4", action="account_clear_otp", name="alice")
        self.assertIsNone(a.load()["alice"]["otp"])
        data, last = self.ask("r5", action="account_remove", name="alice")
        self.assertEqual((data["accounts"], a.load()), ([], {}))
        self.assertLessEqual(len(data["recent"]), 20)
        self.assertEqual(os.listdir(f"{self.d}/accounts/requests"), [])

    def test_web_requests_off_by_default(self):
        os.unlink(f"{self.d}/projects.toml")
        _, last = self.ask("r1", action="account_add", name="alice", pw=a.hash_password(PW))
        self.assertFalse(last["ok"])
        self.assertIn("web_requests", last["error"])
        self.assertEqual((a.load(), os.listdir(f"{self.d}/accounts/requests")), ({}, []))

    def test_account_request_only_from_its_folder(self):
        """창구가 쓰는 폴더에 계정 요청이 놓여도 받지 않는다(창구가 뚫려도 계정은 못 만든다)."""
        enroll.ENROLL = f"{self.d}/enroll"
        lock, c.Lock = c.Lock, type("L", (), {"__init__": lambda s, *x: None, "__enter__": lambda s: s,
                                              "__exit__": lambda s, *x: None})
        try:
            with open(f"{self.d}/enroll/x.json", "w") as f:
                json.dump({"action": "account_add", "name": "evil", "pw": a.hash_password(PW)}, f)
            self.assertEqual(enroll.main(), 1)
        finally:
            c.Lock = lock
        self.assertEqual(a.load(), {})

    def test_no_accounts_is_read_only(self):
        for path in ("/signers", "/session", "/stacks", "/session/end", "/nope"):
            self.assertEqual(self.post(path, {"username": "alice", "password": PW})[0], 404)
        self.assertEqual(self.dropped(), [])

    def test_signer_enroll(self):
        admin.add_account("alice", PW)
        b = {"username": "alice", "password": PW, "name": "pc", "public_key": KEY}
        self.assertEqual(self.post("/signers", dict(b, password="wrong password"))[1], {"error": "invalid_credentials"})
        self.assertEqual(self.post("/signers", dict(b, username="bob"))[1], {"error": "invalid_credentials"})
        self.assertEqual(self.post("/signers", dict(b, name="a b"))[1], {"error": "invalid_name"})
        self.assertEqual(self.post("/signers", dict(b, public_key="ssh-rsa AAAA"))[1], {"error": "invalid_key"})
        self.assertEqual(self.post("/signers", raw=b"{nope")[0], 400)
        self.assertEqual(self.post("/signers", raw=b"x" * 5000)[0], 400)
        self.assertEqual(self.dropped(), [])
        code, res = self.post("/signers", b)
        self.assertEqual((code, res["status"], res["principal"]), (202, "accepted", "pc"))
        self.assertTrue(res["token"].startswith("sgt_") and res["fingerprint"].startswith("SHA256:"))
        (req,) = self.dropped()
        self.assertEqual((req["principal"], req["key_type"], req["otp"], req["account"]),
                         ("pc", "ssh-ed25519", False, "alice"))
        self.assertNotIn("action", req)
        self.assertNotIn(res["token"], json.dumps(req))            # 서버에는 해시만 간다
        self.assertEqual(len(req["token_sha256"]), 64)
        self.assertEqual(res.get("approval"), "pending")           # OTP 없이 보낸 새 키: 승인을 기다린다고 알려 준다
        with open(f"{self.d}/allowed_signers", "w") as f:
            f.write(f'pc namespaces="git" {KEY}\n')
        self.assertNotIn("approval", self.post("/signers", b)[1])  # 이미 허락된 키는 토큰만 다시 받는다

    def test_otp_and_session(self):
        admin.add_account("alice", PW)
        admin.add_account("bob", PW)
        sec = a.new_secret()
        admin.set_otp("alice", code=self.code(sec, -1), secret=sec)
        b = {"username": "alice", "password": PW}
        code, res = self.post("/session", {"username": "bob", "password": PW})          # OTP 는 선택이다
        self.assertEqual(code, 200)
        for path in ("/stacks", "/stacks/remove", "/stacks/redeploy"):                   # 켜지 않은 계정도 스택을 관리한다
            self.assertEqual(self.post(path, {"name": "app", "repo": "me/app"}, auth=res["session"])[0], 202)
        self.assertEqual(sorted((r.get("action"), r.get("otp"), r.get("account")) for r in self.dropped()),
                         [("repos_refresh", None, "bob"), ("stack_add", False, "bob"),
                          ("stack_redeploy", False, "bob"), ("stack_remove", False, "bob")])
        self.assertEqual(self.post("/session", b)[1], {"error": "otp_required"})
        self.assertEqual(self.post("/signers", dict(b, name="pc", public_key=KEY))[1], {"error": "otp_required"})
        wrong = "000000" if self.code(sec) != "000000" else "111111"
        self.assertEqual(self.post("/session", dict(b, otp=wrong))[1], {"error": "otp_invalid"})
        good = self.code(sec)                    # 한 번 계산해 두고 다시 쓴다(30초 경계를 넘어도 같은 코드)
        code, res = self.post("/session", dict(b, otp=good))
        self.assertEqual((code, res["expires_in"]), (200, 600))
        s = res["session"]
        self.assertEqual([r.get("action") for r in self.dropped()], ["repos_refresh"])
        self.assertEqual(self.post("/session", dict(b, otp=good))[1], {"error": "otp_invalid"})  # 같은 코드 재사용

        self.assertEqual(self.post("/stacks", {"name": "app", "repo": "me/app"})[1], {"error": "session_required"})
        self.assertEqual(self.post("/stacks", {"name": "app", "repo": "me/app"}, auth="sgs_" + "x" * 30)[0], 401)
        for body, err in (({"name": "App", "repo": "me/app"}, "invalid_name"),
                          ({"name": "app", "repo": "me/../x"}, "invalid_repo"),
                          ({"name": "app", "repo": "me/app", "branch": "a..b"}, "invalid_branch")):
            self.assertEqual(self.post("/stacks", body, auth=s)[1], {"error": err})
        self.assertEqual(self.post("/stacks", {"name": "app", "repo": "me/app"}, auth=s)[0], 202)
        self.assertEqual(self.post("/stacks/remove", {"name": "app"}, auth=s)[0], 202)
        self.assertEqual(self.post("/stacks/redeploy", {"name": "app"}, auth=s)[0], 202)
        reqs = self.dropped()
        reqs.sort(key=lambda r: ["stack_add", "stack_remove", "stack_redeploy"].index(r["action"]))
        self.assertEqual([r["action"] for r in reqs], ["stack_add", "stack_remove", "stack_redeploy"])
        self.assertEqual((reqs[0]["repo"], reqs[0]["branch"], reqs[0]["template"], reqs[0]["account"], reqs[0]["otp"]),
                         ("me/app", "main", "compose", "alice", True))
        self.assertEqual(self.post("/session/end", auth=s)[0], 200)
        self.assertEqual(self.post("/stacks/remove", {"name": "app"}, auth=s)[1], {"error": "session_required"})
        serve._sessions["k"] = (time.time() - 1, "alice", True)           # 만료된 세션은 지워진다
        self.post("/stacks", {"name": "app", "repo": "me/app"}, auth="sgs_" + "y" * 30)
        self.assertNotIn("k", serve._sessions)

    def test_throttle(self):
        admin.add_account("alice", PW)
        b = {"username": "alice", "password": "wrong password", "name": "pc", "public_key": KEY}
        codes = [self.post("/signers", b)[0] for _ in range(serve.FAIL_IP + 1)]
        self.assertEqual(codes, [401] * serve.FAIL_IP + [429])
        self.assertEqual(self.post("/signers", dict(b, password=PW))[0], 429)   # 맞는 비밀번호도 막힌다
        (rep,) = self.dropped()                                  # 키 등록 요청은 없고, 실패 알림만 한 번
        self.assertEqual((rep["action"], rep["kind"], rep["account"], rep["ip"], rep["count"]),
                         ("auth_report", "login", "alice", "127.0.0.1", serve.REPORT_AT))
        enroll.auth_report(rep)
        with open(c.EVENTS) as f:
            ev = [json.loads(l) for l in f][-1]
        self.assertEqual((ev["type"], ev["severity"]), ("login_failed", "warning"))

    def test_registered_device_is_not_locked_out(self):
        """남이 틀린 비밀번호를 계속 보내 계정을 잠가도, 조회 토큰을 가진 기기는 로그인된다."""
        import hashlib
        admin.add_account("alice", PW)
        tok = "sgt_" + "t" * 40
        with open(serve.TOKENS, "w") as f:
            f.write(hashlib.sha256(tok.encode()).hexdigest() + " pc\n")
        serve._fails["acct:alice"] = [time.time()] * serve.FAIL_ACCOUNT          # 다른 주소들에서 쌓인 실패
        b = {"username": "alice", "password": PW}
        self.assertEqual(self.post("/session", b)[0], 429)
        self.assertEqual(self.post("/session", b, auth="sgt_" + "x" * 40)[0], 429)   # 모르는 토큰은 소용없다
        self.assertEqual(self.post("/session", b, auth=tok)[0], 200)

    def test_otp_lock_after_password_ok(self):
        """비밀번호는 맞고 OTP 가 틀린 시도: 알리고, 이어지면 잠근다. 잠글 때마다 길어진다."""
        admin.add_account("alice", PW)
        sec = a.new_secret()
        admin.set_otp("alice", code=self.code(sec, -1), secret=sec)
        self.addCleanup(setattr, serve, "FAIL_IP", serve.FAIL_IP)
        serve.FAIL_IP = 100
        b = {"username": "alice", "password": PW}
        wrong = "000000" if "000000" not in (self.code(sec, -1), self.code(sec), self.code(sec, 1)) else "111112"
        for _ in range(serve.OTP_TRIES):
            self.assertEqual(self.post("/session", dict(b, otp=wrong))[1], {"error": "otp_invalid"})
        kinds = [r["kind"] for r in self.dropped() if r.get("action") == "auth_report"]
        self.assertEqual(kinds, ["otp", "otp_locked"])
        self.assertEqual(self.post("/session", dict(b, otp=self.code(sec))), (429, {"error": "otp_locked"}))
        self.assertEqual(self.post("/session", dict(b, password="wrong password", otp=wrong))[1],
                         {"error": "invalid_credentials"})          # 비밀번호가 틀리면 잠겼는지 알려 주지 않는다
        first = serve._otp_fails["alice"][1] - time.time()
        self.assertTrue(serve.OTP_LOCK - 5 < first <= serve.OTP_LOCK)
        serve._otp_fails["alice"][1] = 0                             # 잠금이 풀린 뒤 다시 틀리면
        for _ in range(serve.OTP_TRIES):
            self.post("/session", dict(b, otp=wrong))
        self.assertGreater(serve._otp_fails["alice"][1] - time.time(), serve.OTP_LOCK * 2 - 5)
        serve._otp_fails["alice"][1] = 0
        self.assertEqual(self.post("/session", dict(b, otp=self.code(sec)))[0], 200)
        self.assertNotIn("alice", serve._otp_fails)                  # 맞히면 처음으로 돌아간다
        enroll.auth_report({"kind": "otp_locked", "account": "alice", "ip": "1.2.3.4", "count": 5})
        with open(c.EVENTS) as f:
            ev = [json.loads(l) for l in f][-1]
        self.assertEqual((ev["type"], ev["severity"]), ("otp_failed", "critical"))

    def test_throttle_by_forwarded_address(self):
        """프록시(여기서는 127.0.0.1)가 붙인 주소별로 센다. IPv6 는 /64 단위로 묶는다."""
        admin.add_account("alice", PW)
        b = {"username": "alice", "password": "wrong password", "name": "pc", "public_key": KEY}
        for i in range(serve.FAIL_IP):
            self.assertEqual(self.post("/signers", b, xff=f"2001:4860:4860::{i + 1}")[0], 401)
        self.assertEqual(self.post("/signers", b, xff="2001:4860:4860::ffff")[0], 429)     # 같은 /64
        self.assertEqual(self.post("/signers", b, xff="2001:4860:4860:1::1")[0], 401)      # 다른 /64
        self.assertEqual(self.post("/signers", b, xff="2001:4860:4860::1, 8.8.8.8")[0], 401)   # 마지막 값을 본다
        self.assertEqual(sorted(k for k in serve._fails if k.startswith("ip:")),
                         ["ip:2001:4860:4860:1::/64", "ip:2001:4860:4860::/64", "ip:8.8.8.8"])

    def test_forwarded_header_only_from_proxy(self):
        """X-Forwarded-For 는 바로 붙은 쪽이 프록시일 수 있는 주소일 때만 믿는다."""
        def peer(direct, xff=None):
            return serve.H.peer(types.SimpleNamespace(
                client_address=(direct, 1), headers={"X-Forwarded-For": xff} if xff else {}))
        self.assertEqual(peer("127.0.0.1", "8.8.8.8"), "8.8.8.8")
        self.assertEqual(peer("172.17.0.2", "8.8.8.8"), "172.17.0.2")       # 사설 대역이라고 믿지는 않는다
        import ipaddress
        self.addCleanup(serve.TRUSTED.__setitem__, slice(None), list(serve.TRUSTED))
        serve.TRUSTED.append(ipaddress.ip_network("172.17.0.2"))            # [ops] trusted_proxies 에 적은 주소
        self.assertEqual(peer("172.17.0.2", "1.1.1.1, 8.8.8.8"), "8.8.8.8")
        self.assertEqual(peer("172.17.0.3", "8.8.8.8"), "172.17.0.3")       # 같은 네트워크의 다른 컨테이너
        self.assertEqual(peer("127.0.0.1"), "127.0.0.1")
        self.assertEqual(peer("9.9.9.9", "8.8.8.8"), "9.9.9.9")             # 바깥에서 곧바로 온 요청
        self.assertEqual(peer("2001:4860:4860::8888", "8.8.8.8"), "2001:4860:4860::8888")
        self.assertEqual(peer("::ffff:9.9.9.9", "8.8.8.8"), "9.9.9.9")      # IPv4 를 감싼 IPv6
        self.assertEqual(peer("127.0.0.1", "1.2.3.4; rm -rf"), "?")         # 주소가 아닌 값은 기록에 남기지 않는다
        self.assertEqual(serve.rate_key("?"), "ip:?")
        self.assertEqual(serve.rate_key("::ffff:9.9.9.9"), "ip:9.9.9.9")

    def test_throttle_full_table_refuses(self):
        """세는 표가 가득 차면 처음 보는 쪽의 시도는 받지 않는다. 세지 못한 채 통과시키지 않는다."""
        admin.add_account("alice", PW)
        b = {"username": "alice", "password": PW, "name": "pc", "public_key": KEY}
        self.addCleanup(setattr, serve, "FAIL_KEYS", serve.FAIL_KEYS)
        serve.FAIL_KEYS = 8
        now = time.time()
        serve._fails.update({f"ip:10.0.0.{i}": [now] for i in range(8)})
        self.assertEqual(self.post("/signers", b)[0], 429)                  # 맞는 비밀번호여도
        self.assertEqual(self.dropped(), [])
        serve._fails.update({"ip:127.0.0.1": [now], "acct:alice": [now]})   # 이미 세고 있는 쪽은
        self.assertEqual(self.post("/signers", dict(b, password="wrong password"))[0], 401)
        self.assertEqual(len(serve._fails["ip:127.0.0.1"]), 2)              # 가득 차도 계속 세고
        self.assertEqual(self.post("/signers", b)[0], 202)                  # 한도 안이면 받는다
        serve._fails.update({f"ip:10.0.1.{i}": [now - serve.FAIL_WINDOW - 1] for i in range(8)})
        serve._fails.pop("ip:127.0.0.1")
        for i in range(8):
            serve._fails.pop(f"ip:10.0.0.{i}")
        self.assertEqual(self.post("/signers", b)[0], 202)                  # 시간이 지난 기록은 자리를 비운다


if __name__ == "__main__":
    unittest.main()
