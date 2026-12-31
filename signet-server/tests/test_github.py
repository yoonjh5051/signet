"""GitHub 토큰 테스트: 거부된 토큰을 알아채고, 달라졌을 때 한 번만 알리는지."""
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import collect, common as c  # noqa: E402


class GithubTokenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        os.makedirs(f"{d}/state")
        c.STATE, c.EVENTS = f"{d}/state", f"{d}/state/events.jsonl"
        self.addCleanup(setattr, c, "GH_TOKEN_FILE", c.GH_TOKEN_FILE)
        self.addCleanup(setattr, urllib.request, "urlopen", urllib.request.urlopen)
        c.GH_TOKEN_FILE = f"{d}/gh-token"
        self.token("github_pat_" + "x" * 40)
        self.calls = 0

    def tearDown(self):
        self.tmp.cleanup()

    def token(self, text):
        with open(c.GH_TOKEN_FILE, "w", encoding="utf-8") as f:
            f.write(text + "\n")

    def answer(self, code, body=b'{"login": "octocat"}'):
        def fake(req, timeout=None):
            self.calls += 1
            if code is None:
                raise OSError("network down")
            if code != 200:
                raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(b""))
            return io.BytesIO(body)
        urllib.request.urlopen = fake

    def events(self):
        try:
            with open(c.EVENTS, encoding="utf-8") as f:
                return [json.loads(l)["type"] for l in f]
        except OSError:
            return []

    def test_rejected_then_recovered(self):
        self.answer(200)
        self.assertEqual(c.gh_get("user"), {"login": "octocat"})
        self.assertEqual((self.events(), c.gh_status()["token"]), ([], "ok"))    # 처음부터 유효하면 조용하다
        self.answer(401)
        self.assertIsNone(c.gh_get("user"))
        self.assertIsNone(c.gh_get("user"))                                   # 같은 상태로는 다시 알리지 않는다
        self.assertEqual((self.events(), c.gh_status()["token"]), (["gh_token_rejected"], "rejected"))
        for code in (403, 404, 500, None):        # 토큰 탓인지 알 수 없는 실패는 상태를 바꾸지 않는다
            self.answer(code)
            self.assertIsNone(c.gh_get("user"))
        self.assertEqual(c.gh_status()["token"], "rejected")
        self.answer(200)
        self.assertEqual(c.gh_get("user"), {"login": "octocat"})
        self.assertEqual((self.events(), c.gh_status()["token"]),
                         (["gh_token_rejected", "gh_token_ok"], "ok"))

    def test_bad_file_and_no_file(self):
        self.answer(200)
        self.token("토큰이 아닌 내용")
        self.assertIsNone(c.gh_get("user"))
        self.assertIsNone(c.gh_get("user"))
        self.assertEqual((self.calls, self.events(), c.gh_status()["token"]),
                         (0, ["gh_token_rejected"], "invalid"))               # GitHub 에 보내지 않는다
        os.unlink(f"{c.STATE}/.gh.json")
        self.token("")                                                        # 파일만 만들고 아직 넣지 않았다
        self.assertIsNone(c.gh_get("user"))
        os.unlink(c.GH_TOKEN_FILE)                                            # 토큰을 두지 않은 서버
        self.assertIsNone(c.gh_get("user"))
        self.assertIsNone(c.gh_status())
        self.assertEqual((self.calls, len(self.events())), (0, 1))            # 둘 다 조용히 넘어간다

    def test_state_dir_missing_does_not_break_lookup(self):
        c.STATE = f"{self.d}/nowhere"
        self.answer(200)
        self.assertEqual(c.gh_get("user"), {"login": "octocat"})

    def test_probe_is_rare(self):
        self.answer(401)
        collect.gh_probe()
        collect.gh_probe()
        self.assertEqual((self.calls, self.events()), (1, ["gh_token_rejected"]))
        os.unlink(c.GH_TOKEN_FILE)
        os.unlink(f"{c.STATE}/.cache_gh_probe.json")
        collect.gh_probe()                                                    # 토큰이 없으면 묻지 않는다
        self.assertEqual(self.calls, 1)


class LookupTest(unittest.TestCase):
    """GitHub 의 답을 읽는 부분."""

    def answer(self, value):
        self.asked = []
        self.addCleanup(setattr, c, "gh_get", c.gh_get)
        c.gh_get = lambda path: (self.asked.append(path), value(path) if callable(value) else value)[1]

    def test_ci_workflow_state(self):
        """성공으로 읽는 것은 끝난 실행의 success 하나뿐이다. 모르면 unknown 이다(배포하지 않는 쪽)."""
        sha = "a" * 40
        run = lambda **k: {"workflow_runs": [k, {"status": "completed", "conclusion": "success"}]}    # noqa: E731
        for got, want in ((run(status="completed", conclusion="success"), "passed"),
                          (run(status="completed", conclusion="failure"), "failed"),
                          (run(status="completed", conclusion="cancelled"), "failed"),
                          (run(status="completed", conclusion=None), "failed"),
                          (run(status="in_progress", conclusion=None), "pending"), (run(status="queued"), "pending"),
                          ({"workflow_runs": []}, "none"), ({}, "unknown"), (None, "unknown"), ([], "unknown")):
            self.answer(got)
            self.assertEqual(c.ci_workflow_state("o/r", "ci.yml", sha), want, got)
        self.assertEqual(self.asked, [f"repos/o/r/actions/workflows/ci.yml/runs?head_sha={sha}&event=push&per_page=5"])
        for wf, s in (("../x.yml", sha), ("ci", sha), ("ci.yml", "main")):
            self.assertEqual(c.ci_workflow_state("o/r", wf, s), "unknown")
        self.assertEqual(len(self.asked), 1)                            # 형식이 틀리면 묻지 않는다

    def test_org_repos_are_listed(self):
        """허용한 소유자가 조직 하나뿐이어도 그 조직의 저장소를 받아 온다."""
        from signet import repos

        def reply(path):
            if not path.startswith("user/repos"):
                return [{"name": "main"}]
            own = [{"name": "x", "full_name": "bot/x", "default_branch": "main"}]
            return own + [{"name": "t", "full_name": "my-org/t", "default_branch": "main"}] * ("organization_member" in path)
        self.answer(reply)
        for name, value in (("gh_audit", lambda *a, **k: None), ("load_config", lambda: {}), ("gh_owner", lambda: "bot"), ("owners", None)):
            self.addCleanup(setattr, c, name, getattr(c, name))
            setattr(c, name, value)
        for allowed, want in ((["My-Org"], ["my-org/t"]), (["Bot"], ["bot/x"]), (["bot", "my-org"], ["bot/x", "my-org/t"])):
            c.owners = lambda cfg, allowed=allowed: allowed
            self.assertEqual([r["full_name"] for r in repos.fetch()], want)


class TokenAuditTest(unittest.TestCase):
    """토큰 권한 점검: 빈 쓰기 요청이 거절되는지(403)로 쓰기 권한을 가린다."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.old = (c.STATE, c.EVENTS, c.GH_TOKEN_FILE)
        c.STATE, c.EVENTS, c.GH_TOKEN_FILE = d, f"{d}/events.jsonl", f"{d}/gh-token"
        open(c.GH_TOKEN_FILE, "w").write("github_pat_" + "A1b2" * 10 + "\n")

    def tearDown(self):
        c.STATE, c.EVENTS, c.GH_TOKEN_FILE = self.old
        self.tmp.cleanup()

    def events(self):
        import json
        try:
            return [json.loads(line)["type"] for line in open(c.EVENTS)]
        except OSError:
            return []

    def test_fine_grained(self):
        sent = []

        def call(method, path, allow=("issues",)):
            sent.append((method, path))
            if method == "GET":
                return 200, {"github-authentication-token-expiration": "2027-01-01 00:00:00 UTC"}
            return (422 if path.rsplit("/", 1)[-1] in allow else 403), {}
        res = c.gh_audit("octocat/shop", call=call)
        self.assertEqual((res["kind"], res["excess"], res["expires"][:10]), ("fine-grained", ["Issues 쓰기"], "2027-01-01"))
        self.assertTrue(all(m == "GET" or p.startswith("repos/octocat/shop/") for m, p in sent))
        self.assertEqual(self.events(), ["gh_token_excess"])
        n = len(sent)
        c.gh_audit("octocat/shop", call=call)                       # 같은 날 같은 토큰은 다시 보지 않는다
        self.assertEqual(len(sent), n)
        res = c.gh_audit("octocat/shop", force=True, call=lambda m, p: call(m, p, allow=()))
        self.assertEqual(res["excess"], [])
        self.assertEqual(self.events(), ["gh_token_excess", "gh_token_ok"])
        self.assertEqual(c.gh_status(), None)                       # 토큰을 써 본 기록이 없으면 상태도 없다

    def test_classic_and_unreachable(self):
        self.assertIsNone(c.gh_audit("octocat/shop", call=lambda m, p: (0, {})))
        res = c.gh_audit("octocat/shop", call=lambda m, p: (200, {"x-oauth-scopes": "repo, workflow"}))
        self.assertEqual((res["kind"], res["excess"]), ("classic", ["classic 토큰(repo, workflow)"]))

    def test_public_repo_skips_issues(self):
        """공개 저장소의 빈 이슈 요청은 권한이 없어도 422 가 온다. 그것으로 과하다고 하지 않는다."""
        res = c.gh_audit("octocat/site", private=False,
                         call=lambda m, p: (200, {}) if m == "GET" else ((422 if p.endswith("/issues") else 403), {}))
        self.assertEqual(res["excess"], [])
        self.assertEqual(self.events(), [])

class TokenOwnerTest(unittest.TestCase):
    """토큰을 다른 계정의 것으로 바꾸면 그 소유자를 저장소 소유자로 믿지 않는다(토큰 교체에는 서명이 없다)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.old = (c.STATE, c.EVENTS, c.GH_TOKEN_FILE, c.GH_OWNER_FILE, c.gh_get, c.ETC)
        c.STATE, c.EVENTS, c.GH_TOKEN_FILE, c.GH_OWNER_FILE, c.ETC = d, f"{d}/events.jsonl", f"{d}/gh-token", f"{d}/gh-owner", d
        self.login = "octocat"
        c.gh_get = lambda path: {"login": self.login} if path == "user" else None

    def tearDown(self):
        c.STATE, c.EVENTS, c.GH_TOKEN_FILE, c.GH_OWNER_FILE, c.gh_get, c.ETC = self.old
        self.tmp.cleanup()

    def new_token(self):
        open(c.GH_TOKEN_FILE, "w").write("github_pat_" + os.urandom(8).hex() + "\n")
        t = os.stat(c.GH_TOKEN_FILE).st_mtime + 10
        os.utime(c.GH_TOKEN_FILE, (t, t))

    def kinds(self):
        return [json.loads(l)["type"] for l in open(c.EVENTS)] if os.path.exists(c.EVENTS) else []

    def test_owner_change_is_not_trusted(self):
        self.new_token()
        self.assertEqual(c.gh_owner(refresh=True), "octocat")              # 처음 받은 토큰의 소유자는 믿는다
        self.assertEqual(c.owners({}), ["octocat"])
        self.new_token()                                                   # 같은 소유자의 새 토큰(만료 갱신)
        self.assertEqual((c.gh_owner(refresh=True), c.owners({})), ("octocat", ["octocat"]))
        self.assertEqual(self.kinds(), [])
        self.login = "mallory"
        self.new_token()
        self.assertEqual(c.gh_owner(refresh=True), "mallory")
        self.assertEqual(c.owners({}), [])                                 # 새 소유자는 믿지 않는다
        self.assertEqual(c.owners({"remote_stacks": {"owners": ["mallory"]}}), ["mallory"])    # 서버 설정에 적으면 된다
        self.assertEqual(self.kinds(), ["gh_token_owner_changed"])
        self.new_token()                                                   # 같은 새 소유자로 다시: 알림은 한 번
        c.gh_owner(refresh=True)
        self.assertEqual(self.kinds(), ["gh_token_owner_changed"])
        self.login = "octocat"                                             # 원래 소유자로 돌아오면 다시 믿는다
        self.new_token()
        self.assertEqual((c.gh_owner(refresh=True), c.owners({})), ("octocat", ["octocat"]))
        os.unlink(c.GH_OWNER_FILE)                                         # 서버에서 지우면 다음 소유자를 처음 것으로 믿는다
        self.login = "mallory"
        self.new_token()
        self.assertEqual((c.gh_owner(refresh=True), c.owners({})), ("mallory", ["mallory"]))

    def test_old_file_is_trusted(self):
        open(c.GH_OWNER_FILE, "w").write("octocat\n")                    # 0.13 이전의 한 줄 형식
        self.assertEqual((c.gh_owner(), c.trusted_gh_owner(), c.owners({})), ("octocat", "octocat", ["octocat"]))


if __name__ == "__main__":
    unittest.main()
