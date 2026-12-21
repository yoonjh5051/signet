"""등록 처리 시험: 임시 폴더에서 실제 파일 형식으로 확인한다."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import accounts, common as c, enroll  # noqa: E402


class EnrollTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        os.makedirs(f"{d}/state")
        c.STATE, c.ETC, c.EVENTS = f"{d}/state", d, f"{d}/state/events.jsonl"
        enroll.ALLOWED, enroll.TOKENS = f"{d}/allowed_signers", f"{d}/ops-tokens"
        enroll.PENDING, enroll.REVOKED = f"{d}/pending_signers.json", f"{d}/revoked_signers"
        accounts.FILE = f"{d}/accounts.json"
        self.d = d
        open(enroll.ALLOWED, "w").write("# 머리말\n")
        open(enroll.TOKENS, "w").close()
        with open(f"{d}/projects.toml", "w") as f:        # 아래 시험들은 OTP 를 확인하면 바로 허락하는 서버를 본다
            f.write('[accounts]\nsigner_requires = "otp"\n')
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


    def test_without_otp_waits_for_approval(self):
        """OTP 를 확인하지 않은 요청의 새 키는 허용 목록에 들어가지 않는다. 서버에서 승인해야 한다."""
        enroll.apply(dict(self.req, otp=False, account="alice"))
        self.assertEqual(open(enroll.ALLOWED).read(), "# 머리말\n")
        self.assertEqual(open(enroll.TOKENS).read(), "")                  # 조회 토큰도 아직이다
        self.assertEqual(oct(os.stat(enroll.PENDING).st_mode & 0o777), "0o600")
        s = json.load(open(f"{c.STATE}/signers.json"))
        self.assertEqual((s["signers"], [p["principal"] for p in s["pending"]]), ([], ["pc1"]))
        self.assertNotIn(self.req["key"], json.dumps(s))                  # 창구에는 지문만 나간다
        enroll.apply(dict(self.req, otp=False, token_sha256="c" * 64))    # 같은 키를 다시 보내면 요청이 바뀔 뿐
        self.assertEqual(len(enroll.pending()), 1)
        with self.assertRaises(ValueError):
            enroll.approve("nobody")
        self.assertIn("허락했습니다", enroll.approve("pc1"))
        self.assertIn(self.req["key"], open(enroll.ALLOWED).read())
        self.assertEqual(open(enroll.TOKENS).read(), "c" * 64 + " pc1\n")
        self.assertEqual(enroll.pending(), [])
        self.assertEqual(self.events(), ["signer_pending", "signer_pending", "signer_added"])
        self.assertIn("alice 계정이 요청했습니다", open(c.EVENTS).readline())

    def test_default_is_approval_and_web_setting_overrides(self):
        """적지 않은 서버는 OTP 를 확인했어도 승인을 받는다. 웹 설정에서 고른 값이 projects.toml 보다 먼저다."""
        os.unlink(f"{self.d}/projects.toml")
        self.assertEqual(accounts.settings(self.d)["signer_requires"], "approve")
        enroll.apply(self.req)
        self.assertEqual(len(enroll.pending()), 1)
        self.assertEqual(open(enroll.ALLOWED).read(), "# 머리말\n")
        c.write_json(f"{self.d}/settings.json", {"signer_requires": "otp", "require_otp": True, "x": 1})
        self.assertEqual(accounts.site_settings(self.d), {"signer_requires": "otp", "require_otp": True})
        enroll.apply(self.req)
        self.assertIn(self.req["key"], open(enroll.ALLOWED).read())

    def test_same_name_warns_before_replacing_the_old_device(self):
        """같은 이름의 기기가 이미 있으면, 새 키의 요청·승인 사건과 승인 결과가 기존 기기의 조회가 끊긴다고 알린다."""
        open(enroll.TOKENS, "w").write("d" * 64 + " pc1\n")              # 기존 PC
        enroll.apply(dict(self.req, otp=False, account="alice"))
        ev = [json.loads(l) for l in open(c.EVENTS)]
        self.assertEqual((ev[-1]["type"], ev[-1].get("replaces")), ("signer_pending", True))
        self.assertIn("같은 이름의 기기가 이미 있어서", ev[-1]["detail"])
        s = json.load(open(f"{c.STATE}/signers.json"))
        self.assertEqual([(p["principal"], p["replaces"], p["account"]) for p in s["pending"]], [("pc1", True, "alice")])
        self.assertEqual(open(enroll.TOKENS).read(), "d" * 64 + " pc1\n")  # 승인 전에는 그대로다
        out = enroll.approve("pc1")
        self.assertIn("기존 기기는 조회 토큰이 바뀌어", out)
        self.assertEqual(open(enroll.TOKENS).read(), self.req["token_sha256"] + " pc1 alice\n")
        ev = [json.loads(l) for l in open(c.EVENTS)]
        self.assertEqual((ev[-1]["type"], ev[-1].get("replaced")), ("signer_added", True))

    def test_reject_drops_only_the_request(self):
        enroll.apply(dict(self.req, otp=False, account="alice"))
        fp = enroll.pending()[0]["fingerprint"]
        with self.assertRaises(ValueError):
            enroll.reject("SHA256:" + "A" * 43, "계정 root1")
        enroll.reject(fp, "계정 root1")
        self.assertEqual(enroll.pending(), [])
        self.assertEqual(open(enroll.ALLOWED).read(), "# 머리말\n")
        self.assertEqual(self.events()[-1], "signer_declined")
        w = json.load(open(enroll.waiting_path()))                       # 그 PC 의 조회에 거부됐다고 답할 수 있게 적어 둔다
        self.assertEqual((w["pending"], list(w["declined"])), ([], [self.req["token_sha256"]]))
        self.assertEqual(oct(os.stat(enroll.waiting_path()).st_mode & 0o777), "0o640")
        enroll.apply(dict(self.req, otp=False, account="alice"))         # 다시 요청하면 대기로 돌아간다
        w = json.load(open(enroll.waiting_path()))
        self.assertEqual((w["pending"], w["declined"]), ([self.req["token_sha256"]], {}))

    def test_approve_mode_and_unconfirmed_account(self):
        with open(f"{self.d}/projects.toml", "w") as f:
            f.write('[accounts]\nsigner_requires = "approve"\n')
        enroll.apply(self.req)                                            # OTP 를 확인했어도 기다린다
        self.assertEqual(len(enroll.pending()), 1)
        enroll.remove_signer("pc1")                                       # 대기 중인 요청을 버린다
        self.assertEqual(enroll.pending(), [])
        with open(f"{self.d}/projects.toml", "w") as f:
            f.write('[accounts]\nsigner_requires = "otp"\n')
        accounts.save({"web": {"pw": {}, "unconfirmed": True}, "cli": {"pw": {}}})
        enroll.apply(dict(self.req, account="web"))                       # 관리 화면에서 만든 뒤 확인하지 않은 계정
        self.assertEqual(len(enroll.pending()), 1)
        enroll.apply(dict(self.req, account="cli"))
        self.assertIn(self.req["key"], open(enroll.ALLOWED).read())

    def test_remove_and_revoke(self):
        enroll.apply(self.req)
        fp = json.load(open(f"{c.STATE}/signers.json"))["signers"][0]["fingerprint"]
        self.assertIn("pc1", enroll.list_signers())
        with self.assertRaises(ValueError):
            enroll.remove_signer("nobody")
        self.assertIn("폐기했습니다", enroll.remove_signer(fp))             # 지문으로도 고른다
        self.assertEqual(open(enroll.ALLOWED).read(), "# 머리말\n")
        self.assertEqual(open(enroll.TOKENS).read(), "")
        self.assertIn(self.req["key"], open(enroll.REVOKED).read())
        with self.assertRaises(ValueError):                               # 폐기한 키는 다시 등록되지 않는다
            enroll.apply(self.req)
        self.assertEqual(json.load(open(f"{c.STATE}/signers.json"))["signers"], [])
        self.assertEqual(self.events(), ["signer_added", "signer_removed"])
        open(enroll.TOKENS, "w").write("d" * 64 + " phone\n")
        enroll.revoke_token("phone")
        self.assertEqual(open(enroll.TOKENS).read(), "")
        with self.assertRaises(ValueError):
            enroll.revoke_token("phone")

    def test_too_many_pending(self):
        for i in range(enroll.MAX_PENDING):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/p{i}"], check=True)
            t, k = open(f"{self.d}/p{i}.pub").read().split()[:2]
            enroll.apply(dict(self.req, principal=f"p{i}", key=k, otp=False))
        with self.assertRaises(ValueError):
            enroll.apply(dict(self.req, otp=False))


if __name__ == "__main__":
    unittest.main()
