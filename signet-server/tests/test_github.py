"""GitHub 토큰 시험: 거부된 토큰을 알아채고, 달라졌을 때 한 번만 알리는지."""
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
        self.assertEqual((self.events(), c.gh_status()["token"]), ([], "ok"))    # 처음부터 통하면 조용하다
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


if __name__ == "__main__":
    unittest.main()
