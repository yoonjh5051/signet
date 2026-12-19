"""등록 처리 시험: 임시 폴더에서 실제 파일 형식으로 확인한다."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import common as c, enroll  # noqa: E402


class EnrollTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        os.makedirs(f"{d}/state")
        c.STATE, c.ETC, c.EVENTS = f"{d}/state", d, f"{d}/state/events.jsonl"
        enroll.ALLOWED, enroll.TOKENS = f"{d}/allowed_signers", f"{d}/ops-tokens"
        open(enroll.ALLOWED, "w").write("# 머리말\n")
        open(enroll.TOKENS, "w").close()
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{d}/k"], check=True)
        t, k = open(f"{d}/k.pub").read().split()[:2]
        self.req = {"principal": "pc1", "key_type": t, "key": k, "token_sha256": "a" * 64,
                    "ip": "1.2.3.4", "otp": True}

    def tearDown(self):
        self.tmp.cleanup()

    def events(self):
        return [json.loads(l)["type"] for l in open(c.EVENTS)]

    def test_add_then_renew(self):
        enroll.apply(self.req)
        self.assertIn(f'pc1 namespaces="git" ssh-ed25519 {self.req["key"]}', open(enroll.ALLOWED).read())
        self.assertEqual(open(enroll.TOKENS).read(), "a" * 64 + " pc1\n")
        enroll.apply(dict(self.req, token_sha256="b" * 64))
        self.assertEqual(open(enroll.ALLOWED).read().count(self.req["key"]), 1)
        self.assertEqual(open(enroll.TOKENS).read(), "b" * 64 + " pc1\n")
        self.assertEqual(self.events(), ["signer_added", "signer_token_renewed"])
        s = json.load(open(f"{c.STATE}/signers.json"))["signers"]
        self.assertEqual((len(s), s[0]["principal"]), (1, "pc1"))

    def test_rejects_bad_input(self):
        for bad in ({"principal": 'x namespaces="git"'}, {"principal": "a\nb"}, {"key": "AAAA" + "!" * 50},
                    {"key_type": "ssh-rsa"}, {"token_sha256": "zz"}, {"key": "AAAA" + "B" * 60}):
            with self.assertRaises(ValueError):
                enroll.apply(dict(self.req, **bad))
        self.assertEqual(open(enroll.ALLOWED).read(), "# 머리말\n")


if __name__ == "__main__":
    unittest.main()
