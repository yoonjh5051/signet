"""계정 테스트: 비밀번호·OTP 계산, 관리 명령, API 서버의 등록·로그인 흐름."""
import contextlib
import glob
import http.client
import hashlib
import io
import json
import os
import sys
import subprocess
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import accounts as a, admin, common as c, enroll, serve  # noqa: E402

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPp6Ucyo9rkOXH9hDzmaT2AmgD1Xb6f2c1oG4E0b3Yq1 pc"
PW = "correct horse battery"


AP = {"payload": "signet-approve v1\n", "signature": "sig"}       # API 서버는 승인의 모양만 본다. 서명은 root 프로세스가 확인한다


class AccountsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        for p in ("state", "enroll"):
            os.makedirs(f"{d}/{p}")
        c.STATE, c.EVENTS = f"{d}/state", f"{d}/state/events.jsonl"
        # 쓴 승인의 기록은 import 할 때 c.STATE 로 정해진다. 테스트의 폴더로 옮긴다.
        enroll.USED = f"{d}/state/.approvals.json"
        enroll.DECLINED = f"{d}/state/.declined.json"
        a.FILE, serve.ENROLL, serve.STATE, serve.TOKENS = f"{d}/accounts.json", f"{d}/enroll", f"{d}/state", f"{d}/tok"
        c.ETC = d
        os.mkdir(f"{d}/run")
        self.addCleanup(setattr, enroll, "PROOF_DIR", enroll.PROOF_DIR)
        self.addCleanup(serve.PROOF_DIR.update, path=None)
        enroll.PROOF_DIR = serve.PROOF_DIR["path"] = f"{d}/run"
        with open(f"{d}/projects.toml", "w") as f:
            f.write("")
        c.write_json(f"{d}/state/signers.json", {"signers": [], "pending": []})     # collect 가 항상 써 두는 파일
        serve._sessions.clear(), serve._fails.clear(), serve._otp_used.clear()
        serve._otp_fails.clear(), serve._reported.clear()
        serve._last_refresh[0] = 0.0
        self.addCleanup(setattr, a, "ADMIN_OTP", True)
        a.ADMIN_OTP = False                              # 아래 테스트 대부분은 OTP 없는 admin 을 쓴다(규칙 자체는 test_admin_needs_otp)
        self.addCleanup(setattr, enroll, "NOISE_MAX", enroll.NOISE_MAX)
        enroll.NOISE_MAX = 10 ** 6                       # 거부를 여럿 일으키는 테스트가 이벤트 상한에 걸리지 않게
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
        sec = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"            # RFC 6238 의 테스트 키("1234…890")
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
            admin.set_otp("carol", a.new_secret())         # 없는 계정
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

    def test_account_request_only_from_its_folder(self):
        """예전 관리 화면의 계정 요청 모양이 API 서버 폴더에 놓여도 받지 않는다(그 길은 0.13 에서 없앴다)."""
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
        self.assertNotIn("approval", self.post("/signers", b)[1])  # 이 서버의 첫 키(admin 계정): 승인 없이 들어간다고 알린다
        self.dropped()
        # 허용·폐기한 키가 없어도 승인을 기다리는 키가 있으면 첫 키가 아니다(root 프로세스의 판단과 같게)
        c.write_json(f"{c.STATE}/signers.json", {"signers": [], "pending": [{"principal": "pc9"}]})
        self.assertEqual(self.post("/signers", b)[1].get("approval"), "pending")
        os.unlink(f"{c.STATE}/signers.json")                       # 읽지 못하면 첫 키라고 말하지 않는다
        self.assertEqual(self.post("/signers", b)[1].get("approval"), "pending")
        with open(f"{c.STATE}/signers.json", "w") as f:             # 깨진 파일도
            f.write("{nope")
        self.assertEqual(self.post("/signers", b)[1].get("approval"), "pending")
        c.write_json(f"{c.STATE}/signers.json", {"signers": [], "pending": []})
        self.assertNotIn("approval", self.post("/signers", b)[1])
        self.dropped()
        with open(f"{self.d}/allowed_signers", "w") as f:
            f.write('old namespaces="git" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI' + "B" * 43 + "\n")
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
        # 이미 허용된 키로 토큰을 다시 받으려면 그 키로 서명한 승인을 붙인다(공개 키만 아는 사람은 받지 못한다)
        self.assertEqual(self.post("/signers", b), (400, {"error": "signature_required"}))
        self.assertEqual(self.post("/signers", dict(b, approval="x"))[1], {"error": "signature_required"})
        ap = {"payload": "signet-approve v1\n", "signature": "-----BEGIN SSH SIGNATURE-----"}
        code, res = self.post("/signers", dict(b, approval=ap))
        self.assertEqual((code, "approval" in res), (202, False))
        (req,) = self.dropped()
        self.assertEqual(req["approval"], ap)                      # 판단은 root 프로세스가 한다(테스트: test_enroll)

    def test_otp_and_session(self):
        admin.add_account("alice", PW)
        admin.add_account("bob", PW)
        sec = a.new_secret()
        admin.set_otp("alice", code=self.code(sec, -1), secret=sec)
        b = {"username": "alice", "password": PW}
        code, res = self.post("/session", {"username": "bob", "password": PW})          # OTP 는 선택이다
        self.assertEqual(code, 200)
        for path in ("/stacks", "/stacks/remove", "/stacks/redeploy"):                   # 켜지 않은 계정도 스택을 관리한다
            self.assertEqual(self.post(path, {"name": "app", "repo": "me/app", "approval": AP}, auth=res["session"])[0], 202)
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
        self.assertEqual([r.get("action") for r in self.dropped()], [])     # 새로고침은 1분에 한 번만 부탁한다
        self.assertEqual(self.post("/session", dict(b, otp=good))[1], {"error": "otp_invalid"})  # 같은 코드 재사용

        self.assertEqual(self.post("/stacks", {"name": "app", "repo": "me/app"})[1], {"error": "session_required"})
        self.assertEqual(self.post("/stacks", {"name": "app", "repo": "me/app"}, auth="sgs_" + "x" * 30)[0], 401)
        for body, err in (({"name": "App", "repo": "me/app"}, "invalid_name"),
                          ({"name": "app", "repo": "me/../x"}, "invalid_repo"),
                          ({"name": "app", "repo": "me/app", "branch": "a..b"}, "invalid_branch")):
            self.assertEqual(self.post("/stacks", body, auth=s)[1], {"error": err})
        # 추가와 제외는 서명한 승인이 붙어야 받는다(0.16). 서명은 root 프로세스가 확인하고, API 서버는 모양만 본다
        for path, body in (("/stacks", {"name": "app", "repo": "me/app"}), ("/stacks/remove", {"name": "app"}),
                           ("/stacks/remove", {"name": "app", "approval": {"payload": "", "signature": "s"}})):
            self.assertEqual(self.post(path, body, auth=s), (400, {"error": "signature_required"}), body)
        self.assertEqual(self.post("/stacks/remove", {"name": "app", "cleanup": "everything", "approval": AP}, auth=s), (400, {"error": "bad_request"}))
        self.assertEqual(self.post("/stacks", {"name": "app", "repo": "me/app", "approval": AP}, auth=s)[0], 202)
        self.assertEqual(self.post("/stacks/remove", {"name": "app", "approval": AP}, auth=s)[0], 202)
        self.assertEqual(self.post("/stacks/remove", {"name": "app", "cleanup": "all", "approval": AP}, auth=s)[0], 202)
        self.assertEqual(self.post("/stacks/redeploy", {"name": "app"}, auth=s)[0], 202)
        reqs = self.dropped()
        reqs.sort(key=lambda r: (["stack_add", "stack_remove", "stack_redeploy"].index(r["action"]), r.get("cleanup") or ""))
        self.assertEqual([(r["action"], r.get("cleanup"), r.get("approval")) for r in reqs],
                         [("stack_add", None, AP), ("stack_remove", "all", AP), ("stack_remove", "none", AP), ("stack_redeploy", None, None)])
        self.assertEqual((reqs[0]["repo"], reqs[0]["branch"], reqs[0]["template"], reqs[0]["account"], reqs[0]["otp"]),
                         ("me/app", "main", "compose", "alice", True))
        self.assertEqual(self.post("/session/end", auth=s)[0], 200)
        self.assertEqual(self.post("/stacks/remove", {"name": "app"}, auth=s)[1], {"error": "session_required"})
        serve._sessions["k"] = (time.time() - 1, "alice", True)           # 만료된 세션은 지워진다
        self.post("/stacks", {"name": "app", "repo": "me/app"}, auth="sgs_" + "y" * 30)
        self.assertNotIn("k", serve._sessions)

    def test_roles(self):
        """역할: API 서버가 막고(403), root 프로세스가 한 번 더 막는다. 바꾸면 로그인해 있던 세션에도 바로 반영된다."""
        admin.add_account("old", PW)                                    # 역할이 생기기 전의 기록처럼 만든다
        acc = a.load()
        del acc["old"]["role"]
        a.save(acc)
        admin.add_account("vera", PW, role="viewer")
        admin.add_account("dan", PW, role="deployer")
        self.assertEqual([a.role_of(a.load()[n]) for n in ("old", "vera", "dan")], ["admin", "viewer", "deployer"])
        self.assertEqual(a.role_of({"role": "root"}), "viewer")         # 모르는 값은 가장 낮게
        self.assertIn("deployer", admin.list_accounts())
        with self.assertRaises(ValueError):
            admin.add_account("x", PW, role="owner")

        def login(name):
            code, res = self.post("/session", {"username": name, "password": PW})
            self.assertEqual(code, 200)
            return res

        v, d, o = login("vera"), login("dan"), login("old")
        self.assertEqual((v["role"], v["can"]), ("viewer", {"signer": False, "redeploy": False, "stacks": False, "accounts": False}))
        self.assertEqual((d["role"], d["can"]), ("deployer", {"signer": True, "redeploy": True, "stacks": False, "accounts": False}))
        self.assertEqual((o["role"], o["can"]["stacks"]), ("admin", True))
        add = {"name": "app", "repo": "me/app", "approval": AP}
        self.assertEqual(self.post("/stacks", add, auth=v["session"]), (403, {"error": "forbidden"}))
        self.assertEqual(self.post("/stacks/redeploy", {"name": "app"}, auth=v["session"])[0], 403)
        self.assertEqual(self.post("/stacks", add, auth=d["session"])[0], 403)
        self.assertEqual(self.post("/stacks/remove", {"name": "app", "approval": AP}, auth=d["session"])[0], 403)
        self.assertEqual(self.post("/stacks/redeploy", {"name": "app"}, auth=d["session"])[0], 202)
        self.assertEqual(self.post("/stacks", add, auth=o["session"])[0], 202)
        # 이력 이어 받기: deployer 부터, 서명한 승인이 붙어야 한다(서명은 root 프로세스가 확인한다)
        hist = {"name": "app", "commit": "1" * 40}
        ap = {"payload": "signet-approve v1\n", "signature": "-----BEGIN SSH SIGNATURE-----"}
        self.assertEqual(self.post("/stacks/accept-history", dict(hist, approval=ap), auth=v["session"])[0], 403)
        self.assertEqual(self.post("/stacks/accept-history", hist, auth=d["session"]), (400, {"error": "signature_required"}))
        self.assertEqual(self.post("/stacks/accept-history", dict(hist, commit="x", approval=ap), auth=d["session"]),
                         (400, {"error": "invalid_commit"}))
        self.dropped()
        self.assertEqual(self.post("/stacks/accept-history", dict(hist, approval=ap), auth=d["session"]),
                         (202, {"status": "accepted", "action": "history_accept", "name": "app"}))
        got = self.dropped()[-1]
        self.assertEqual((got["action"], got["commit"], got["approval"], got["account"]), ("history_accept", "1" * 40, ap, "dan"))
        key = {"name": "pc", "public_key": KEY, "password": PW}
        self.assertEqual(self.post("/signers", dict(key, username="vera")), (403, {"error": "forbidden"}))
        self.assertEqual(self.post("/signers", dict(key, username="dan"))[0], 202)

        # 역할을 내리면 이미 받은 세션으로도 바로 안 된다. 계정을 지우면 세션이 끊긴다.
        admin.set_role("dan", "viewer")
        self.assertEqual(self.post("/stacks/redeploy", {"name": "app"}, auth=d["session"])[0], 403)
        admin.set_role("vera", "admin")
        self.assertEqual(self.post("/stacks", add, auth=v["session"])[0], 202)
        admin.remove_account("old")
        self.assertEqual(self.post("/stacks", add, auth=o["session"]), (401, {"error": "session_required"}))

        # root 프로세스: API 서버를 거치지 않고 놓인 요청도 계정과 역할을 다시 본다
        self.assertEqual(enroll.authorize({"account": "vera"}, "stacks"), "vera")
        for req, what in (({"account": "dan"}, "redeploy"), ({"account": "dan"}, "signer"),
                          ({"account": "old"}, "stacks"), ({}, "stacks"), ({"account": "../x"}, "redeploy")):
            with self.assertRaises(ValueError, msg=req):
                enroll.authorize(req, what)

    def test_commands_ask_before_lock(self):
        """비밀번호와 OTP 코드는 잠그기 전에 묻는다. 잠근 채 기다리면 그동안 앱의 요청이 모두 멈춘다."""
        held, asked = [], []

        class Lock:
            def __init__(self, name, wait=True):
                self.name = name

            def __enter__(self):
                held.append(self.name)

            def __exit__(self, *_):
                held.remove(self.name)

        def ask(kind, value):
            asked.append((kind, list(held)))
            return value

        def run(*argv):
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
                rc = admin.main(list(argv))
            return rc, out.getvalue()

        real = a.save
        with mock.patch.object(c, "Lock", Lock), mock.patch.object(admin.os, "geteuid", lambda: 0, create=True), \
                mock.patch.object(admin, "_password", lambda: ask("pw", PW)), \
                mock.patch.object(admin.shutil, "which", lambda n: None), \
                mock.patch.object(a, "totp_match", lambda *_: True), \
                mock.patch("builtins.input", lambda q: ask("otp", "123456")), \
                mock.patch.object(a, "save", lambda *x: ask("save", None) or real(*x)):
            self.assertEqual(run("add-account", "alice")[0], 0)
            self.assertEqual(run("passwd", "alice")[0], 0)
            self.assertEqual(run("set-otp", "alice")[0], 0)
            self.assertEqual(asked, [("pw", []), ("save", ["enroll"]), ("pw", []), ("save", ["enroll"]),
                                     ("otp", []), ("save", ["enroll"])])
            asked.clear()
            self.assertEqual(run("add-account", "alice")[0], 1)          # 이미 있는 이름은 비밀번호를 묻지 않고 거절한다
            self.assertEqual(run("passwd", "nobody")[0], 1)
            self.assertEqual(asked, [])
            self.assertEqual(run("add-account", "bob", "--role", "viewer")[0], 0)
            for bad in ([], ["nope"], ["passwd"], ["passwd", "a", "b"], ["add-account", "x", "viewer"], ["set-repos", "bob"]):
                rc, out = run(*bad)
                self.assertEqual((rc, "사용법" in out), (2, True), bad)
        acc = a.load()
        self.assertTrue(acc["alice"]["otp"]["secret"])
        self.assertEqual(a.role_of(acc["bob"]), "viewer")

    def test_remove_command_drops_tokens(self):
        """서버 명령으로 지워도 그 계정이 등록한 기기의 조회 토큰이 없어진다. 전에 남은 것은 같은 이름의 계정을 만들 때 없앤다."""
        self.addCleanup(setattr, enroll, "TOKENS", enroll.TOKENS)
        enroll.TOKENS = f"{self.d}/ops-tokens"

        def tokens(text=None):
            if text is not None:
                with open(enroll.TOKENS, "w") as f:
                    f.write(text)
            with open(enroll.TOKENS) as f:
                return f.read()

        admin.add_account("alice", PW)
        admin.add_account("dan", PW, role="deployer")
        keep = "b" * 64 + " pc2 alice\n" + "c" * 64 + " pc3\n"
        tokens("a" * 64 + " pc1 dan\n" + keep)
        self.assertIn("pc1", admin._job("remove-account", ["dan"])())
        self.assertEqual(tokens(), keep)
        tokens("a" * 64 + " pc1 dan\n" + keep)                          # 0.15.2 까지의 명령이 남긴 토큰
        admin.add_account("dan", PW, role="admin")
        self.assertEqual(tokens(), keep)

    def test_role_commands_and_screen(self):
        admin.add_account("alice", PW)
        self.assertEqual(a.load()["alice"]["role"], "admin")            # 기본 역할은 admin
        asked = []
        with mock.patch.object(admin.sys, "stdin", mock.Mock(isatty=lambda: True)), \
                mock.patch.object(admin, "_yes", lambda q: asked.append(q) or False):
            with self.assertRaises(ValueError):                         # 마지막 admin 을 내릴 때는 한 번 더 묻는다
                admin._job("set-role", ["alice", "viewer"])
            self.assertEqual((len(asked), a.role_of(a.load()["alice"])), (1, "admin"))
            admin.add_account("bob", PW)
            admin._job("set-role", ["alice", "deployer"])()             # admin 이 남아 있으면 묻지 않는다
            self.assertEqual(len(asked), 1)
        with self.assertRaises(ValueError):
            admin.set_role("alice", "boss")
        ev = [json.loads(l) for l in open(c.EVENTS)][-1]
        self.assertEqual((ev["type"], ev["account"], ev["role"]), ("account_changed", "alice", "deployer"))

        # 예전 설정(default_role, web_roles)은 읽지 않는다. 서버에서 만드는 계정은 정하지 않으면 admin 이다
        with open(f"{self.d}/projects.toml", "w") as f:
            f.write('[accounts]\nweb_requests = true\ndefault_role = "viewer"\n')
        admin.add_account("carol", PW)
        self.assertEqual(a.load()["carol"]["role"], "admin")
        self.assertFalse(hasattr(admin, "apply_request") or hasattr(enroll, "account_requests"))

    # ── 기본 웹 화면 ──

    def web(self, method, path, body=None, cookie=None, headers=None, raw_path=False):
        h = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        hd = {"Host": "ops.example.com"}
        if method == "POST":
            hd.update({"Content-Type": "application/json", "X-Signet-Web": "1"})
        if cookie:
            hd["Cookie"] = cookie
        hd.update(headers or {})
        hd = {k: v for k, v in hd.items() if v is not None}
        h.request(method, path if raw_path else f"/ops/v1{path}", json.dumps(body or {}).encode() if method == "POST" else None, hd)
        r = h.getresponse()
        data = r.read()
        res = types.SimpleNamespace(status=r.status, headers=r.headers, raw=data)
        try:
            res.json = json.loads(data or b"{}")
        except ValueError:
            res.json = None
        h.close()
        return res

    def sess(self, name, otp=None):
        """앱의 관리 세션."""
        code, res = self.post("/session", dict({"username": name, "password": PW}, **({"otp": otp} if otp else {})))
        self.assertEqual(code, 200, res)
        return res["session"]

    def app_get(self, path, tok=None):
        return self.web("GET", path, headers={"Authorization": "Bearer " + tok} if tok else None)

    def signer(self, name="pc1"):
        """서명 키를 만들어 허용 목록에 넣는다. 돌려주는 함수가 그 키로 서명한 승인을 만든다(앱이 하는 일)."""
        enroll.ALLOWED = f"{self.d}/allowed_signers"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/{name}"], check=True)
        t, k = open(f"{self.d}/{name}.pub").read().split()[:2]
        with open(enroll.ALLOWED, "a") as f:
            f.write(f'{name} namespaces="git" {t} {k}\n')
        open(f"{self.d}/server-id", "w").write("ab" * 16 + "\n")

        def approval(action, target, server="ab" * 16, ttl=300, nonce=None):
            exp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + ttl))
            payload = enroll.approval_text(server, action, target, nonce or os.urandom(16).hex(), exp)
            r = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", f"{self.d}/{name}", "-n", "signet-approve"],
                               input=payload.encode(), capture_output=True, check=True)
            return {"payload": payload, "signature": r.stdout.decode()}
        return approval

    def raw(self, req):
        """API 서버를 건너뛴 요청(API 서버가 뚫린 경우)."""
        with open(f"{self.d}/enroll/x{time.time_ns()}.json", "w") as f:
            json.dump(dict(req, action="manage"), f)
        os.chmod(f.name, 0o640)

    def web_login(self, name):
        r = self.web("POST", "/web/login", {"username": name, "password": PW})
        self.assertEqual(r.status, 200)
        return r.headers["Set-Cookie"].split(";")[0], r

    def test_web_sessions_survive_restart(self):
        """웹 세션 표를 적어 두면 API 서버가 다시 떠도 로그인이 이어진다. 파일에는 세션 값이 아니라 sha256 만 남는다."""
        serve.WEB.update(on=True, ttl=600, require_otp=False)
        serve._web.clear()
        store = f"{self.d}/web-sessions.json"
        serve.WEB_STORE["path"] = store
        self.addCleanup(lambda: (serve.WEB.update(on=False), serve.WEB_STORE.update(path=None), serve._web.clear()))
        admin.add_account("dan", PW, role="deployer")
        admin.add_account("vera", PW, role="viewer")

        cookie, _ = self.web_login("dan")
        cookie2, _ = self.web_login("vera")
        token = cookie.split("=", 1)[1]
        text = open(store).read()
        self.assertNotIn(token, text)
        self.assertEqual(os.stat(store).st_mode & 0o777, 0o600)
        self.assertEqual(len(json.loads(text)), 2)

        serve._web.clear()                                              # API 서버가 다시 뜬 모습
        self.assertEqual(self.web("GET", "/web/me", cookie=cookie).status, 401)
        self.assertEqual(serve.web_store_load(), 2)
        self.assertEqual(self.web("GET", "/web/me", cookie=cookie).json["account"], "dan")
        self.assertEqual(self.web("GET", "/web/me", cookie=cookie2).json["role"], "viewer")

        # 로그아웃한 세션은 파일에서도 빠진다. 다시 떠도 되살아나지 않는다
        self.assertEqual(self.web("POST", "/web/logout", cookie=cookie).status, 200)
        serve._web.clear()
        self.assertEqual(serve.web_store_load(), 1)
        self.assertEqual(self.web("GET", "/web/me", cookie=cookie).status, 401)
        self.assertEqual(self.web("GET", "/web/me", cookie=cookie2).status, 200)

        # 지워진 계정의 세션은 되살려도 유효하지 않는다(쓸 때마다 계정을 다시 본다)
        admin.remove_account("vera")
        serve._web.clear()
        serve.web_store_load()
        self.assertEqual(self.web("GET", "/web/me", cookie=cookie2).status, 401)

    def test_web_session_store_is_not_trusted(self):
        """적어 둔 표는 모양이 맞고, 만료 전이고, 지금의 세션 길이를 넘지 않는 것만 받는다."""
        serve.WEB.update(on=True, ttl=600, require_otp=False)
        serve._web.clear()
        store = f"{self.d}/web-sessions.json"
        serve.WEB_STORE["path"] = store
        self.addCleanup(lambda: (serve.WEB.update(on=False), serve.WEB_STORE.update(path=None), serve._web.clear()))
        now = time.time()
        k = lambda ch: ch * 64
        st = "0" * 64                                                    # 비밀번호·OTP 에 묶는 값(cred_stamp)
        with open(store, "w") as f:
            json.dump({
                k("a"): [now + 300, "dan", False, st],                      # 받는다
                k("b"): [now - 1, "dan", False, st],                        # 만료
                k("c"): [now + 86400 * 365, "dan", True, st],               # 세션 길이(600초)를 넘는 만료 시각
                k("d"): [now + 300, "../etc", False, st],                   # 계정 이름이 아님
                k("e"): [now + 300, "dan", "yes", st],                      # OTP 표시가 참·거짓이 아님
                k("f"): [True, "dan", False, st],
                "short": [now + 300, "dan", False, st],                     # sha256 이 아님
                k("g"): [now + 300, "dan", False],                      # 0.15.1 까지의 모양(묶는 값이 없다)
                k("i"): [now + 300, "dan", False, "x"],
                k("h"): "x",
            }, f)
        self.assertEqual(serve.web_store_load(), 1)
        self.assertEqual(list(serve._web), [k("a")])
        for junk in ("", "[1, 2]", "{", "null"):
            serve._web.clear()
            open(store, "w").write(junk)
            self.assertEqual(serve.web_store_load(), 0, junk)
        os.unlink(store)
        self.assertEqual(serve.web_store_load(), 0)                     # 파일이 없으면 빈 표로 시작한다
        os.symlink(f"{self.d}/accounts.json", store)                    # 심볼릭 링크는 따라가지 않는다
        self.assertEqual(serve.web_store_load(), 0)
        os.unlink(store)

        # 한도를 넘게 적혀 있으면 늦게 끝나는 것만 남긴다
        with open(store, "w") as f:
            json.dump({f"{i:064x}": [now + 10 + i, "dan", False, st] for i in range(serve.LIMITS["web_sessions"] + 5)}, f)
        serve._web.clear()
        self.assertEqual(serve.web_store_load(), serve.LIMITS["web_sessions"])
        self.assertNotIn(f"{0:064x}", serve._web)

    def test_sessions_end_when_password_or_otp_changes(self):
        """비밀번호나 OTP 를 바꾸면 그 전에 로그인한 세션은 끝난다. 바꾼 바로 그 세션만 이어 쓴다."""
        serve.WEB.update(on=True, ttl=600, require_otp=False)
        enroll.ENROLL = f"{self.d}/enroll"
        serve._web.clear()
        serve.WEB_STORE["path"] = f"{self.d}/web-sessions.json"
        self.addCleanup(lambda: (serve.WEB.update(on=False), serve.WEB_STORE.update(path=None), serve._web.clear()))
        admin.add_account("dan", PW, role="deployer")
        admin.add_account("vera", PW, role="viewer")
        app = lambda tok: self.app_get("/manage/me", tok).status    # noqa: E731
        web = lambda ck: self.web("GET", "/web/me", cookie=ck).status    # noqa: E731

        mine, other, (ck, _), vera = self.sess("dan"), self.sess("dan"), self.web_login("dan"), self.sess("vera")
        self.assertEqual(self.post("/manage/password", {"current": PW, "new": PW + "1"}, auth=mine)[0], 202)
        self.assertEqual((app(mine), app(other), web(ck)), (200, 200, 200))         # 아직 반영되지 않았다
        enroll.main()
        self.assertEqual((app(mine), app(other), web(ck), app(vera)), (200, 401, 401, 200))
        serve._web.clear()                                               # API 서버가 다시 떠도 되살아나지 않는다
        serve.web_store_load()
        self.assertEqual(web(ck), 401)

        # 서버에서 바꾸면 전부 끝난다
        admin.passwd("dan", PW)
        self.assertEqual(app(mine), 401)

        # OTP 를 켜도 같다
        mine, other, (ck, _) = self.sess("dan"), self.sess("dan"), self.web_login("dan")
        secret = self.post("/manage/otp", {"op": "begin", "current": PW}, auth=mine)[1]["secret"]
        self.assertEqual(self.post("/manage/otp", {"op": "confirm", "code": self.code(secret)}, auth=mine)[0], 202)
        enroll.main()
        self.assertTrue(a.load()["dan"].get("otp"))
        self.assertEqual((app(mine), app(other), web(ck)), (200, 401, 401))

    def test_self_change_needs_password_at_root(self):
        """API 서버가 뚫려 "자기 것"이라며 꾸민 요청: root 프로세스가 현재 비밀번호를 직접 맞춰 본다."""
        enroll.ENROLL = f"{self.d}/enroll"
        admin.add_account("boss", PW, role="admin")
        before = a.load()["boss"]
        sec, new = a.new_secret(), a.hash_password("attacker password")
        otp = {"op": "set_otp", "secret": sec, "code": self.code(sec)}
        outside = f"{self.d}/outside"
        with open(outside, "w") as f:
            f.write(PW)
        os.symlink(outside, f"{self.d}/run/proof-{'a' * 32}")
        for req in ({"op": "passwd", "pw": new}, otp):
            base = {"action": "manage", "account": "boss", "name": "boss", "otp": True, **req}
            for proof in (None, 1, "../outside", "proof-" + "0" * 32, "proof-" + "a" * 32, serve.leave_proof("wrong password")):
                with self.assertRaises(ValueError, msg=(req["op"], proof)):
                    enroll.manage({**base, "proof": proof})
            self.assertEqual(a.load()["boss"], before)
        self.assertTrue(os.path.exists(outside))
        self.assertEqual(os.listdir(f"{self.d}/run"), [])             # 읽은 임시 파일과 링크는 남지 않는다
        proof = serve.leave_proof(PW)
        self.assertEqual(os.stat(f"{self.d}/run/{proof}").st_mode & 0o777, 0o600)
        enroll.manage({"account": "boss", "name": "boss", **otp, "proof": proof})
        self.assertEqual(a.load()["boss"]["otp"]["secret"], sec)
        with self.assertRaises(ValueError):                             # 임시 파일은 한 번만 쓰인다
            enroll.manage({"account": "boss", "name": "boss", "op": "passwd", "pw": new, "proof": proof})

    def test_proof_never_reaches_request_file(self):
        admin.add_account("dan", PW, role="deployer")
        mine = self.sess("dan")
        self.assertEqual(self.post("/manage/password", {"current": PW, "new": PW + "1"}, auth=mine)[0], 202)
        self.assertNotIn(PW, json.dumps(self.dropped()))
        old = serve.leave_proof(PW)
        os.utime(f"{self.d}/run/{old}", (1, 1))
        serve.leave_proof(PW)
        self.assertFalse(os.path.exists(f"{self.d}/run/{old}"))       # 읽히지 않고 남은 임시 파일은 정리한다
        serve.PROOF_DIR["path"] = None                                   # 둘 곳이 없으면 받지 않는다
        self.assertEqual(self.post("/manage/password", {"current": PW, "new": PW + "1"}, auth=mine)[0], 500)

    def test_web_off_by_default(self):
        admin.add_account("alice", PW)
        self.assertFalse(serve.WEB["on"])
        self.assertEqual(self.web("POST", "/web/login", {"username": "alice", "password": PW}).status, 404)
        for p in ("/ops/ui/", "/ops/ui", "/ops/ui/app.js"):
            self.assertEqual(self.web("GET", p, raw_path=True).status, 404, p)
        self.assertEqual(self.web("GET", "/web/me").status, 401)

    def test_web_login_and_session(self):
        """웹 화면은 보기만 한다. 요청은 전부 앱의 관리 세션으로 받는다."""
        serve.WEB.update(on=True, ttl=600, require_otp=False)
        serve._web.clear()
        self.addCleanup(lambda: serve.WEB.update(on=False))
        admin.add_account("dan", PW, role="deployer")
        admin.add_account("vera", PW, role="viewer")
        admin.add_account("root1", PW, role="admin")
        with open(f"{self.d}/state/status.json", "w") as f:
            json.dump({"stacks": []}, f)
        with open(f"{self.d}/state/events.jsonl", "w") as f:
            f.write("".join(json.dumps({"id": f"{i:06d}", "type": "deploy_started"}) + "\n" for i in range(1, 8)))

        cookie, r = self.web_login("dan")
        sc = r.headers["Set-Cookie"]
        for attr in ("__Secure-signet_web=sgw_", "HttpOnly", "Secure", "SameSite=Strict", "Path=/ops", "Max-Age=600"):
            self.assertIn(attr, sc)
        self.assertEqual(r.json, {"status": "ok"})                      # 세션 값은 본문에 싣지 않는다
        me = self.web("GET", "/web/me", cookie=cookie).json
        self.assertEqual((me["account"], me["role"]), ("dan", "deployer"))
        self.assertNotIn("can", me)

        # 웹 세션으로 조회. 저장소 목록은 주지 않는다(admin 에게도). 세션이 없으면 401
        self.assertEqual(self.web("GET", "/status", cookie=cookie).json, {"stacks": []})
        self.assertEqual(self.web("GET", "/repos", cookie=cookie).status, 401)
        self.assertEqual(self.web("GET", "/repos", cookie=self.web_login("root1")[0]).status, 401)
        self.assertEqual(self.web("GET", "/status").status, 401)
        self.assertEqual(self.web("GET", "/status", cookie="__Secure-signet_web=sgw_" + "x" * 30).status, 401)
        tail = self.web("GET", "/events?tail=1&limit=3", cookie=cookie).json
        self.assertEqual(([e["id"] for e in tail["events"]], tail["cursor"]), (["000005", "000006", "000007"], "000007"))

        # 웹 세션으로는 아무것도 요청하지 못한다: 스택, 승인, 관리 전부
        go = {"name": "app"}
        rc = self.web_login("root1")[0]
        for ck in (cookie, rc):
            for path, body in (("/stacks/redeploy", go), ("/stacks/pause", go), ("/stacks", {"name": "x", "repo": "me/x"}),
                               ("/stacks/remove", go), ("/deploys/approve", dict(go, commit="a" * 40, action="approve")),
                               ("/manage/accounts", {"op": "remove", "name": "vera"}), ("/manage/password", {"current": PW, "new": PW + "1"}),
                               ("/manage/signers/approve", {"action": "reject", "fingerprint": "SHA256:" + "A" * 43})):
                self.assertEqual(self.web("POST", path, body, cookie=ck).json, {"error": "session_required"}, path)
            for path in ("/web/accounts", "/web/password", "/web/otp", "/web/settings", "/web/github", "/web/signers/approve"):
                self.assertEqual(self.web("POST", path, {}, cookie=ck).status, 404, path)   # 예전 경로는 없다
            self.assertEqual(self.web("GET", "/manage/me", cookie=ck).status, 401)
        self.assertEqual(self.dropped(), [])
        # 로그인 요청은 이 화면의 스크립트가 보낸 것만 받는다
        self.assertEqual(self.web("POST", "/web/login", {"username": "dan", "password": PW}, headers={"X-Signet-Web": None}).status, 403)
        self.assertEqual(self.web("POST", "/web/login", {"username": "dan", "password": PW}, headers={"Origin": "https://evil.example"}).status, 403)

        # 같은 요청을 앱의 관리 세션으로 보내면 받는다
        tok = self.sess("dan")
        self.assertEqual(self.post("/stacks/redeploy", go, auth=tok)[0], 202)
        self.assertEqual(self.post("/deploys/approve", dict(go, commit="a" * 40, action="approve"), auth=tok)[0], 202)
        got = self.dropped()
        self.assertEqual([(r["action"], r["decision"], r["via"], r["account"]) for r in got if r.get("action") == "deploy_approve"],
                         [("deploy_approve", "approve", "session", "dan")])

        # 계정을 지우면 웹 세션이 끊긴다. 로그아웃, 만료
        vc, _ = self.web_login("vera")
        self.assertEqual(self.web("GET", "/status", cookie=vc).status, 200)
        admin.remove_account("dan")
        self.assertEqual(self.web("GET", "/web/me", cookie=cookie).status, 401)
        out = self.web("POST", "/web/logout", cookie=vc)
        self.assertIn("Max-Age=0", out.headers["Set-Cookie"])
        self.assertEqual(self.web("GET", "/status", cookie=vc).status, 401)
        vc, _ = self.web_login("vera")
        with serve._lock:
            for k in serve._web:
                serve._web[k] = (time.time() - 1,) + serve._web[k][1:]
        self.assertEqual(self.web("GET", "/status", cookie=vc).status, 401)

        # OTP 가 필수인 서버: 켜지 않은 계정은 웹에 로그인은 되지만 볼 수 없다. OTP 는 앱에서 켠다
        serve.WEB["require_otp"] = True
        self.addCleanup(serve.WEB.update, require_otp=False)
        lc = self.web_login("vera")[0]
        me = self.web("GET", "/web/me", cookie=lc).json
        self.assertEqual((me["otp_required"], me["otp"]), (True, False))
        self.assertEqual(self.web("GET", "/status", cookie=lc).json, {"error": "otp_setup_required"})

    def test_web_remembers_this_browser(self):
        """이 브라우저에서 OTP 요구 안 함: OTP 로 로그인하며 고르면 30일 동안 그 브라우저는 코드를 묻지 않는다."""
        serve.WEB.update(on=True, ttl=600, require_otp=False)
        serve._web.clear()
        self.addCleanup(lambda: serve.WEB.update(on=False))
        admin.add_account("boss", PW, role="admin")
        admin.add_account("vera", PW, role="viewer")
        sec = a.new_secret()
        admin.set_otp("boss", code=self.code(sec, -1), secret=sec)
        b = {"username": "boss", "password": PW}
        login = lambda body, ck=None: self.web("POST", "/web/login", body, cookie=ck)    # noqa: E731
        dev = lambda r: next((v.split(";")[0] for v in r.headers.get_all("Set-Cookie") if v.startswith("__Secure-signet_dev=")), None)    # noqa: E731
        self.assertEqual(login(b).json, {"error": "otp_required"})
        r = login(dict(b, otp=self.code(sec, -1)))
        self.assertEqual((r.status, dev(r)), (200, None))                # 고르지 않으면 주지 않는다
        r = login(dict(b, otp=self.code(sec), remember=True))
        ck = dev(r)
        self.assertEqual(r.status, 200)
        full = next(v for v in r.headers.get_all("Set-Cookie") if v.startswith("__Secure-signet_dev="))
        for attr in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/ops", "Max-Age=2592000"):
            self.assertIn(attr, full)
        self.assertNotIn(sec, full)
        r = login(b, ck)                                                 # 코드 없이 들어가고, OTP 를 확인한 세션이다
        self.assertEqual(r.status, 200)
        self.assertTrue(self.web("GET", "/web/me", cookie=r.headers["Set-Cookie"].split(";")[0]).json["otp"])
        self.assertIsNone(dev(r))                                        # 기한을 늘려 주지 않는다
        # 표가 있어 코드를 묻지 않는 로그인에 아무 코드나 붙여 보내도 새 표를 주지 않는다(표 하나로 끝없이 늘리지 못한다)
        for code in ("000000", "x", self.code(sec, 1)):
            r = login(dict(b, otp=code, remember=True), ck)
            self.assertEqual((r.status, dev(r)), (200, None), code)
        # 비밀번호는 여전히 필요하다. 남의 표, 고친 표, 기한이 지난 표는 유효하지 않는다
        self.assertEqual(login(dict(b, password="wrong password"), ck).status, 401)
        name, exp, mac = ck.split("=", 1)[1].rsplit(".", 2)
        for bad in (f"vera.{exp}.{mac}", f"{name}.{int(exp) + 1}.{mac}", f"{name}.{exp}.{'0' * 64}",
                    f"{name}.{int(time.time()) - 5}.{serve.H.device_mac(name, a.load()[name], int(time.time()) - 5)}"):
            self.assertEqual(login(b, "__Secure-signet_dev=" + bad).json, {"error": "otp_required"}, bad)
        # 앱의 로그인(관리 세션)과 키 등록에는 쓰이지 않는다
        self.assertEqual(self.web("POST", "/session", b, cookie=ck).json, {"error": "otp_required"})
        # OTP 를 켜지 않은 계정에는 주지 않는다
        self.assertIsNone(dev(login({"username": "vera", "password": PW, "remember": True})))
        # 비밀번호나 OTP 가 바뀌면 예전 표는 못 쓴다
        admin.passwd("boss", PW + "9")
        self.assertEqual(login(dict(b, password=PW + "9"), ck).json, {"error": "otp_required"})

    def test_manage_settings(self):
        """설정: admin 이 앱에서 바꾼다. 끄는 것은 허용된 서명 키로 서명한 승인이 있어야 한다. root 프로세스가 서명을 본다."""
        enroll.ENROLL = f"{self.d}/enroll"
        enroll.REVOKED, enroll.PENDING = f"{self.d}/revoked", f"{self.d}/pending.json"
        admin.add_account("root1", PW, role="admin")
        admin.add_account("dan", PW, role="deployer")
        sign = self.signer()
        rt, dt = self.sess("root1"), self.sess("dan")
        put = lambda k, v, tok, ap=None: self.post("/manage/settings", dict({"key": k, "value": v}, **({"approval": ap} if ap else {})), auth=tok)    # noqa: E731
        self.assertEqual(self.app_get("/manage/settings", rt).json, {"signer_approval": True, "require_otp": False})
        self.assertEqual(self.app_get("/manage/settings", dt).status, 403)
        self.assertEqual(self.app_get("/manage/settings").status, 401)
        me = self.app_get("/manage/me", dt).json
        self.assertEqual((me["account"], me["role"], me["can"], me["server_id"]),
                         ("dan", "deployer", {"redeploy": True, "stacks": False, "accounts": False}, "ab" * 16))
        self.assertEqual(put("signer_approval", False, dt)[0], 403)
        self.assertEqual(put("nope", True, rt)[0], 400)
        self.assertEqual(put("signer_approval", False, rt)[1], {"error": "fixed"})     # 키 등록 승인은 끌 수 없다(0.13)
        self.assertEqual(put("require_otp", False, rt)[1], {"error": "signature_required"})
        self.assertEqual(put("require_otp", True, rt)[0], 202)              # 조이는 것은 서명 없이 된다
        enroll.main()
        self.assertEqual(a.site_settings(self.d), {"require_otp": True})
        admin.set_otp("root1", code=self.code(sec := a.new_secret(), -1), secret=sec)
        rt = self.sess("root1", self.code(sec))
        # API 서버를 건너뛴 요청: 서명이 없거나, 다른 설정·다른 서버에 낸 승인이거나, 기한이 지났다
        base = {"op": "setting", "key": "require_otp", "value": False, "account": "root1", "otp": True}
        self.raw(base)
        self.raw(dict(base, approval=sign("setting_off", "signer_approval")))
        self.raw(dict(base, approval=sign("setting_off", "require_otp", server="cd" * 16)))
        self.raw(dict(base, approval=sign("setting_off", "require_otp", ttl=-5)))
        self.raw(dict(base, approval=sign("setting_off", "require_otp", ttl=7200)))
        forged = sign("setting_off", "signer_approval")
        self.raw(dict(base, approval={"payload": forged["payload"].replace("signer_approval", "require_otp"), "signature": forged["signature"]}))
        enroll.main()
        self.assertEqual(a.site_settings(self.d), {"require_otp": True})
        ok = sign("setting_off", "require_otp")
        self.assertEqual(put("require_otp", False, rt, ok)[0], 202)
        enroll.main()
        self.assertEqual(a.site_settings(self.d), {"require_otp": False})
        self.assertEqual(put("require_otp", True, rt)[0], 202)
        self.assertEqual(put("require_otp", False, rt, ok)[0], 202)          # 같은 승인을 다시 쓰지 못한다
        enroll.main()
        self.assertEqual(a.site_settings(self.d), {"require_otp": True})
        self.assertEqual(os.stat(enroll.USED).st_mode & 0o777, 0o600)

    def test_manage(self):
        """앱의 관리: API 서버는 세션·역할·형식만 보고 내려놓고, root 프로세스가 다시 검사해 반영한다."""
        enroll.ENROLL, enroll.TOKENS = f"{self.d}/enroll", f"{self.d}/tok"
        enroll.REVOKED, enroll.PENDING = f"{self.d}/revoked", f"{self.d}/pending.json"
        c.GH_TOKEN_FILE, c.GH_OWNER_FILE = f"{self.d}/gh-token", f"{self.d}/gh-owner"
        admin.add_account("root1", PW, role="admin")
        admin.add_account("dan", PW, role="deployer")
        sign = self.signer("signpc")
        rc, dc = self.sess("root1"), self.sess("dan")
        self.dropped()
        S = types.SimpleNamespace
        self.web_post = lambda path, body, tok: S(**dict(zip(("status", "json"), self.post(path, body, auth=tok))))

        def run():
            enroll.main()
            return a.load()

        # 계정 목록: admin 만
        self.assertEqual(self.app_get("/manage/accounts", dc).status, 403)
        self.assertEqual(self.app_get("/manage/accounts").status, 401)
        got = self.app_get("/manage/accounts", rc).json
        self.assertEqual([(x["name"], x["role"], x["otp"], x["me"]) for x in got["accounts"]],
                         [("dan", "deployer", False, False), ("root1", "admin", False, True)])
        self.assertNotIn("pw", json.dumps(got))
        self.assertEqual(self.app_get("/manage/me", rc).json["can"]["accounts"], True)

        # 추가·역할·비밀번호·삭제
        post = lambda body, ck=rc: self.web_post("/manage/accounts", body, ck)     # noqa: E731
        rec = a.hash_password(PW)                                       # 서명이 필요한 일에는 앱이 scrypt 기록을 만든다
        ok_add = lambda **k: dict({"op": "add", "name": "eve", "pw": rec, "role": "viewer",            # noqa: E731
                                   "approval": sign("account_add", f"eve:viewer:{rec['hash'][:16]}")}, **k)
        self.assertEqual(post(ok_add(), dc).status, 403)
        self.assertEqual(post({"op": "add", "name": "eve", "password": PW, "role": "viewer"}).json, {"error": "signature_required"})
        self.assertEqual(post(ok_add(pw=None, password="short")).json, {"error": "weak_password"})
        self.assertEqual(post(ok_add(name="Eve!")).status, 400)
        self.assertEqual(post(ok_add(role="owner")).json, {"error": "invalid_role"})
        self.assertEqual(post({"op": "remove", "name": "root1"}).json, {"error": "self"})
        self.assertEqual(post({"op": "role", "name": "root1", "role": "viewer"}).json, {"error": "self"})
        self.dropped()
        self.raw({"op": "add", "name": "eve", "role": "viewer", "pw": a.hash_password(PW + "z"), "account": "root1",
                  "approval": ok_add()["approval"]})                     # API 서버가 비밀번호를 바꿔 넣으면 승인이 맞지 않는다
        self.raw({"op": "add", "name": "eve", "role": "admin", "pw": rec, "account": "root1",
                  "approval": ok_add()["approval"]})                     # 역할을 바꿔 넣어도
        self.assertNotIn("eve", run())
        self.assertEqual(post(ok_add()).status, 202)
        for fn in glob.glob(f"{self.d}/enroll/*.json"):                 # 요청 파일에 비밀번호 원문이 없다
            self.assertNotIn(PW, open(fn).read())
        acc = run()
        self.assertEqual(a.role_of(acc["eve"]), "viewer")
        self.assertTrue(a.check_password(acc, "eve", PW))
        post({"op": "role", "name": "eve", "role": "deployer"})
        post({"op": "passwd", "name": "eve", "password": PW + "2"})     # admin·승인자가 아니면 서명 없이
        self.assertEqual(post({"op": "role", "name": "eve", "role": "admin"}).json, {"error": "signature_required"})
        self.raw({"op": "role", "name": "eve", "role": "admin", "account": "root1"})
        acc = run()
        self.assertEqual(a.role_of(acc["eve"]), "deployer")
        self.assertTrue(a.check_password(acc, "eve", PW + "2"))
        post({"op": "remove", "name": "eve"})
        self.assertNotIn("eve", run())

        # 남의 비밀번호·OTP 재설정: 자기 것은 /manage/accounts 로 못 한다. 다른 admin 과 배포 승인자는 서명이 필요하다
        admin.add_account("boss", PW, role="admin")
        admin.add_account("amy", PW, role="deployer")
        sec = a.new_secret()
        admin.set_otp("amy", code=self.code(sec, -1), secret=sec)
        c.write_json(f"{c.STATE}/status.json", {"stacks": [{"name": "shop", "approval": {"approvers": ["amy"]}}]})
        with open(f"{self.d}/projects.toml", "a") as f:
            f.write('\n[stacks.shop]\nrepo = "octocat/shop"\nbranch = "main"\ndeploy_dir = "/srv/shop"\napprovers = ["amy"]\n')
        for op in ({"op": "passwd", "name": "root1", "password": PW + "x"}, {"op": "clear_otp", "name": "root1"}):
            self.assertEqual(post(op).json, {"error": "self"})
        for who in ("boss", "amy"):
            self.assertEqual(post({"op": "passwd", "name": who, "password": PW + "x"}).json, {"error": "signature_required"})
            self.assertEqual(post({"op": "clear_otp", "name": who}).json, {"error": "signature_required"})
        self.dropped()
        self.raw({"op": "clear_otp", "name": "amy", "account": "root1"})                  # API 서버를 건너뛰어도
        self.raw({"op": "passwd", "name": "boss", "pw": a.hash_password(PW + "x"), "account": "root1"})
        self.raw({"op": "clear_otp", "name": "root1", "account": "root1"})
        self.raw({"op": "clear_otp", "name": "amy", "account": "root1", "approval": sign("account_reset", "clear_otp:boss")})
        new = a.hash_password(PW + "y")
        reset = sign("account_reset", f"passwd:boss:{new['hash'][:16]}")
        self.raw({"op": "clear_otp", "name": "boss", "account": "root1", "approval": reset})   # 비밀번호 승인으로 OTP 를
        self.raw({"op": "passwd", "name": "boss", "pw": a.hash_password(PW + "z"), "account": "root1", "approval": reset})
        acc = run()
        self.assertTrue(acc["amy"].get("otp") and acc["root1"] is not None)
        self.assertTrue(a.check_password(acc, "boss", PW))
        self.assertEqual(post({"op": "clear_otp", "name": "amy", "approval": sign("account_reset", "clear_otp:amy")}).status, 202)
        self.assertEqual(post({"op": "passwd", "name": "boss", "pw": new, "approval": reset}).status, 202)
        acc = run()
        self.assertFalse(acc["amy"].get("otp"))
        self.assertTrue(a.check_password(acc, "boss", PW + "y"))
        open(f"{self.d}/projects.toml", "w").write("")
        os.unlink(f"{c.STATE}/status.json")
        for n in ("boss", "amy"):
            admin.remove_account(n)

        # 자기 비밀번호: 누구나, 현재 비밀번호를 확인한다
        self.assertEqual(self.web_post("/manage/password", {"current": "wrong", "new": PW + "3"}, dc).status, 403)
        self.assertEqual(self.web_post("/manage/password", {"current": PW, "new": PW + "3"}, dc).status, 202)
        self.assertTrue(a.check_password(run(), "dan", PW + "3"))

        # root 프로세스의 재검사: API 서버를 건너뛴 요청, 내려간 역할, 마지막 admin
        raw = self.raw
        raw({"op": "add", "name": "mallory", "role": "admin", "pw": a.hash_password(PW), "account": "dan"})
        raw({"op": "add", "name": "mallory", "role": "admin", "pw": a.hash_password(PW)})
        raw({"op": "passwd", "name": "root1", "pw": a.hash_password(PW), "account": "dan"})
        raw({"op": "remove", "name": "root1", "account": "root1"})
        raw({"op": "role", "name": "root1", "role": "viewer", "account": "root1"})
        acc = run()
        self.assertNotIn("mallory", acc)
        self.assertEqual(a.role_of(acc["root1"]), "admin")
        self.assertTrue(a.check_password(acc, "root1", PW))
        kinds = [json.loads(line)["type"] for line in open(c.EVENTS)]
        self.assertGreaterEqual(kinds.count("admin_rejected"), 5)
        with open(c.EVENTS) as f:                                       # 누구의 요청이 거부됐는지 앱이 가려낸다
            who = [e.get("account") for e in map(json.loads, f) if e["type"] == "admin_rejected"]
        self.assertIn("dan", who)
        self.assertIn(None, who)                                        # 계정을 적지 않은 요청

        # GitHub: 토큰과 소유자
        gh = lambda body, ck=rc: self.web_post("/manage/github", body, ck)         # noqa: E731
        tok = "github_pat_" + "A1b2" * 10
        self.assertEqual(gh({"op": "token", "token": tok}, dc).status, 403)
        self.assertEqual(gh({"op": "token", "token": "hello"}).json, {"error": "invalid_token"})
        self.assertEqual(gh({"op": "token", "token": tok}).status, 202)
        # 소유자 추가는 믿는 저장소를 넓힌다: 서명한 승인이 있어야 한다
        self.assertEqual(gh({"op": "owner_add", "owner": "my-org"}).json, {"error": "signature_required"})
        self.assertEqual(gh({"op": "owner_add", "owner": "bad name"}).status, 400)
        raw({"op": "owner_add", "owner": "evil-org", "account": "root1"})
        raw({"op": "owner_add", "owner": "evil-org", "account": "root1", "approval": sign("owner_add", "my-org")})
        self.assertEqual(gh({"op": "owner_add", "owner": "my-org", "approval": sign("owner_add", "my-org")}).status, 202)
        run()
        self.assertEqual(open(c.GH_TOKEN_FILE).read(), tok + "\n")
        self.assertEqual(os.stat(c.GH_TOKEN_FILE).st_mode & 0o777, 0o600)
        self.assertEqual(c.added_owners(), ["my-org"])
        self.assertIn("my-org", c.owners({}))
        events = open(c.EVENTS).read()
        self.assertNotIn(tok, events)                                   # 토큰은 이벤트에 싣지 않는다
        gh({"op": "owner_remove", "owner": "My-Org"})
        run()
        self.assertEqual(c.added_owners(), [])

        # 서명 키 제거
        open(enroll.ALLOWED, "a").write('alice namespaces="git" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOoLg57JMLotmV0B4KAUwnSYNJhsr8XsnFcOXT/WotSf\n')
        self.assertEqual(self.web_post("/manage/signers/remove", {"name": "alice"}, dc).status, 403)
        self.assertEqual(self.web_post("/manage/signers/remove", {"name": "alice"}, rc).status, 202)
        run()
        self.assertNotIn("alice", open(enroll.ALLOWED).read())
        gone = [e for e in map(json.loads, open(c.EVENTS)) if e["type"] == "signer_removed"][-1]
        self.assertEqual((gone["principal"], gone["account"]), ("alice", "root1"))     # 누가 폐기했는지 남는다
        self.assertIn("root1 계정이 폐기했습니다", gone["detail"])

        self.dropped()

        # 꺼 둔 서버: API 서버가 내려놓은 관리 요청이라도 root 프로세스가 반영하지 않는다(API 서버가 뚫린 경우)
        rejected = lambda: sum(json.loads(line)["type"] == "admin_rejected" for line in open(c.EVENTS))   # noqa: E731
        n = rejected()
        for off in ("remote_admin", "web_admin"):                       # 예전 이름(web_admin)도 읽는다
            open(f"{self.d}/projects.toml", "w").write(f"[ops]\n{off} = false\n")
            # 서명한 승인이 필요 없는 일이라야 이 설정만으로 막힌 것을 안다
            raw({"op": "role", "name": "dan", "role": "viewer", "account": "root1"})
            self.assertEqual(a.role_of(run()["dan"]), "deployer", off)
        raw({"op": "passwd", "name": "dan", "pw": a.hash_password(PW + "4"), "account": "dan", "proof": serve.leave_proof(PW + "3")})
        acc = run()
        self.assertTrue(a.check_password(acc, "dan", PW + "4"))        # 자기 비밀번호는 원격 관리를 꺼도 된다
        self.assertEqual(rejected(), n + 2)
        serve.ADMIN["on"] = False
        self.addCleanup(serve.ADMIN.update, on=True)
        self.assertEqual(self.web_post("/manage/accounts", {"op": "remove", "name": "dan"}, rc).status, 404)

    def test_what_each_role_sees(self):
        """서버 관리에 쓰는 값(막은 주소, 토큰 상태, 백업, 업데이트, 소유자, 저장소 목록, 기다리는 키의 주소)은 admin 에게만."""
        serve.WEB.update(on=True, ttl=600, require_otp=False)
        serve._web.clear()
        self.addCleanup(lambda: serve.WEB.update(on=False))
        admin.add_account("root1", PW, role="admin")
        admin.add_account("dan", PW, role="deployer")
        c.write_json(f"{c.STATE}/status.json", {
            "stacks": [], "github": {"token": "ok"}, "backups": {"db": {}}, "remote_stacks": {"owners": ["octocat"]},
            "host": {"disk": {}, "ssh_banned": ["203.0.113.9"], "updates": {"n": 3}}})
        c.write_json(f"{c.STATE}/signers.json", {"signers": [], "pending": [
            {"principal": "pc9", "fingerprint": "SHA256:x", "ip": "203.0.113.9", "account": "dan"}]})
        c.write_json(f"{c.STATE}/repos.json", {"repos": [{"full_name": "octocat/app"}]})
        rt, dt = self.web_login("root1")[0], self.web_login("dan")[0]
        get = lambda path, ck: self.web("GET", path, cookie=ck)
        full = get("/status", rt).json
        self.assertIn("203.0.113.9", full["host"]["ssh_banned"])
        mine = get("/status", dt).json
        self.assertEqual(sorted(mine), ["host", "stacks"])
        self.assertEqual(mine["host"], {"disk": {}})
        self.assertEqual(get("/signers", dt).json["pending"],
                         [{"principal": "pc9", "fingerprint": "SHA256:x"}])
        self.assertEqual(get("/signers", rt).json["pending"][0]["ip"], "203.0.113.9")
        self.assertEqual(get("/repos", dt).status, 401)                   # 웹 화면은 저장소 목록을 보지 않는다
        self.addCleanup(setattr, serve, "TOKENS", serve.TOKENS)
        serve.TOKENS = f"{self.d}/ops-tokens"
        h = lambda t: hashlib.sha256(t.encode()).hexdigest()
        open(serve.TOKENS, "w").write(f"{h('sgt_dan')} pcd dan\n{h('sgt_root')} pcr root1\n")
        self.assertEqual(self.app_get("/repos", "sgt_dan").status, 403)    # 앱: admin 만
        self.assertEqual(self.app_get("/repos", "sgt_root").status, 200)

    def test_session_table_and_rechecks(self):
        """한 계정이 로그인을 반복해 남의 세션을 밀어내지 못한다. 현재 비밀번호 재확인은 틀린 시도로 센다."""
        admin.add_account("root1", PW, role="admin")
        admin.add_account("dan", PW, role="deployer")
        rt = self.sess("root1")
        for _ in range(serve.LIMITS["sessions"] * 2):
            dt = self.sess("dan")
        self.assertEqual(sum(1 for v in serve._sessions.values() if v[1] == "dan"), serve.per_account())
        self.assertEqual([v[1] for v in serve._sessions.values()].count("root1"), 1)    # root1 의 세션은 살아 있다
        S = types.SimpleNamespace
        self.web_post = lambda path, body, tok: S(**dict(zip(("status", "json"), self.post(path, body, auth=tok))))
        serve._fails.clear()
        for i in range(serve.FAIL_IP):
            self.assertEqual(self.web_post("/manage/password", {"current": "wrong", "new": PW + "9"}, dt).status, 403)
        self.assertEqual(self.web_post("/manage/password", {"current": PW, "new": PW + "9"}, dt).status, 429)
        serve._fails.clear()
        self.assertEqual(self.web_post("/manage/password", {"current": PW, "new": PW + "9"}, dt).status, 202)

    def test_root_checks_otp_when_required(self):
        """OTP 필수인 서버: root 프로세스도 OTP 를 확인한 요청만 받는다."""
        enroll.ENROLL = f"{self.d}/enroll"
        admin.add_account("root1", PW, role="admin")
        c.write_json(f"{self.d}/settings.json", {"require_otp": True}, 0o644)
        admin.add_account("eve", PW, role="viewer")
        self.raw({"op": "role", "name": "eve", "role": "deployer", "account": "root1"})
        enroll.main()
        self.assertEqual(a.role_of(a.load()["eve"]), "viewer")
        self.raw({"op": "role", "name": "eve", "role": "deployer", "account": "root1", "otp": True})
        enroll.main()
        self.assertEqual(a.role_of(a.load()["eve"]), "deployer")

    def test_web_static_files(self):
        serve.WEB.update(on=True)
        self.addCleanup(lambda: serve.WEB.update(on=False))
        admin.add_account("alice", PW)
        r = self.web("GET", "/ops/ui/", raw_path=True)
        self.assertEqual(r.status, 200)
        self.assertIn(b'<script src="app.js">', r.raw)
        self.assertNotIn(b"<script>", r.raw)                            # 인라인 스크립트·스타일이 없다
        self.assertNotIn(b"style=", r.raw)
        csp = r.headers["Content-Security-Policy"]
        for part in ("default-src 'none'", "script-src 'self'", "frame-ancestors 'none'", "form-action 'none'"):
            self.assertIn(part, csp)
        self.assertEqual((r.headers["X-Content-Type-Options"], r.headers["Referrer-Policy"], r.headers["Cache-Control"]),
                         ("nosniff", "no-referrer", "no-store"))
        self.assertEqual(self.web("GET", "/ops/ui", raw_path=True).status, 308)
        self.assertIn("javascript", self.web("GET", "/ops/ui/app.js", raw_path=True).headers["Content-Type"])
        self.assertIn("text/css", self.web("GET", "/ops/ui/app.css", raw_path=True).headers["Content-Type"])
        for p in ("/ops/ui/index.html", "/ops/ui/../signet/serve.py", "/ops/ui/%2e%2e/run.py", "/ops/ui/app.js/x", "/ops/ui//etc/passwd"):
            self.assertEqual(self.web("GET", p, raw_path=True).status, 404, p)
        # 서버가 준 글자를 마크업으로 풀어 넣는 길을 쓰지 않는다
        js = open(os.path.join(serve.WEB_DIR, "app.js"), encoding="utf-8").read()
        for word in ("innerHTML", "insertAdjacentHTML", "outerHTML", "document.write", "eval(", "new Function"):
            self.assertNotIn(word, js)
        for fn in ("index.html", "app.css", "app.js"):                  # 외부 자원을 부르지 않는다
            text = open(os.path.join(serve.WEB_DIR, fn), encoding="utf-8").read()
            self.assertNotRegex(text, r"(?:src|href)=[\"\']https?://|url\(\s*[\"\']?https?://|@import")

    def test_event_numbers_compare_as_numbers(self):
        """이벤트 번호가 7자리로 늘어나도 순서가 맞다(문자열로 비교하면 1000000 이 999999 보다 앞이 된다)."""
        ids = ["999998", "999999", "1000000", "1000001"]
        with open(f"{serve.STATE}/events.jsonl", "w") as f:
            for i in ids:
                f.write(json.dumps({"id": i}) + "\n")

        def ask(**q):
            got = {}
            serve.H.events(types.SimpleNamespace(send=lambda code, obj: got.update(obj)),
                           {k: str(v) for k, v in q.items()})
            return [e["id"] for e in got["events"]], got["cursor"]
        self.assertEqual(ask(since="999999", wait=0), (["1000000", "1000001"], "1000001"))
        self.assertEqual(ask(since="1000001", wait=0), ([], "1000001"))
        self.assertEqual(ask(since="2000000", wait=0)[0], ids)             # 서버 기록이 초기화됨
        self.assertEqual(ask(since="abc", wait=0)[0], ids)                 # 번호가 아니면 처음부터

    def test_filtered_events_do_not_hold_back_the_rest(self):
        """볼 수 없는 이벤트가 한 묶음을 넘게 이어져도, 그 뒤의 볼 수 있는 이벤트를 기다리지 않고 준다."""
        with open(f"{serve.STATE}/events.jsonl", "w") as f:
            for i in range(1, 251):
                f.write(json.dumps({"id": f"{i:06d}", "type": "deploy_failed", "severity": "critical",
                                    "stack": "web" if i in (241, 242) else "other"}) + "\n")

        def ask(since):
            got = {}
            serve.H.events(types.SimpleNamespace(send=lambda code, obj: got.update(obj), seen={"web"}, full=True),
                           {"since": since, "wait": "0"})
            return [e["id"] for e in got["events"]], got["cursor"]
        self.assertEqual(ask("000000"), (["000241", "000242"], "000250"))
        self.assertEqual(ask("000242"), ([], "000250"))                    # 볼 것이 없어도 위치는 끝으로 간다
        # 방금 추가했거나 뺀 스택은 아직(이제) status 에 없다. 이벤트에 적힌 저장소로 본다
        with open(f"{serve.STATE}/events.jsonl", "a") as f:
            for i, (kind, repo) in enumerate((("stack_added", "octocat/Blog"), ("stack_removed", "octocat/blog"), ("stack_added", "octocat/x")), 251):
                f.write(json.dumps({"id": f"{i:06d}", "type": kind, "severity": "critical", "stack": "new", "repo": repo}) + "\n")
        got = {}
        serve.H.events(types.SimpleNamespace(send=lambda code, obj: got.update(obj), seen={"web"}, repos={"octocat/blog"}, full=True),
                       {"since": "000250", "wait": "0"})
        self.assertEqual(([e["id"] for e in got["events"]], got["cursor"]), (["000251", "000252"], "000253"))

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

    def test_signer_approval_needs_a_signature(self):
        """키 승인: 이미 허용된 키로 서명한 승인이 있어야 한다. 계정과 OTP 만으로는 안 된다. root 프로세스가 서명을 본다."""
        enroll.ENROLL, enroll.TOKENS = f"{self.d}/enroll", f"{self.d}/tok"
        enroll.REVOKED, enroll.PENDING = f"{self.d}/revoked", f"{self.d}/pending.json"
        open(enroll.TOKENS, "w").close()
        admin.add_account("boss", PW, role="admin")
        admin.add_account("dan", PW, role="deployer")
        sec = a.new_secret()
        admin.set_otp("boss", code=self.code(sec, -1), secret=sec)
        sign = self.signer("pc1")
        key = "AAAAC3NzaC1lZDI1NTE5AAAAI" + "B" * 43
        enroll.apply({"principal": "pc2", "key_type": "ssh-ed25519", "key": key, "token_sha256": "e" * 64,
                      "ip": "1.2.3.4", "otp": True, "account": "boss"})
        fp = enroll.pending()[0]["fingerprint"]                       # 둘째 키부터는 admin 이 보내도 기다린다
        body = {"action": "approve", "fingerprint": fp}
        bt, dt = self.sess("boss", self.code(sec)), self.sess("dan")
        ask = lambda b, tok: self.post("/manage/signers/approve", b, auth=tok)    # noqa: E731

        self.assertEqual(ask(dict(body, approval=sign("signer_approve", fp)), dt)[0], 403)
        self.assertEqual(ask(body, bt)[1], {"error": "signature_required"})
        self.assertEqual(ask(dict(body, fingerprint="x"), bt)[0], 400)
        self.assertEqual(ask(dict(body, approval={"payload": "x" * 2000, "signature": "y"}), bt)[1], {"error": "signature_required"})
        # API 서버를 건너뛴 요청: 서명 없음, 다른 키에 낸 승인, 허용되지 않은 키의 서명, 커밋 서명 용도(git)로 한 서명
        base = {"op": "signer_approve", "fingerprint": fp, "account": "boss", "otp": True}
        self.raw(base)
        self.raw(dict(base, approval=sign("signer_approve", "SHA256:" + "A" * 43)))
        self.raw(dict(base, approval=sign("owner_add", fp)))
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/stranger"], check=True)
        good = sign("signer_approve", fp)
        for ns, keyfile in (("signet-approve", "stranger"), ("git", "pc1")):
            r = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", f"{self.d}/{keyfile}", "-n", ns],
                               input=good["payload"].encode(), capture_output=True, check=True)
            self.raw(dict(base, approval={"payload": good["payload"], "signature": r.stdout.decode()}))
        enroll.main()
        self.assertEqual(len(enroll.pending()), 1)
        self.assertNotIn(key, open(enroll.ALLOWED).read())
        # 폐기한 키의 서명도 받지 않는다
        t, k = open(f"{self.d}/pc1.pub").read().split()[:2]
        open(enroll.REVOKED, "w").write(f"pc1 {t} {k}\n")
        self.raw(dict(base, approval=sign("signer_approve", fp)))
        enroll.main()
        self.assertEqual(len(enroll.pending()), 1)
        os.unlink(enroll.REVOKED)

        self.assertEqual(ask(dict(body, approval=good), bt)[0], 202)
        enroll.main()
        self.assertEqual(enroll.pending(), [])
        self.assertIn(key, open(enroll.ALLOWED).read())
        ev = [json.loads(line) for line in open(c.EVENTS)]
        self.assertEqual((ev[-1]["type"], ev[-1]["signed_by"]), ("signer_added", "pc1"))
        self.assertIn("boss 계정이 승인했습니다. pc1 키로 서명한 승인입니다.", ev[-1]["detail"])

        # 거부는 서명 없이도 된다(키가 늘지 않는다)
        enroll.apply({"principal": "pc3", "key_type": "ssh-ed25519", "key": key[:-3] + "CCC", "token_sha256": "f" * 64,
                      "ip": "1.2.3.4", "otp": False, "account": "dan"})
        fp3 = enroll.pending()[0]["fingerprint"]
        self.assertEqual(ask({"action": "reject", "fingerprint": fp3}, bt)[0], 202)
        enroll.main()
        self.assertEqual(enroll.pending(), [])

    def test_waiting_token_gets_a_reason(self):
        """승인을 기다리거나 거부된 요청의 조회 토큰은 401 이되, error 로 이유를 알려 준다."""
        import hashlib
        sha = lambda t: hashlib.sha256(t.encode()).hexdigest()    # noqa: E731
        c.write_json(f"{c.STATE}/.signer-tokens.json", {"pending": [sha("sgt_" + "p" * 40)], "declined": {sha("sgt_" + "d" * 40): c.now()}})
        ask = lambda t: self.web("GET", "/status", headers={"Authorization": "Bearer " + t})    # noqa: E731
        for tok, want in (("sgt_" + "p" * 40, "signer_pending"), ("sgt_" + "d" * 40, "signer_declined"), ("sgt_" + "x" * 40, "unauthorized")):
            r = ask(tok)
            self.assertEqual((r.status, r.json), (401, {"error": want}))
        self.assertEqual(self.web("GET", "/signers").json, {"error": "unauthorized"})
        self.assertEqual(self.web("GET", "/.signer-tokens.json").status, 401)

    def test_device_name_check(self):
        """등록 전에 기기 이름이 쓰이는지 묻는다. 비밀번호만 보고, OTP 코드를 쓰지 않는다."""
        import hashlib
        admin.add_account("alice", PW)
        admin.add_account("vic", PW, role="viewer")
        sec = a.new_secret()
        admin.set_otp("alice", code=self.code(sec, -1), secret=sec)
        with open(serve.TOKENS, "w") as f:
            f.write(hashlib.sha256(b"x").hexdigest() + " pc1 alice\n")
        c.write_json(f"{c.STATE}/signers.json", {"signers": [{"principal": "old-pc"}], "pending": [{"principal": "pc9"}]})
        ask = lambda name, user="alice", pw=PW: self.post("/signers/check", {"username": user, "password": pw, "name": name})    # noqa: E731
        self.assertEqual(ask("pc1"), (200, {"name": "pc1", "in_use": True, "pending": False, "same_key": False,
                                            "server_id": c.server_id()}))
        self.assertEqual(ask("old-pc")[1]["in_use"], True)
        self.assertEqual(ask("pc9")[1], {"name": "pc9", "in_use": False, "pending": True, "same_key": False,
                                         "server_id": c.server_id()})
        self.assertEqual(ask("new-pc")[1]["in_use"], False)
        # 이미 등록된 키: 토큰은 그 키의 이름으로만 다시 받는다. 이름을 알려 주고, 다른 이름이면 토큰을 주지 않는다
        with open(f"{self.d}/allowed_signers", "w") as f:
            f.write('old-pc namespaces="git" ' + " ".join(KEY.split()[:2]) + "\n")
        body = {"username": "alice", "password": PW, "name": "new-pc", "public_key": KEY}
        got = self.post("/signers/check", body)[1]
        self.assertEqual((got["same_key"], got["key_name"], got["in_use"]), (True, "old-pc", False))
        self.assertEqual(self.post("/signers", dict(body, otp=self.code(sec))), (400, {"error": "key_name", "name": "old-pc"}))
        self.assertEqual(self.dropped(), [])
        self.assertEqual(ask("pc1\n")[0], 400)                          # 줄 단위 파일에 들어가는 이름이다
        serve._otp_used.clear()                                          # 코드는 한 번만 쓸 수 있다
        self.assertEqual(self.post("/signers", dict(body, name="new-pc\n", otp=self.code(sec)))[1], {"error": "invalid_name"})
        # 다른 이름이나 계정으로 승인을 기다리는 키
        fp = "SHA256:" + serve.base64.b64encode(hashlib.sha256(serve.base64.b64decode(KEY.split()[1])).digest()).decode().rstrip("=")
        os.unlink(f"{self.d}/allowed_signers")
        for wait, want in ((("pc9", "alice"), {"error": "key_pending"}), (("new-pc", "vic"), {"error": "key_pending"}),
                           (("new-pc", "alice"), None)):
            c.write_json(f"{c.STATE}/signers.json", {"signers": [], "pending": [{"principal": wait[0], "account": wait[1], "fingerprint": fp}]})
            serve._otp_used.clear()
            code, got = self.post("/signers", dict(body, otp=self.code(sec)))
            self.assertEqual((code, got if want else got["approval"]), (400, want) if want else (202, "pending"))
        for fn in os.listdir(serve.ENROLL):
            os.unlink(f"{serve.ENROLL}/{fn}")
        # 폐기한 키: 뒤에서 버릴 요청이다. 유효하지 않을 토큰을 주지 않는다
        with open(f"{self.d}/revoked_signers", "w") as f:
            f.write(" ".join(KEY.split()[:2]) + " old-pc 2026-12-24\n")
        serve._otp_used.clear()
        self.assertEqual(self.post("/signers", dict(body, name="old-pc", otp=self.code(sec))), (400, {"error": "key_revoked"}))
        self.assertEqual(self.dropped(), [])
        self.assertEqual(ask("pc1", pw="wrong")[0], 401)
        self.assertEqual(ask("pc1", user="vic")[0], 403)
        self.assertEqual(ask("bad name")[0], 400)

    def test_unread_body_is_not_the_next_request(self):
        """본문이 붙은 GET 의 본문이나 길이가 모호한 요청의 나머지를 다음 요청으로 읽지 않는다."""
        import socket
        host, port = self.srv.server_address[:2]
        inner = (b"POST /ops/v1/session HTTP/1.1\r\nHost: x\r\nX-Forwarded-For: 203.0.113.77\r\nContent-Length: 2\r\n\r\n{}")

        def talk(data):
            with socket.create_connection((host, port), timeout=5) as s:
                s.sendall(data)
                out = b""
                try:
                    while True:
                        got = s.recv(65536)
                        if not got:
                            return out, True
                        out += got
                except (ConnectionError, TimeoutError):
                    return out, isinstance(sys.exc_info()[1], ConnectionError)
        n = str(len(inner)).encode()
        for line, head, code in ((b"GET", b"Content-Length: " + n, b"401"), (b"HEAD", b"Content-Length: " + n, b"401"),
                                 (b"GET", b"Transfer-Encoding: chunked", b"400"),
                                 (b"POST", b"Content-Length: 2\r\nTransfer-Encoding: chunked", b"400"),
                                 (b"POST", b"Content-Length: 2\r\nContent-Length: " + n, b"400"),
                                 (b"POST", b"Content-Length: 1_0", b"400"), (b"POST", b"Content-Length: +2", b"400"),
                                 (b"GET", b"Content-Length : " + n, b"400")):
            out, closed = talk(line + b" /ops/v1/nothing HTTP/1.1\r\nHost: x\r\n" + head + b"\r\n\r\n" + inner)
            self.assertEqual((out.count(b"HTTP/1.1 "), out[9:12], closed), (1, code, True), (line, head, out))
            self.assertIn(b"connection: close", out.lower())
        # 본문이 없는 GET 은 연결을 이어 쓴다
        ask = b"GET /ops/v1/nothing HTTP/1.1\r\nHost: x\r\n%s\r\n"
        out, _ = talk(ask % b"" + ask % b"Content-Length: 0\r\n" + ask % b"Connection: close\r\n")
        self.assertEqual(out.count(b"HTTP/1.1 401"), 3)

    def test_password_record_sizes(self):
        """받아 준 크기의 해시로는 로그인할 수 있어야 한다(131072 는 메모리 한도를 넘어 항상 틀린 비밀번호가 됐다)."""
        import hashlib
        for n, ok in ((2 ** 14, True), (2 ** 15, True), (2 ** 16, True), (2 ** 17, False)):
            rec = {"salt": "ab" * 16, "n": n, "r": 8, "p": 1, "hash": "0" * 64}
            self.assertEqual(a.valid_pw_record(rec), ok)
            if ok:
                rec["hash"] = hashlib.scrypt(PW.encode(), salt=bytes.fromhex(rec["salt"]), n=n, r=8, p=1, maxmem=2 ** 28, dklen=32).hex()
                self.assertTrue(a.check_password({"x": {"pw": rec}}, "x", PW))

    def test_check_failures_are_reported(self):
        """기기 이름 확인(/signers/check)에서 틀린 비밀번호도 로그인 실패처럼 세고 알린다."""
        admin.add_account("alice", PW)
        for _ in range(serve.REPORT_AT):
            self.assertEqual(self.post("/signers/check", {"username": "alice", "password": "nope", "name": "pc"})[0], 401)
        reps = [r for r in self.dropped() if r.get("action") == "auth_report"]
        self.assertEqual([(r["kind"], r["account"]) for r in reps], [("login", "alice")])

    def test_events_long_wait_returns_new_event(self):
        """기다리는 조회는 그 사이에 생긴 이벤트를 받아 온다(0.12 의 변수 겹침 오류 회귀 테스트)."""
        serve.WEB.update(on=True, ttl=600, require_otp=False)
        serve._web.clear()
        self.addCleanup(lambda: (serve.WEB.update(on=False), serve._web.clear()))
        admin.add_account("dan", PW, role="admin")
        cookie, _ = self.web_login("dan")
        c.emit("x", "info", "처음", "")
        cur = self.web("GET", "/events?tail=1", cookie=cookie).json["cursor"]
        t = threading.Timer(1.2, lambda: c.emit("x", "info", "나중", ""))
        t.start()
        self.addCleanup(t.cancel)
        r = self.web("GET", f"/events?since={cur}&wait=5", cookie=cookie)
        self.assertEqual(r.status, 200)
        self.assertEqual([e["title"] for e in r.json["events"]], ["나중"])

    def test_web_sessions_per_account(self):
        """한 계정의 웹 세션은 전체 한도의 4분의 1(적어도 2)까지. 넘으면 그 계정의 오래된 것부터 끝난다."""
        serve.WEB.update(on=True, ttl=600, require_otp=False)
        serve._web.clear()
        self.addCleanup(lambda: (serve.WEB.update(on=False), serve._web.clear()))
        admin.add_account("dan", PW, role="admin")
        admin.add_account("amy", PW, role="viewer")
        other, _ = self.web_login("amy")
        n = max(2, serve.LIMITS["web_sessions"] // 4)
        cookies = [self.web_login("dan")[0] for _ in range(n + 1)]
        self.assertEqual(self.web("GET", "/web/me", cookie=cookies[0]).status, 401)
        self.assertEqual(self.web("GET", "/web/me", cookie=cookies[-1]).status, 200)
        self.assertEqual(self.web("GET", "/web/me", cookie=other).status, 200)   # 다른 계정은 그대로다

    def test_bounded_server_drops_extra_connections(self):
        import socket
        class Quiet(serve.Bounded):
            def handle_error(self, request, client_address):     # 붙들고 있던 연결을 끊을 때의 오류는 테스트에서 조용히
                pass
        srv = Quiet(("127.0.0.1", 0), serve.H)
        srv.MAX = 1
        srv.slots = threading.BoundedSemaphore(1)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        hold = socket.create_connection(("127.0.0.1", port))                   # 아무것도 보내지 않고 붙든다
        time.sleep(0.3)
        s2 = socket.create_connection(("127.0.0.1", port), timeout=5)
        s2.sendall(b"GET /status HTTP/1.0\r\nHost: x\r\n\r\n")
        try:
            got = s2.recv(100)
        except ConnectionResetError:
            got = b""
        self.assertEqual(got, b"")                                              # 자리가 없어 바로 닫힌다
        hold.close()
        time.sleep(0.5)
        h = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        h.request("GET", "/status")
        self.assertIsNotNone(h.getresponse().status)                            # 자리가 나면 다시 받는다

    def test_otp_setup_from_app(self):
        """앱에서 자기 OTP 켜기: 비밀번호를 다시 묻고, 코드가 맞아야 저장한다. root 프로세스가 코드를 다시 맞춰 본다."""
        serve._otp_setup.clear()
        enroll.ENROLL = f"{self.d}/enroll"
        open(f"{self.d}/projects.toml", "w").write("[ops]\nremote_admin = false\n")     # 원격 관리를 꺼도 자기 OTP 는 켠다
        admin.add_account("root1", PW, role="admin")
        admin.add_account("vic", PW, role="viewer")
        serve.WEB["require_otp"] = True                                  # OTP 필수인 서버에서도 켜는 길은 열려 있다
        self.addCleanup(serve.WEB.update, require_otp=False)
        # OTP 가 없는 계정도 로그인은 된다. 그 세션은 OTP 를 켜는 일만 된다고 알려 준다
        code, res = self.post("/session", {"username": "vic", "password": PW})
        self.assertEqual((code, res.get("otp_setup_required")), (200, True), res)
        ck = res["session"]
        self.assertEqual(self.post("/stacks/redeploy", {"stack": "shop"}, auth=ck)[1], {"error": "otp_setup_required"})
        self.assertEqual(self.app_get("/manage/accounts", ck).json, {"error": "otp_setup_required"})
        self.assertEqual(self.app_get("/manage/me", ck).json["otp_required"], True)
        serve.WEB["require_otp"] = False
        self.assertIs(self.post("/session", {"username": "vic", "password": PW})[1]["otp_setup_required"], False)
        serve.WEB["require_otp"] = True
        S = types.SimpleNamespace
        otp = lambda body, c2=ck: S(**dict(zip(("status", "json"), self.post("/manage/otp", body, auth=c2))))    # noqa: E731
        self.assertEqual(otp({"op": "begin", "current": PW}, None).status, 401)
        self.assertEqual(self.post("/manage/accounts", {"op": "remove", "name": "vic"}, auth=ck)[1], {"error": "otp_setup_required"})
        self.assertEqual(otp({"op": "confirm", "code": "123456"}).status, 400)       # 시작하지 않았다
        self.assertEqual(otp({"op": "begin", "current": "wrong"}).status, 403)
        got = otp({"op": "begin", "current": PW}).json
        self.assertTrue(a.SECRET_RE.match(got["secret"]) and got["uri"].startswith("otpauth://totp/Signet:vic?"))
        self.assertEqual(len(got["qr"]), len(got["qr"][0]))
        bad = "000000" if self.code(got["secret"]) != "000000" else "111111"
        self.assertEqual(otp({"op": "confirm", "code": bad}).json, {"error": "otp_invalid"})
        self.assertEqual(otp({"op": "confirm", "code": self.code(got["secret"])}).status, 202)
        self.assertFalse((a.load()["vic"].get("otp") or {}).get("secret"))            # 반영은 root 프로세스가
        enroll.main()
        self.assertEqual(a.load()["vic"]["otp"]["secret"], got["secret"])
        me = self.app_get("/manage/me", ck).json
        self.assertEqual((me["otp_set"], me["otp"]), (True, False))                   # 이 세션은 OTP 로 로그인한 것이 아니다
        self.assertEqual(otp({"op": "begin", "current": PW}).json, {"error": "otp_setup_required"})
        # API 서버를 건너뛴 요청: 남의 계정, 틀린 코드
        sec = a.new_secret()
        for i, req in enumerate(({"name": "root1", "account": "vic", "secret": sec, "code": self.code(sec)},
                                 {"name": "root1", "account": "root1", "secret": sec, "code": "12"})):
            with open(f"{self.d}/enroll/x{i}.json", "w") as f:
                json.dump(dict(req, action="manage", op="set_otp"), f)
            os.chmod(f.name, 0o640)
        enroll.main()
        self.assertFalse(a.load()["root1"].get("otp"))

    def test_repo_scope(self):
        """저장소 범위를 정한 계정에는 그 저장소의 스택과 배포·알림만 보이고, 그 밖의 스택에는 요청하지 못한다."""
        import hashlib
        serve.WEB.update(on=True, ttl=600, require_otp=False)
        serve._web.clear()
        self.addCleanup(lambda: serve.WEB.update(on=False))
        enroll.ENROLL = f"{self.d}/enroll"
        open(f"{self.d}/projects.toml", "w").write("[ops]\nweb = true\n")
        admin.add_account("root1", PW, role="admin")
        admin.add_account("dan", PW, role="deployer")
        c.write_json(f"{c.STATE}/status.json", {"stacks": [{"name": "shop", "repo": "Octocat/shop"},
                                                          {"name": "blog", "repo": "octocat/blog"}],
                                              "containers": {"running": 2, "total": 2, "unhealthy": ["blog-web-1"]}})
        with open(f"{c.STATE}/deploys.jsonl", "w") as f:
            f.write(json.dumps({"id": "d1", "stack": "shop"}) + "\n" + json.dumps({"id": "d2", "stack": "blog"}) + "\n")
        c.emit("deploy_started", "info", "shop 배포 시작", "", stack="shop")
        c.emit("deploy_started", "info", "blog 배포 시작", "", stack="blog")
        c.emit("ssh_ban", "warning", "SSH 접근 차단", "1.2.3.4")
        rc, dc = self.web_login("root1")[0], self.web_login("dan")[0]
        names = lambda ck: [x["name"] for x in self.web("GET", "/status", cookie=ck).json["stacks"]]    # noqa: E731
        self.assertEqual(names(dc), ["shop", "blog"])                    # 정하지 않으면 전부

        rt, dt = self.sess("root1"), self.sess("dan")
        self.dropped()
        self.assertEqual(self.post("/manage/accounts", {"op": "repos", "name": "dan", "repos": ["octocat/shop"]}, auth=rt)[0], 202)
        self.assertEqual(self.post("/manage/accounts", {"op": "repos", "name": "dan", "repos": ["nope"]}, auth=rt)[0], 400)
        self.assertEqual(self.post("/manage/accounts", {"op": "repos", "name": "dan", "repos": []}, auth=dt)[0], 403)
        enroll.main()
        self.assertEqual(a.load()["dan"]["repos"], ["octocat/shop"])
        self.assertEqual(self.web("GET", "/web/me", cookie=dc).json["repos"], ["octocat/shop"])
        self.assertEqual(names(dc), ["shop"])
        self.assertEqual(names(rc), ["shop", "blog"])
        self.assertEqual(self.web("GET", "/status", cookie=dc).json["containers"]["unhealthy"], [])
        self.assertEqual([d["id"] for d in self.web("GET", "/deploys", cookie=dc).json["deploys"]], ["d1"])
        self.assertEqual(self.web("GET", "/deploys/d2", cookie=dc).status, 404)
        # 자기 계정의 일(방금 범위가 바뀐 것)은 저장소와 상관없이 본인에게 온다
        ev = self.web("GET", "/events?tail=1", cookie=dc).json
        self.assertEqual([(e["type"], e.get("stack")) for e in ev["events"]], [("deploy_started", "shop"), ("account_changed", None)])
        ev = self.web("GET", "/events?since=000000&wait=0", cookie=dc).json     # 걸러져도 위치는 끝까지 간다
        self.assertEqual(([e.get("stack") for e in ev["events"]], ev["cursor"]), (["shop", None], json.loads(open(c.EVENTS).readlines()[-1])["id"]))
        # 그 밖의 스택에는 요청하지 못한다(API 서버와 root 프로세스 둘 다)
        self.assertEqual(self.post("/stacks/redeploy", {"name": "blog"}, auth=dt)[0], 403)
        self.assertEqual(self.post("/stacks/redeploy", {"name": "shop"}, auth=dt)[0], 202)
        with open(f"{self.d}/projects.toml", "a") as f:
            f.write("".join(f'[stacks.{n}]\nrepo = "octocat/{n}"\nbranch = "main"\ndeploy_dir = "/srv/{n}"\n' for n in ("shop", "blog")))
        enroll.in_scope({"name": "shop", "account": "dan"})
        for who in ("dan", "nobody", None):
            with self.assertRaises(ValueError, msg=who):
                enroll.in_scope({"name": "blog", "account": who})
        enroll.in_scope({"name": "blog", "account": "root1"})
        # 그 계정으로 등록한 기기의 조회 토큰도 같은 범위다
        tok = "sgt_" + "s" * 40
        with open(serve.TOKENS, "w") as f:
            f.write(hashlib.sha256(tok.encode()).hexdigest() + " pc dan\n")
        dev = lambda p: self.web("GET", p, headers={"Authorization": "Bearer " + tok}).json    # noqa: E731
        self.assertEqual([x["name"] for x in dev("/status")["stacks"]], ["shop"])
        # 계정·로그인·GitHub 같은 관리 알림은 admin 에게만 간다
        kinds = lambda ck: {e["type"] for e in self.web("GET", "/events?tail=1&limit=500", cookie=ck).json["events"]}    # noqa: E731
        self.assertIn("account_changed", kinds(rc))
        self.assertIn("ssh_ban", kinds(rc))
        self.assertEqual(kinds(dc) - {"deploy_retry"}, {"deploy_started", "account_changed"})
        self.assertNotIn("ip", json.dumps(self.web("GET", "/events?tail=1&limit=500", cookie=dc).json))
        # admin 에는 범위를 걸지 못한다. 전체로 되돌린다
        self.post("/manage/accounts", {"op": "repos", "name": "root1", "repos": []}, auth=rt)
        self.post("/manage/accounts", {"op": "repos", "name": "dan", "repos": None}, auth=rt)
        for fn in glob.glob(f"{self.d}/enroll/*.json"):
            if "stack_redeploy" in open(fn).read():
                os.unlink(fn)
        enroll.main()
        self.assertNotIn("repos", a.load()["root1"])
        self.assertNotIn("repos", a.load()["dan"])
        self.assertEqual(names(dc), ["shop", "blog"])

    def test_broken_requests_do_not_break_the_window(self):
        """읽을 수 없는 요청은 400·404 로 끝난다. 처리하다 죽어 요청 폴더에 빈 파일을 남기지 않는다."""
        admin.add_account("boss", PW, role="admin")
        # 짝 없는 대리 문자: JSON 으로는 읽히지만 파일에 적지 못한다
        for raw in (b'{"username": "boss", "password": "%s", "name": "pc1", "approval": {"payload": "\\ud800", "signature": "s"}}' % PW.encode(),
                    b'{"username": "\\udfff", "password": "x"}'):
            for path in ("/signers", "/session"):
                self.assertEqual(self.post(path, raw=raw), (400, {"error": "bad_request"}), (path, raw[:40]))
        # 깊게 겹친 JSON: 파이썬 버전에 따라 읽다가 RecursionError 가 나기도 하고 읽히기도 한다. 어느 쪽이든 답이 온다
        deep = b'{"a": ' + b"[" * 6000 + b"]" * 6000 + b"}"
        for path in ("/signers", "/session"):
            self.assertIn(self.post(path, raw=deep), ((400, {"error": "bad_request"}), (401, {"error": "invalid_credentials"})), path)

        def too_deep(*a, **k):
            raise RecursionError("maximum recursion depth exceeded")
        real = serve.json
        serve.json = types.SimpleNamespace(loads=too_deep, dumps=real.dumps)
        try:
            got = [self.post(path, raw=b'{"username": "boss"}') for path in ("/signers", "/session")]
        finally:
            serve.json = real
        self.assertEqual(got, [(400, {"error": "bad_request"})] * 2)
        self.assertEqual(os.listdir(f"{self.d}/enroll"), [])
        # API 서버 안에서 그런 값을 내려놓게 되어도 빈 파일이 남지 않는다
        with self.assertRaises(OSError):
            serve.drop({"action": "manage", "name": "\ud800"})
        self.assertEqual(os.listdir(f"{self.d}/enroll"), [])
        # 쓰다가 죽어 남은 파일은 정리한다. 방금 쓰는 중인 것과 내려놓은 요청은 두고
        for fn, age in ((".1-old.tmp", 600), (".2-new.tmp", 0), ("3-old.json", 600)):
            open(f"{self.d}/enroll/{fn}", "w").close()
            os.utime(f"{self.d}/enroll/{fn}", (time.time() - age,) * 2)
        serve.sweep()
        self.assertEqual(sorted(os.listdir(f"{self.d}/enroll")), [".2-new.tmp", "3-old.json"])
        # 읽을 수 없는 주소
        for method in ("GET", "POST"):
            self.assertEqual(self.web(method, "http://[/ops/v1/status", raw_path=True).status, 404, method)

    def test_stack_names_written_by_hand(self):
        """서버에서 손으로 적은 스택 이름(대문자, 밑줄, 점)도 앱에서 멈추고 다시 배포할 수 있다. 새로 만드는 이름은 좁게 받는다."""
        admin.add_account("dan", PW, role="deployer")
        admin.add_account("boss", PW, role="admin")
        s = self.sess("dan")
        for path in ("/stacks/pause", "/stacks/resume", "/stacks/redeploy"):
            self.assertEqual(self.post(path, {"name": "My_App.v2"}, auth=s)[0], 202, path)
        self.assertEqual([r["name"] for r in self.dropped()], ["My_App.v2"] * 3)
        for bad in ("../x", "a b", "-x", "a" * 65, ""):
            self.assertEqual(self.post("/stacks/pause", {"name": bad}, auth=s), (400, {"error": "invalid_name"}), bad)
        self.assertEqual(self.post("/stacks", {"name": "My_App", "repo": "me/x"}, auth=self.sess("boss")), (400, {"error": "invalid_name"}))
        self.assertEqual([r for r in self.dropped() if r["action"] != "repos_refresh"], [])     # 로그인이 내려놓는 목록 갱신 요청 말고는 없다

    def test_local_is_not_an_address(self):
        """서버에서 한 일은 ip 가 "local" 이다. 주소를 가릴 때 저장소 이름 속의 같은 글자까지 지우지 않는다."""
        import hashlib
        admin.add_account("dan", PW, role="deployer")
        open(c.EVENTS, "w").close()
        c.write_json(f"{c.STATE}/status.json", {"stacks": [{"name": "api", "repo": "octocat/local-api"}]})
        c.emit("stack_added", "critical", "api 스택 추가", "서버에서 octocat/local-api의 main 브랜치를 추가했습니다.",
               stack="api", repo="octocat/local-api", ip="local")
        c.emit("deploy_retry", "warning", "다시 배포", "10.0.0.7에서 dan 계정이 요청했습니다.", stack="api", ip="10.0.0.7", account="dan")
        tok = "sgt_" + "d" * 40
        with open(serve.TOKENS, "w") as f:
            f.write(f"{hashlib.sha256(tok.encode()).hexdigest()} pc-dan dan\n")
        got = self.web("GET", "/events?tail=1&limit=50", headers={"Authorization": "Bearer " + tok}).json["events"]
        self.assertEqual([e["detail"] for e in got], ["서버에서 octocat/local-api의 main 브랜치를 추가했습니다.", "dan 계정이 요청했습니다."])
        self.assertNotIn("ip", json.dumps(got))
        self.assertEqual([c.is_address(v) for v in ("10.0.0.7", "::1", "local", "?", "", None, 5, True)],
                         [True, True, False, False, False, False, False, False])

    def test_events_by_role(self):
        """알림은 그것으로 할 일이 있는 역할에만 간다. 자기 계정의 일은 본인에게 간다. 모르는 종류는 admin 에게만."""
        import hashlib
        admin.add_account("root1", PW, role="admin")
        admin.add_account("dan", PW, role="deployer")
        admin.add_account("amy", PW, role="deployer")
        admin.add_account("vera", PW, role="viewer")
        open(c.EVENTS, "w").close()
        c.write_json(f"{c.STATE}/status.json", {"stacks": [{"name": "shop", "repo": "octocat/shop", "approval": {"approvers": ["amy"]}},
                                                          {"name": "blog", "repo": "octocat/blog", "approval": {"approvers": None}}]})
        for kind, extra in (("deploy_started", {"stack": "shop"}), ("stack_added", {"stack": "shop"}), ("container_unhealthy", {"stack": "shop"}),
                            ("signer_added", {}), ("signer_removed", {}), ("signer_pending", {"account": "dan"}), ("signer_declined", {}),
                            ("signer_token_renewed", {}), ("cert_expiring", {}), ("reboot_required", {}), ("ups_on_battery", {}),
                            ("backup_failed", {}), ("daily_summary", {}), ("account_added", {"account": "eve"}), ("ssh_ban", {}),
                            ("gh_token_excess", {}), ("settings_changed", {"account": "root1"}), ("some_new_kind", {}),
                            ("account_changed", {"account": "dan"}), ("account_changed", {"account": "vera"}),
                            ("otp_failed", {"account": "dan", "ip": "1.2.3.4"}), ("login_failed", {"account": "amy", "ip": "1.2.3.4"}),
                            ("deploy_approval_pending", {"stack": "shop"}), ("deploy_approval_pending", {"stack": "blog"})):
            c.emit(kind, "warning", kind, f"{extra['ip']}에서 3번 틀렸습니다." if "ip" in extra else "", **extra)
        toks = {}
        with open(serve.TOKENS, "w") as f:
            for who in ("root1", "dan", "amy", "vera", ""):
                toks[who] = "sgt_" + (who or "old").ljust(40, "x")
                f.write(f"{hashlib.sha256(toks[who].encode()).hexdigest()} pc-{who or 'old'} {who}".rstrip() + "\n")
        get = lambda who: self.web("GET", "/events?tail=1&limit=500", headers={"Authorization": "Bearer " + toks[who]}).json["events"]    # noqa: E731
        kinds = lambda who: sorted({e["type"] for e in get(who)})    # noqa: E731
        everyone = ["container_unhealthy", "deploy_approval_pending", "deploy_started", "stack_added"]
        self.assertEqual(kinds("vera"), sorted(everyone + ["account_changed"]))
        self.assertEqual(kinds("dan"), sorted(everyone + ["signer_added", "signer_removed", "account_changed", "otp_failed"]))
        self.assertEqual(kinds("amy"), sorted(everyone + ["signer_added", "signer_removed", "login_failed"]))
        self.assertEqual(len(get("root1")), 24)
        self.assertEqual(len(get("")), 24)                               # 계정을 적어 두기 전에 등록한 기기는 예전처럼 전부
        # 자기 계정의 일만 온다. 주소는 admin 에게만 간다
        self.assertEqual([e["account"] for e in get("vera") if e["type"] == "account_changed"], ["vera"])
        self.assertEqual([e["account"] for e in get("dan") if e["type"] in ("account_changed", "otp_failed")], ["dan", "dan"])
        self.assertNotIn("ip", json.dumps(get("dan")))
        self.assertIn("ip", json.dumps(get("root1")))
        self.assertEqual([e["detail"] for e in get("dan") if e["type"] == "otp_failed"], ["3번 틀렸습니다."])
        self.assertIn("1.2.3.4에서 3번", json.dumps(get("root1"), ensure_ascii=False))
        # 배포 승인 대기: 승인할 수 있는 사람에게만 눈에 띄게
        sev = lambda who: {e["stack"]: e["severity"] for e in get(who) if e["type"] == "deploy_approval_pending"}    # noqa: E731
        self.assertEqual(sev("amy"), {"shop": "warning", "blog": "info"})
        self.assertEqual(sev("dan"), {"shop": "info", "blog": "info"})
        self.assertEqual(sev("root1"), {"shop": "warning", "blog": "warning"})
        # 웹 세션도 같은 규칙이다
        serve.WEB.update(on=True, ttl=600, require_otp=False)
        serve._web.clear()
        self.addCleanup(lambda: serve.WEB.update(on=False))
        ck = self.web_login("vera")[0]
        self.assertEqual(sorted({e["type"] for e in self.web("GET", "/events?tail=1&limit=500", cookie=ck).json["events"]}),
                         sorted(everyone + ["account_changed"]))

    def test_every_event_kind_is_placed(self):
        """코드가 내는 알림 종류는 전부 표에 있거나, admin 전용으로 적어 둔 것이어야 한다(새 알림을 넣고 잊지 않게)."""
        import re
        admin_only = {"signer_pending", "signer_declined", "signer_rejected", "signer_token_renewed", "token_revoked",
                      "account_added", "account_changed", "account_removed", "account_rejected", "login_failed", "otp_failed",
                      "admin_rejected", "requests_flood", "settings_changed", "gh_token_changed", "gh_token_excess", "gh_token_ok", "gh_token_rejected",
                      "gh_token_restored", "gh_token_owner_changed", "owners_changed", "ssh_ban", "notify_failed", "notify_ok", "cert_expiring", "reboot_required",
                      "ups_on_battery", "ups_restored", "backup_failed", "backup_ok", "daily_summary", "disk_low", "disk_ok"}
        src = "".join(open(fn, encoding="utf-8").read() for fn in glob.glob(os.path.join(os.path.dirname(serve.__file__), "*.py")))
        found = set(re.findall(r'emit\(\s*"([a-z_]+)"', src)) | set(re.findall(r'"(deploy_(?:succeeded|failed|rejected|skipped))"', src))
        self.assertGreater(len(found), 40)
        self.assertEqual(sorted(found - set(a.EVENT_ROLE) - admin_only), [])
        self.assertEqual(sorted(set(a.EVENT_ROLE) & admin_only), [])

    def test_admin_needs_otp(self):
        """admin 계정은 서버 설정과 상관없이 OTP 를 확인한 세션에서만 일한다. 다른 역할은 서버 설정을 따른다."""
        a.ADMIN_OTP = True
        enroll.ENROLL = f"{self.d}/enroll"
        admin.add_account("boss", PW, role="admin")
        admin.add_account("dan", PW, role="deployer")
        # OTP 를 켜지 않은 admin: 로그인은 되지만 OTP 켜기와 자기 비밀번호만 된다
        code, res = self.post("/session", {"username": "boss", "password": PW})
        self.assertEqual((code, res.get("otp_setup_required")), (200, True), res)
        bt = res["session"]
        self.assertEqual(self.app_get("/manage/me", bt).json["otp_required"], True)
        self.assertEqual(self.app_get("/manage/accounts", bt).json, {"error": "otp_setup_required"})
        self.assertEqual(self.post("/manage/accounts", {"op": "remove", "name": "dan"}, auth=bt)[1], {"error": "otp_setup_required"})
        self.assertEqual(self.post("/stacks/redeploy", {"stack": "shop"}, auth=bt)[1], {"error": "otp_setup_required"})
        self.assertEqual(self.post("/manage/otp", {"op": "begin", "current": PW}, auth=bt)[0], 200)
        self.assertEqual(self.post("/signers", {"username": "boss", "password": PW, "name": "pc", "public_key": KEY})[1],
                         {"error": "otp_setup_required"})
        # deployer 는 서버 설정(꺼짐)을 따른다
        code, res = self.post("/session", {"username": "dan", "password": PW})
        self.assertIs(res["otp_setup_required"], False)
        self.assertEqual(self.app_get("/manage/me", res["session"]).json["otp_required"], False)
        # OTP 를 켠 admin 이 코드로 로그인하면 된다
        sec = a.new_secret()
        admin.set_otp("boss", code=self.code(sec, -1), secret=sec)
        bt = self.sess("boss", self.code(sec))
        self.assertEqual(self.app_get("/manage/accounts", bt).status, 200)
        self.assertEqual(self.app_get("/manage/settings", bt).json["require_otp"], False)   # 서버 설정은 그대로 보인다
        # root 프로세스도 다시 본다: API 서버를 건너뛴 admin 의 요청에 OTP 확인 표시가 없으면 받지 않는다
        self.dropped()
        self.raw({"op": "role", "name": "dan", "role": "viewer", "account": "boss"})
        enroll.main()
        self.assertEqual(a.role_of(a.load()["dan"]), "deployer")
        self.assertIn("관리 계정은 OTP가 필수", open(c.EVENTS).read())
        self.raw({"op": "role", "name": "dan", "role": "viewer", "account": "boss", "otp": True})
        enroll.main()
        self.assertEqual(a.role_of(a.load()["dan"]), "viewer")

    def test_rejections_are_capped(self):
        """거부가 쏟아지면 10분에 NOISE_MAX 건까지만 이벤트로 남기고, 넘을 때 긴급 이벤트를 한 번 낸다."""
        enroll.ENROLL, enroll.NOISE_MAX = f"{self.d}/enroll", 3
        admin.add_account("root1", PW, role="admin")
        for _ in range(6):
            self.raw({"op": "add", "name": "x", "role": "viewer", "pw": a.hash_password(PW), "account": "root1"})
        enroll.main()
        kinds = [json.loads(l)["type"] for l in open(c.EVENTS)]
        self.assertEqual((kinds.count("admin_rejected"), kinds.count("requests_flood")), (3, 1))
        self.assertEqual(os.stat(f"{c.STATE}/.enroll-noise.json").st_mode & 0o777, 0o600)

    def test_registered_device_is_not_locked_out(self):
        """남이 틀린 비밀번호를 계속 보내 계정을 잠가도, 조회 토큰을 가진 기기는 로그인된다."""
        import hashlib
        admin.add_account("alice", PW)
        tok = "sgt_" + "t" * 40
        with open(serve.TOKENS, "w") as f:
            f.write(hashlib.sha256(tok.encode()).hexdigest() + " pc alice\n")
            f.write(hashlib.sha256(b"sgt_other").hexdigest() + " pc2 bob\n")
        serve._fails["acct:alice"] = [time.time()] * serve.FAIL_ACCOUNT          # 다른 주소들에서 쌓인 실패
        b = {"username": "alice", "password": PW}
        self.assertEqual(self.post("/session", b)[0], 429)
        self.assertEqual(self.post("/session", b, auth="sgt_" + "x" * 40)[0], 429)   # 모르는 토큰은 소용없다
        self.assertEqual(self.post("/session", b, auth="sgt_other")[0], 429)       # 다른 계정의 기기 토큰도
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
        def peer(direct, *xff):
            h = http.client.HTTPMessage()
            for x in xff:
                h["X-Forwarded-For"] = x
            return serve.H.peer(types.SimpleNamespace(client_address=(direct, 1), headers=h))
        self.assertEqual(peer("127.0.0.1", "8.8.8.8"), "8.8.8.8")
        self.assertEqual(peer("172.17.0.2", "8.8.8.8"), "172.17.0.2")       # 사설 대역이라고 믿지는 않는다
        import ipaddress
        self.addCleanup(serve.TRUSTED.__setitem__, slice(None), list(serve.TRUSTED))
        serve.TRUSTED.append(ipaddress.ip_network("172.17.0.2"))            # [ops] trusted_proxies 에 적은 주소
        self.assertEqual(peer("172.17.0.2", "1.1.1.1, 8.8.8.8"), "8.8.8.8")
        self.assertEqual(peer("172.17.0.3", "8.8.8.8"), "172.17.0.3")       # 같은 네트워크의 다른 컨테이너
        self.assertEqual(peer("127.0.0.1"), "127.0.0.1")
        self.assertEqual(peer("127.0.0.1", "1.1.1.1", "8.8.8.8"), "8.8.8.8")    # 프록시가 줄을 하나 더 붙였다. 첫 줄은 지어낼 수 있다
        self.assertEqual(peer("9.9.9.9", "8.8.8.8"), "9.9.9.9")             # 외부에서 곧바로 온 요청
        self.assertEqual(peer("2001:4860:4860::8888", "8.8.8.8"), "2001:4860:4860::8888")
        self.assertEqual(peer("::ffff:9.9.9.9", "8.8.8.8"), "9.9.9.9")      # IPv4 를 감싼 IPv6
        self.assertEqual(peer("127.0.0.1", "1.2.3.4; rm -rf"), "?")         # 주소가 아닌 값은 기록에 남기지 않는다
        self.assertEqual(serve.rate_key("?"), "ip:?")
        self.assertEqual(serve.rate_key("::ffff:9.9.9.9"), "ip:9.9.9.9")

    def test_parallel_guesses_share_the_limit(self):
        """비밀번호를 계산하는 사이에 함께 보낸 요청도 한도에 든다. 맞은 시도는 세지 않는다."""
        admin.add_account("alice", PW)
        orig, checked, gate = a.check_password, [], threading.Event()
        self.addCleanup(setattr, a, "check_password", orig)

        def slow(*x):
            checked.append(1)
            gate.wait(5)
            return orig(*x)
        a.check_password = slow
        got = []
        ts = [threading.Thread(target=lambda: got.append(self.post("/session", {"username": "alice", "password": "wrong password"})[0]))
              for _ in range(serve.FAIL_IP * 3)]
        for t in ts:
            t.start()
        end = time.time() + 5
        while len(got) < serve.FAIL_IP * 2 and time.time() < end:       # 한도를 넘은 것은 계산하지 않고 답한다
            time.sleep(0.01)
        gate.set()
        for t in ts:
            t.join()
        self.assertEqual((got.count(401), got.count(429), len(checked)), (serve.FAIL_IP, serve.FAIL_IP * 2, serve.FAIL_IP))
        serve._fails.clear()
        for _ in range(serve.FAIL_IP + 2):
            self.assertEqual(self.post("/session", {"username": "alice", "password": PW})[0], 200)
        self.assertEqual(serve._fails, {})

    def test_otp_report_is_not_crowded_out(self):
        """없는 이름으로 실패를 잔뜩 내도 비밀번호가 샜다는 경보(OTP 실패)는 나간다. API 서버와 root 프로세스가 다 따로 센다."""
        self.addCleanup(setattr, serve, "REPORT_MAX", serve.REPORT_MAX)
        serve.REPORT_MAX = 3
        for i in range(5):
            serve.report("login", "", f"9.9.{i}.1", 5)
        serve.report("login", "", "2001:4860:4860::1", 5)
        serve.report("otp_locked", "alice", "1.2.3.4", 5)
        self.assertEqual(sorted(r["kind"] for r in self.dropped()), ["login"] * 3 + ["otp_locked"])    # 파일 이름은 무작위다
        serve._reported.clear()
        for i in range(3):                                               # 같은 /64 는 한 곳이다
            serve.report("login", "", f"2001:4860:4860::{i + 1}", 5)
        self.assertEqual(len(self.dropped()), 1)
        enroll.NOISE_MAX = 2
        self.assertEqual([enroll.noisy() for _ in range(3)], [True, True, False])
        self.assertTrue(enroll.noisy("otp"))

    def test_passwords_do_not_linger(self):
        """끝내지 않은 OTP 설정과 읽히지 않은 임시 파일의 비밀번호는 기한이 지나면 API 서버가 스스로 정리한다."""
        now = time.time()
        serve._otp_setup.clear()
        name = serve.leave_proof(PW)
        serve._otp_setup.update(old=(now - 1, "S", 0, PW), new=(now + 60, "S", 0, PW))
        os.utime(f"{self.d}/run/{name}", (1, 1))
        srv = serve.Bounded(("127.0.0.1", 0), serve.H)
        self.addCleanup(srv.server_close)
        srv.service_actions()                                            # 방금 켰다
        self.assertEqual(len(serve._otp_setup), 2)
        srv.swept -= 31
        srv.service_actions()
        self.assertEqual((list(serve._otp_setup), os.listdir(f"{self.d}/run")), (["new"], []))
        # 요청 파일을 남기지 못하면 임시 파일도 남기지 않는다
        admin.add_account("dan", PW, role="deployer")
        mine = self.sess("dan")
        with mock.patch.object(serve, "drop", side_effect=OSError):
            self.assertEqual(self.post("/manage/password", {"current": PW, "new": PW + "1"}, auth=mine)[0], 500)
        self.assertEqual(os.listdir(f"{self.d}/run"), [])
        serve._otp_setup.clear()

    def test_otp_confirm_after_password_change(self):
        """OTP 를 켜는 사이에 비밀번호가 바뀌면 받지 않는다. 202 로 답하면 켜지지 않았는데 켜진 줄 안다."""
        serve._otp_setup.clear()
        admin.add_account("dan", PW, role="deployer")
        mine = self.sess("dan")
        begin = lambda: self.post("/manage/otp", {"op": "begin", "current": PW}, auth=mine)[1]["secret"]     # noqa: E731
        confirm = lambda s: self.post("/manage/otp", {"op": "confirm", "code": self.code(s)}, auth=mine)     # noqa: E731
        sec = begin()
        self.assertEqual(self.post("/manage/password", {"current": PW, "new": PW + "1"}, auth=mine)[0], 202)
        self.assertEqual(confirm(sec), (400, {"error": "bad_request"}))
        sec = begin()                                                    # 아직 반영 전이라 옛 비밀번호가 맞다
        acc = a.load()
        acc["dan"]["pw"] = a.hash_password(PW + "2")
        with mock.patch.object(a, "load", return_value=acc), mock.patch.object(serve.H, "session", return_value=("dan", False, "deployer")):
            self.assertEqual(confirm(sec), (400, {"error": "bad_request"}))
        self.assertTrue(a.event_self({"type": "admin_rejected", "account": "dan"}, "dan"))

    def test_broken_config_does_not_turn_admin_on(self):
        """꺼 둔 원격 관리가 projects.toml 의 오타로 다시 켜지지 않는다. 파일이 없는 것은 기본값이다."""
        path = f"{self.d}/projects.toml"
        for text, want in (("", (False, True)), ("[ops]\nremote_admin = false\n", (False, False)),
                           ("[ops]\nremote_admin = false\nx = \n", (False, False))):
            with open(path, "w") as f:
                f.write(text)
            self.assertEqual(c.web_opts(), want, text)
        os.unlink(path)
        self.assertEqual(c.web_opts(), (False, True))

    def test_long_repo_list_fits(self):
        """저장소 64개를 고른 요청이 API 서버와 root 프로세스의 크기 한도에 걸리지 않는다."""
        admin.add_account("root1", PW, role="admin")
        admin.add_account("vic", PW, role="viewer")
        repos = [f"some-long-organization-name/{'r' * 90}-{i:02d}" for i in range(64)]
        self.assertEqual(self.post("/manage/accounts", {"op": "repos", "name": "vic", "repos": repos}, auth=self.sess("root1"))[0], 202)
        enroll.ENROLL = f"{self.d}/enroll"
        enroll.main()
        self.assertEqual(sorted(a.load()["vic"]["repos"]), sorted(repos))
        self.assertGreaterEqual(enroll.REQUEST_MAX, serve.BODY_MAX * 2)
        self.assertEqual(self.post("/session", raw=b" " * (serve.BODY_MAX + 1))[0], 400)

    def test_throttle_full_table_evicts_oldest(self):
        """주소 칸이 가득 차도 처음 보는 주소를 막지 않는다. 마지막으로 틀린 지 가장 오래된 주소를 비운다.

        주소를 많이 가진 쪽이 표를 채워 모든 사람의 로그인을 막지 못하게 하려는 것이다.
        계정마다 세는 한도는 그대로 남는다.
        """
        admin.add_account("alice", PW)
        b = {"username": "alice", "password": PW, "name": "pc", "public_key": KEY}
        self.addCleanup(setattr, serve, "FAIL_KEYS", serve.FAIL_KEYS)
        serve.FAIL_KEYS = 8
        now = time.time()
        serve._fails.update({f"ip:10.0.0.{i}": [now - 100 + i] for i in range(8)})
        self.assertEqual(self.post("/signers", b)[0], 202)                  # 가득 차 있어도 맞는 비밀번호는 받는다
        self.dropped()
        self.assertEqual(self.post("/signers", dict(b, password="wrong password"))[0], 401)
        ips = sorted(k for k in serve._fails if k.startswith("ip:"))
        self.assertEqual(len(ips), 8)                                       # 칸 수는 그대로이고
        self.assertIn("ip:127.0.0.1", ips)                                  # 새 주소가 들어가고
        self.assertNotIn("ip:10.0.0.0", ips)                                # 가장 오래된 주소가 빠졌다
        self.assertEqual(len(serve._fails["acct:alice"]), 1)                # 계정 칸은 따로 센다
        serve._fails["acct:alice"] = [now] * serve.FAIL_ACCOUNT
        self.assertEqual(self.post("/signers", b)[0], 429)                  # 계정 한도는 주소를 바꿔도 남는다

    def test_throttle_ignores_unknown_names(self):
        """없는 계정 이름은 계정 칸을 만들지 않는다(이름을 바꿔 가며 표를 채우지 못한다). 주소 칸은 센다."""
        b = {"username": "nobody", "password": "wrong password", "name": "pc", "public_key": KEY}
        admin.add_account("alice", PW)
        for i in range(3):
            self.assertEqual(self.post("/signers", dict(b, username=f"nobody{i}"))[0], 401)
        self.assertEqual(sorted(serve._fails), ["ip:127.0.0.1"])
        self.assertEqual(len(serve._fails["ip:127.0.0.1"]), 3)


if __name__ == "__main__":
    unittest.main()
