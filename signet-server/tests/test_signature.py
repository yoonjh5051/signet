"""서명 판정 테스트. 실행: python3 -I -m unittest discover -s tests  (signet-server 폴더에서)"""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import common as c, verify  # noqa: E402


def sh(*cmd, cwd=None, env=None):
    subprocess.run(cmd, cwd=cwd, env=env, check=True, capture_output=True)


class SignatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = cls.tmp.name
        for k in ("mine", "other"):
            sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", k, "-f", f"{d}/{k}")
        pub = open(f"{d}/mine.pub").read().split()
        with open(f"{d}/allowed", "w") as f:
            f.write(f'me namespaces="git" {pub[0]} {pub[1]}\n')
        verify.ALLOWED = f"{d}/allowed"
        cls.repo = f"{d}/repo"
        env = dict(c.GIT_ENV, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        sh("git", "init", "-q", "-b", "main", cls.repo, env=env)

        def commit(msg, key=None):
            args = ["git", "-C", cls.repo, "-c", "gpg.format=ssh"]
            if key:
                args += ["-c", f"user.signingkey={d}/{key}.pub", "commit", "-S"]
            else:
                args += ["commit"]
            sh(*args, "-q", "--allow-empty", "-m", msg, env=env)
            return subprocess.run(["git", "-C", cls.repo, "rev-parse", "HEAD"], env=env,
                                  capture_output=True, text=True).stdout.strip()

        cls.unsigned = commit("unsigned")
        cls.signed = commit("signed", "mine")
        cls.foreign = commit("foreign", "other")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_valid(self):
        r = verify.check_signature(self.repo, self.signed)
        self.assertEqual((r["status"], r["principal"]), ("valid", "me"))
        self.assertTrue(r["fingerprint"].startswith("SHA256:"))

    def test_unsigned(self):
        self.assertEqual(verify.check_signature(self.repo, self.unsigned)["status"], "none")

    def test_other_key(self):
        r = verify.check_signature(self.repo, self.foreign)
        self.assertEqual(r["status"], "untrusted")
        self.assertIsNone(r["principal"])

    def test_revoked_key(self):
        """폐기 목록에 오른 키의 서명은, 그 키가 허용 목록에 남아 있어도 받지 않는다."""
        d = self.tmp.name
        self.addCleanup(setattr, verify, "REVOKED", verify.REVOKED)
        verify.REVOKED = f"{d}/revoked"
        open(verify.REVOKED, "w").close()                              # 비어 있으면 없는 것과 같다
        self.assertEqual(verify.check_signature(self.repo, self.signed)["status"], "valid")
        pub = open(f"{d}/mine.pub").read().split()
        with open(verify.REVOKED, "w") as f:
            f.write(f"{pub[0]} {pub[1]} me 2026-12-20\n")
        r = verify.check_signature(self.repo, self.signed)
        self.assertEqual((r["status"], r["principal"]), ("untrusted", None))
        with open(verify.REVOKED, "w") as f:                           # 다른 키를 폐기한 것은 영향이 없다
            f.write(open(f"{d}/other.pub").read())
        self.assertEqual(verify.check_signature(self.repo, self.signed)["status"], "valid")

    def test_empty_allowed_list(self):
        old, verify.ALLOWED = verify.ALLOWED, "/dev/null"
        try:
            self.assertEqual(verify.check_signature(self.repo, self.signed)["status"], "untrusted")
        finally:
            verify.ALLOWED = old



class MergeSignatureTest(unittest.TestCase):
    """GitHub 병합 받기(명세 9절 v0.14, 서버 README "GitHub에서 병합하기"): 서버가 병합을 다시 계산해 같을 때만 받는다."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        lines = []
        for k in ("me", "you", "stranger"):
            sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", k, "-f", f"{d}/{k}")
            if k != "stranger":
                with open(f"{d}/{k}.pub") as f:
                    pub = f.read().split()
                lines.append(f'{k} namespaces="git" {pub[0]} {pub[1]}\n')
        with open(f"{d}/allowed", "w") as f:
            f.writelines(lines)
        self._allowed = verify.ALLOWED
        verify.ALLOWED = f"{d}/allowed"
        self.repo = f"{d}/repo"
        self.env = dict(c.GIT_ENV, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        sh("git", "init", "-q", "-b", "main", self.repo, env=self.env)
        self.st = {"accept_merges": True}

    def tearDown(self):
        verify.ALLOWED = self._allowed
        self.tmp.cleanup()

    def git(self, *a):
        return subprocess.run(["git", "-C", self.repo, *a], env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, files, key="me"):
        for n, body in files.items():
            with open(f"{self.repo}/{n}", "w") as f:
                f.write(body)
        self.git("add", "-A")
        sign = ["-c", "gpg.format=ssh", "-c", f"user.signingkey={self.d}/{key}.pub", "commit", "-S"] if key else ["commit"]
        self.git(*sign, "-q", "--allow-empty", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def merge(self, branch):
        """GitHub 의 병합 버튼처럼 서명 없는 병합 커밋을 만든다."""
        self.git("merge", "-q", "--no-ff", "--no-edit", branch)
        return self.git("rev-parse", "HEAD")

    def sig(self, sha, st=None, base=None):
        return verify.stack_signature(self.repo, sha, self.st if st is None else st, base)

    def two_branches(self, feat_key="me", main_key="me"):
        base = self.commit({"a.txt": "1"})
        self.git("switch", "-q", "-c", "feat")
        f = self.commit({"b.txt": "feat"}, feat_key)
        self.git("switch", "-q", "main")
        m = self.commit({"c.txt": "main"}, main_key)
        return base, f, m

    def test_signed_parents(self):
        _, f, m = self.two_branches(main_key="you")
        sha = self.merge("feat")
        s = self.sig(sha)
        self.assertEqual((s["status"], s["via"], s["principal"]), ("valid", "merge", "me"))   # 서명자는 둘째 부모(PR)의 것
        self.assertEqual(s["merge"], {"base": m, "head": f})
        self.assertEqual(self.sig(sha, st={})["status"], "valid")         # 기본은 켜짐
        self.assertEqual(self.sig(sha, st={"accept_merges": False})["status"], "none")   # 끄면 전처럼(서명 없음)

    def test_refused(self):
        _, f, m = self.two_branches()
        # 병합 커밋에 다른 내용을 섞은 것
        other = self.git("rev-parse", f"{self.commit({'evil.txt': 'x'}, None)}^{{tree}}")
        self.git("reset", "-q", "--hard", m)
        forged = self.git("commit-tree", other, "-p", m, "-p", f, "-m", "merge")
        s = self.sig(forged)
        self.assertNotEqual(s["status"], "valid")
        self.assertIn("다름", s["note"])
        self.assertIn("다름", verify.reject_reason(s))
        # 서명 없는 둘째 부모
        self.git("switch", "-q", "-c", "loose", m)
        u = self.commit({"d.txt": "u"}, None)
        self.git("switch", "-q", "main")
        s = self.sig(self.merge("loose"))
        self.assertEqual((s["status"], s["note"]), ("none", f"서명 없는 부모: {u[:7]}"))
        # 모르는 키로 서명한 둘째 부모
        self.git("reset", "-q", "--hard", m)
        self.git("switch", "-q", "-c", "strange", m)
        x = self.commit({"e.txt": "x"}, "stranger")
        self.git("switch", "-q", "main")
        self.assertIn(x[:7], self.sig(self.merge("strange"))["note"])
        # 부모가 셋인 병합
        self.git("reset", "-q", "--hard", m)
        self.git("switch", "-q", "-c", "third", m)
        self.commit({"g.txt": "g"})
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--no-ff", "--no-edit", "feat", "third")
        self.assertEqual(self.sig(self.git("rev-parse", "HEAD"))["note"], "부모가 셋 이상인 병합")

    def test_conflict_resolved_by_hand(self):
        self.commit({"a.txt": "1"})
        self.git("switch", "-q", "-c", "feat")
        self.commit({"a.txt": "feat"})
        self.git("switch", "-q", "main")
        self.commit({"a.txt": "main"})
        subprocess.run(["git", "-C", self.repo, "merge", "-q", "--no-ff", "feat"], env=self.env, capture_output=True)
        with open(f"{self.repo}/a.txt", "w") as f:
            f.write("both")
        self.git("add", "-A")
        self.git("commit", "-q", "--no-edit")
        self.assertEqual(self.sig(self.git("rev-parse", "HEAD"))["note"], "충돌을 손으로 푼 병합")

    def test_chains_and_deployed_content(self):
        base, f, m = self.two_branches()
        # "Update branch": 기능 브랜치에 main 을 합친 병합(서명 없음) 뒤에 다시 main 으로 병합
        self.git("switch", "-q", "feat")
        up = self.merge("main")
        self.git("switch", "-q", "main")
        top = self.merge("feat")
        self.assertEqual(self.sig(up)["via"], "merge")
        s = self.sig(top)
        self.assertEqual((s["status"], s["merge"]["head"]), ("valid", up))
        # 첫 부모가 서명 없는 배포본이어도, 이미 배포된 내용이면 믿는다
        self.git("switch", "-q", "-c", "fresh", base)
        dep = self.commit({"h.txt": "deployed"}, None)
        self.git("switch", "-q", "-c", "pr", dep)
        pr = self.commit({"i.txt": "pr"})
        self.git("switch", "-q", "fresh")
        sha = self.merge("pr")
        self.assertNotEqual(self.sig(sha)["status"], "valid")              # 배포본을 모르면 받지 않는다
        self.assertEqual(self.sig(sha, base=dep)["status"], "valid")
        self.assertEqual(self.sig(sha, base=dep)["merge"]["head"], pr)
        # 둘 다 이미 배포된 내용뿐이면 받지 않는다
        self.git("switch", "-q", "-c", "old1", base)
        o1 = self.commit({"j.txt": "1"}, None)
        self.git("switch", "-q", "-c", "old2", base)
        self.commit({"k.txt": "2"}, None)
        self.git("switch", "-q", "old1")
        both = self.merge("old2")
        self.git("switch", "-q", "-c", "later", both)
        self.commit({"l.txt": "3"}, None)
        s = self.sig(both, base=self.git("rev-parse", "HEAD"))
        self.assertEqual(s["note"], "이미 배포된 내용만 합친 병합")
        self.assertTrue(o1)

    def test_stack_signers(self):
        """스택의 signers 밖의 서명자가 서명한 부모는 믿지 않는다."""
        self.two_branches(feat_key="you")
        sha = self.merge("feat")
        self.assertEqual(self.sig(sha)["status"], "valid")
        s = self.sig(sha, st={"accept_merges": True, "signers": ["me"]})
        self.assertNotEqual(s["status"], "valid")
        self.assertIn("허용되지 않은 서명자", s["note"])

    def test_depth_limit(self):
        """병합이 이어진 이력은 MERGE_DEPTH 까지만 거슬러 본다. 넘으면 서명 없는 부모로 본다."""
        self.two_branches()
        self.git("switch", "-q", "feat")
        up = self.merge("main")                                         # 서명 없는 병합(“Update branch”)
        self.git("switch", "-q", "main")
        top = self.merge("feat")
        self.assertEqual(self.sig(top)["status"], "valid")
        self.addCleanup(setattr, verify, "MERGE_DEPTH", verify.MERGE_DEPTH)
        verify.MERGE_DEPTH = 0
        s = self.sig(top)
        self.assertEqual((s["status"], s["note"]), ("none", f"서명 없는 부모: {up[:7]}"))

    def test_merge_bomb_is_bounded(self):
        """서명 없는 병합은 GitHub 에 쓸 수 있으면 얼마든지 쌓을 수 있다. 정한 수만큼만 보고 거부한다."""
        _, f, m = self.two_branches()
        tree = self.git("merge-tree", "--write-tree", "--no-messages", m, f)
        level = [self.git("commit-tree", tree, "-p", m, "-p", f, "-m", str(i)) for i in range(32)]
        n = 0
        while len(level) > 1:
            n += 1
            level = [self.git("commit-tree", tree, "-p", x, "-p", y, "-m", f"{n}") for x, y in zip(level[::2], level[1::2])]
        self.assertEqual(self.sig(level[0])["status"], "valid")          # 63개: 한도 안
        for name, v in (("MERGE_COUNT", 10), ("MERGE_SECONDS", -1)):
            old, calls, run = getattr(verify, name), [], c.run
            setattr(verify, name, v)
            c.run = lambda cmd, **k: (calls.append(cmd), run(cmd, **k))[1]
            try:
                s = self.sig(level[0])
            finally:
                c.run = run
                setattr(verify, name, old)
            self.assertNotEqual(s["status"], "valid", name)
            self.assertLess(len(calls), 90, name)
        self.assertEqual(self.sig(level[0])["status"], "valid")

    def test_unrelated_histories(self):
        """이력이 이어지지 않는 서명된 커밋(다른 저장소의 것 등)을 합친 병합은 다시 계산하지 못해 받지 않는다."""
        self.commit({"a.txt": "1"})
        self.git("switch", "-q", "--orphan", "alien")
        self.git("rm", "-q", "-rf", "--ignore-unmatch", ".")
        self.commit({"z.txt": "other repo"})
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--no-ff", "--no-edit", "--allow-unrelated-histories", "alien")
        s = self.sig(self.git("rev-parse", "HEAD"))
        self.assertNotEqual(s["status"], "valid")
        self.assertEqual(s["note"], "병합을 다시 계산하지 못함")

    def test_rollback_does_not_take_a_parent_signed_with_a_dropped_key(self):
        """되돌리기: 병합이 합친 커밋을 서명한 키를 그 뒤에 뺐으면 그 병합으로 되돌리지 못한다.

        되돌릴 배포본은 지금 배포본의 조상이라, 평소의 "이미 배포된 내용" 규칙을 그대로 쓰면 항상 통과한다.
        """
        self.two_branches(feat_key="you")
        m = self.merge("feat")
        self.git("switch", "-q", "-c", "next")
        f2 = self.commit({"d.txt": "next"})
        self.git("switch", "-q", "main")
        m2 = self.merge("next")                        # 서명 없는 병합이 이어진 이력
        tip = self.commit({"e.txt": "tip"})

        def back(sha):
            return verify.stack_signature(self.repo, sha, self.st, tip, strict=True)
        self.assertEqual((back(m)["status"], back(m2)["status"]), ("valid", "valid"))
        with open(verify.ALLOWED) as f:
            keep = f.read()
        with open(verify.ALLOWED, "w") as f:
            f.writelines(ln for ln in keep.splitlines(True) if not ln.startswith("you "))
        self.assertEqual(self.sig(m, base=tip)["status"], "valid")     # 새 배포에서는 이미 배포된 내용이다
        s = back(m)
        self.assertNotEqual(s["status"], "valid")
        self.assertIn("부모", s["note"])
        self.assertEqual(back(m2)["status"], "valid")                  # 합친 커밋(f2)과 앞선 병합(서명 없음)은 그대로 받는다
        self.assertEqual(back(m2)["merge"]["head"], f2)
        self.assertEqual(back(tip)["status"], "valid")
        # 스택의 서명자에서 뺀 것도 같다
        with open(verify.ALLOWED, "w") as f:
            f.write(keep)
        st = dict(self.st, signers=["me"])
        self.assertEqual(verify.stack_signature(self.repo, m, st, tip)["status"], "valid")
        self.assertNotEqual(verify.stack_signature(self.repo, m, st, tip, strict=True)["status"], "valid")

    def test_not_a_merge(self):
        u = self.commit({"a.txt": "1"}, None)
        self.assertIsNone(verify.merge_signature(self.repo, u, self.st, None, {}))
        self.assertEqual(self.sig(u)["status"], "none")

    def test_merge_pr(self):
        self.assertEqual(verify.merge_pr("Merge pull request #12 from octocat/feat"), 12)
        for subject in ("Merge branch 'feat'", "Merge pull request #x from a/b", "merge pull request #3 from a/b",
                        "Merge pull request #12", "", None):
            self.assertIsNone(verify.merge_pr(subject), subject)


if __name__ == "__main__":
    unittest.main()
