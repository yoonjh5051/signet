"""서명 판정 시험. 실행: python3 -I -m unittest discover -s tests  (signet-server 폴더에서)"""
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


if __name__ == "__main__":
    unittest.main()
