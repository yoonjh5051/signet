"""계정 시험: 비밀번호·OTP 계산, 관리 명령, 창구의 등록·로그인 흐름."""
import glob
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import accounts as a, admin, common as c, serve  # noqa: E402

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPp6Ucyo9rkOXH9hDzmaT2AmgD1Xb6f2c1oG4E0b3Yq1 pc"
PW = "correct horse battery"


class AccountsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        for p in ("state", "enroll"):
            os.makedirs(f"{d}/{p}")
        c.STATE, c.EVENTS = f"{d}/state", f"{d}/state/events.jsonl"
        a.FILE, serve.ENROLL, serve.STATE, serve.TOKENS = f"{d}/accounts.json", f"{d}/enroll", f"{d}/state", f"{d}/tok"
        serve._sessions.clear(), serve._fails.clear(), serve._otp_used.clear()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def post(self, path, body=None, auth=None, raw=None):
        h = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        data = raw if raw is not None else json.dumps(body or {}).encode()
        hd = {"Content-Type": "application/json"}
        if auth:
            hd["Authorization"] = f"Bearer {auth}"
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
        self.assertIn("계정이 없다", admin.list_accounts())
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

    def test_otp_and_session(self):
        admin.add_account("alice", PW)
        admin.add_account("bob", PW)
        sec = a.new_secret()
        admin.set_otp("alice", code=self.code(sec, -1), secret=sec)
        b = {"username": "alice", "password": PW}
        self.assertEqual(self.post("/session", {"username": "bob", "password": PW}), (403, {"error": "otp_setup_required"}))
        self.assertEqual(self.post("/session", b)[1], {"error": "otp_required"})
        self.assertEqual(self.post("/signers", dict(b, name="pc", public_key=KEY))[1], {"error": "otp_required"})
        wrong = "000000" if self.code(sec) != "000000" else "111111"
        self.assertEqual(self.post("/session", dict(b, otp=wrong))[1], {"error": "otp_invalid"})
        code, res = self.post("/session", dict(b, otp=self.code(sec)))
        self.assertEqual((code, res["expires_in"]), (200, 600))
        s = res["session"]
        self.assertEqual([r.get("action") for r in self.dropped()], ["repos_refresh"])
        self.assertEqual(self.post("/session", dict(b, otp=self.code(sec)))[1], {"error": "otp_invalid"})  # 같은 코드 재사용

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
        self.assertEqual([r["action"] for r in reqs], ["stack_add", "stack_remove", "stack_redeploy"])
        self.assertEqual((reqs[0]["repo"], reqs[0]["branch"], reqs[0]["template"], reqs[0]["account"], reqs[0]["otp"]),
                         ("me/app", "main", "compose", "alice", True))
        self.assertEqual(self.post("/session/end", auth=s)[0], 200)
        self.assertEqual(self.post("/stacks/remove", {"name": "app"}, auth=s)[1], {"error": "session_required"})
        serve._sessions["k"] = (time.time() - 1, "alice")           # 만료된 세션은 지워진다
        self.post("/stacks", {"name": "app", "repo": "me/app"}, auth="sgs_" + "y" * 30)
        self.assertNotIn("k", serve._sessions)

    def test_throttle(self):
        admin.add_account("alice", PW)
        b = {"username": "alice", "password": "wrong password", "name": "pc", "public_key": KEY}
        codes = [self.post("/signers", b)[0] for _ in range(serve.FAIL_IP + 1)]
        self.assertEqual(codes, [401] * serve.FAIL_IP + [429])
        self.assertEqual(self.post("/signers", dict(b, password=PW))[0], 429)   # 맞는 비밀번호도 막힌다
        self.assertEqual(self.dropped(), [])


if __name__ == "__main__":
    unittest.main()
