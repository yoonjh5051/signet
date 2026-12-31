"""등록 처리 테스트: 임시 폴더에서 실제 파일 형식으로 확인한다."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import accounts, common as c, enroll, stacks  # noqa: E402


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
        enroll.USED = f"{d}/state/.approvals.json"
        enroll.DECLINED = f"{d}/state/.declined.json"
        open(f"{d}/server-id", "w").write("ab" * 16 + "\n")
        accounts.save({"boss": {"pw": {}, "role": "admin"}})
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{d}/k"], check=True)
        t, k = open(f"{d}/k.pub").read().split()[:2]
        self.req = {"principal": "pc1", "key_type": t, "key": k, "token_sha256": "a" * 64,
                    "ip": "1.2.3.4", "otp": True}
        self.fp = enroll.fingerprint(t, k)

    def tearDown(self):
        self.tmp.cleanup()

    def sign(self, action, target, keyfile="k"):
        """그 키로 서명한 승인(앱이 하는 일)."""
        exp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 300))
        payload = enroll.approval_text("ab" * 16, action, target, os.urandom(16).hex(), exp)
        r = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", f"{self.d}/{keyfile}", "-n", "signet-approve"],
                           input=payload.encode(), capture_output=True, check=True)
        return {"payload": payload, "signature": r.stdout.decode()}

    def first(self):
        """boss(admin)가 이 서버의 첫 키로 pc1 을 넣는다."""
        enroll.apply(dict(self.req, account="boss"))
        self.assertIn(self.req["key"], open(enroll.ALLOWED).read())

    def events(self):
        return [json.loads(l)["type"] for l in open(c.EVENTS)]

    def test_add_then_renew(self):
        """이미 허용된 키로 토큰을 다시 받으려면 그 키로 서명한 승인이 있어야 하고, 이름도 그 키의 것이어야 한다."""
        self.first()
        self.assertEqual(open(enroll.TOKENS).read(), "a" * 64 + f" pc1 boss {self.fp}\n")
        fp = enroll.fingerprint(self.req["key_type"], self.req["key"])
        with self.assertRaises(ValueError):                               # 공개 키만으로는 받지 못한다
            enroll.apply(dict(self.req, token_sha256="b" * 64))
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/k2"], check=True)
        with self.assertRaises(ValueError):                               # 다른 키의 서명도
            enroll.apply(dict(self.req, token_sha256="b" * 64, approval=self.sign("token_renew", fp, "k2")))
        with self.assertRaises(ValueError):                               # 남의 이름으로도
            enroll.apply(dict(self.req, principal="pc9", token_sha256="b" * 64, approval=self.sign("token_renew", fp)))
        self.assertEqual(open(enroll.TOKENS).read(), "a" * 64 + f" pc1 boss {self.fp}\n")
        enroll.apply(dict(self.req, token_sha256="b" * 64, approval=self.sign("token_renew", fp)))
        self.assertEqual(open(enroll.ALLOWED).read().count(self.req["key"]), 1)
        self.assertEqual(open(enroll.TOKENS).read(), "b" * 64 + " pc1\n")
        self.assertEqual(self.events(), ["signer_added", "signer_token_renewed"])
        s = json.load(open(f"{c.STATE}/signers.json"))["signers"]
        self.assertEqual((len(s), s[0]["principal"]), (1, "pc1"))

    def test_site_otp_from_ops_setting(self):
        """[ops] web_require_otp 로만 OTP 필수를 켠 서버도 root 프로세스가 OTP 확인을 다시 본다(API 서버와 같은 값)."""
        accounts.save({"boss": {"pw": {}, "role": "admin"}, "dan": {"pw": {}, "role": "deployer"}})
        req = {"account": "dan", "otp": False}
        self.assertEqual(enroll.authorize(req, "redeploy"), "dan")            # 설정이 없으면 OTP 는 선택
        with open(f"{self.d}/projects.toml", "w") as f:
            f.write("[ops]\nweb_require_otp = true\n")
        with self.assertRaises(ValueError):
            enroll.authorize(req, "redeploy")
        self.assertEqual(enroll.authorize(dict(req, otp=True), "redeploy"), "dan")
        c.write_json(f"{self.d}/settings.json", {"require_otp": False})      # 앱에서 고른 값이 먼저다
        self.assertEqual(enroll.authorize(req, "redeploy"), "dan")
        c.write_json(f"{self.d}/settings.json", {})
        with open(f"{self.d}/projects.toml", "w") as f:                       # 읽지 못하는 설정은 켜진 것으로 본다
            f.write("[ops\n")
        with self.assertRaises(ValueError):
            enroll.authorize(req, "redeploy")

    def test_rejects_bad_input(self):
        for bad in ({"principal": 'x namespaces="git"'}, {"principal": "a\nb"}, {"principal": "pc1\n"}, {"token_sha256": "a" * 64 + "\n"},
                    {"key": self.req["key"] + "\n"}, {"key": "AAAA" + "!" * 50},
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
        self.assertNotIn(self.req["key"], json.dumps(s))                  # API 서버에는 지문만 나간다
        enroll.apply(dict(self.req, otp=False, account="alice", token_sha256="c" * 64))    # 같은 키를 다시 보내면 요청이 바뀔 뿐
        self.assertEqual(len(enroll.pending()), 1)
        with self.assertRaises(ValueError):
            enroll.approve("nobody")
        self.assertIn("허용했습니다", enroll.approve("pc1"))
        self.assertIn(self.req["key"], open(enroll.ALLOWED).read())
        self.assertEqual(open(enroll.TOKENS).read(), "c" * 64 + f" pc1 alice {self.fp}\n")
        self.assertEqual(enroll.pending(), [])
        self.assertEqual(self.events(), ["signer_pending", "signer_pending", "signer_added"])
        self.assertIn("alice 계정이 요청했습니다", open(c.EVENTS).readline())

    def test_new_keys_always_wait(self):
        """첫 키 뒤의 새 키는 OTP 를 확인했어도 항상 승인을 기다린다. 예전의 signer_requires = "otp" 는 읽지 않는다."""
        self.first()
        with open(f"{self.d}/projects.toml", "w") as f:
            f.write('[accounts]\nsigner_requires = "otp"\nweb_requests = true\n')
        c.write_json(f"{self.d}/settings.json", {"signer_requires": "otp", "require_otp": True, "x": 1})
        self.assertEqual(accounts.site_settings(self.d), {"require_otp": True})
        self.assertEqual(accounts.settings(self.d), {"require_otp": True})
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/k2"], check=True)
        k2 = open(f"{self.d}/k2.pub").read().split()[1]
        enroll.apply(dict(self.req, principal="pc2", key=k2, token_sha256="b" * 64, account="boss"))
        self.assertEqual([p["principal"] for p in enroll.pending()], ["pc2"])
        self.assertNotIn(k2, open(enroll.ALLOWED).read())

    def test_pending_key_cannot_change_its_name(self):
        """관리자가 이름을 보고 지문에 서명하는 사이에 기다리는 키의 이름이나 계정이 바뀌지 않는다."""
        accounts.save({"boss": {"pw": {}, "role": "admin"}, "bob": {"pw": {}, "role": "deployer"}, "eve": {"pw": {}, "role": "deployer"}})
        enroll.apply(dict(self.req, account="bob"))
        for bad in ({"principal": "alice", "account": "bob"}, {"account": "eve"}):
            with self.assertRaises(ValueError) as e:
                enroll.apply(dict(self.req, token_sha256="c" * 64, **bad))
            self.assertNotIn("bob", str(e.exception))
        self.assertEqual([(p["principal"], p["account"], p["token_sha256"]) for p in enroll.pending()], [("pc1", "bob", "a" * 64)])
        enroll.apply(dict(self.req, account="bob", token_sha256="d" * 64))           # 같은 이름·계정이면 토큰만 바뀐다
        self.assertEqual([p["token_sha256"] for p in enroll.pending()], ["d" * 64])
        # 옛 버전이 받아 둔, 이름 끝에 줄바꿈이 든 요청은 승인할 수 없다
        c.write_json(enroll.PENDING, {"pending": [dict(enroll.pending()[0], principal="pc1\n")]})
        with self.assertRaises(ValueError):
            enroll.approve(self.fp, by="x")
        self.assertEqual(open(enroll.ALLOWED).read(), "# 머리말\n")

    def test_asking_again_does_not_raise_the_alarm_again(self):
        """승인을 기다리는 키를 다시 요청해도 긴급 이벤트는 처음 한 번만 난다. 반복해서 진짜 경보를 기록에서 밀어내지 못한다."""
        accounts.save({"boss": {"pw": {}, "role": "admin"}, "bob": {"pw": {}, "role": "deployer"}})
        self.addCleanup(setattr, enroll, "NOISE_MAX", enroll.NOISE_MAX)
        enroll.NOISE_MAX = 5
        enroll.apply(dict(self.req, account="bob"))
        first = enroll.pending()[0]["at"]
        for i in range(12):
            enroll.apply(dict(self.req, account="bob", token_sha256=f"{i:064x}", ip="203.0.113.7"))
        evs = [json.loads(l) for l in open(c.EVENTS)]
        self.assertEqual([(e["type"], e["severity"]) for e in evs],
                         [("signer_pending", "critical")] + [("signer_pending", "warning")] * 5 + [("requests_flood", "critical")])
        self.assertTrue(all(e.get("repeated") is True for e in evs[1:6]))
        self.assertIn("같은 서명 키를 다시 등록하는 요청이 5건을 넘었습니다", evs[-1]["detail"])
        # 요청은 하나 그대로이고, 그 기기가 방금 받은 조회 토큰으로만 바뀐다
        self.assertEqual([(p["principal"], p["account"], p["token_sha256"], p["ip"], p["at"]) for p in enroll.pending()],
                         [("pc1", "bob", f"{11:064x}", "203.0.113.7", first)])
        self.assertEqual(c.read_json(enroll.waiting_path(), {})["pending"], [f"{11:064x}"])

    def test_declined_key_cannot_come_back_under_another_name(self):
        """거부한 요청에 낸 승인이 살아 있는 동안, 같은 키를 다른 이름이나 계정으로 다시 올리지 못한다.

        API 서버가 뚫리면 관리자가 서명한 승인(지문에만 서명한다)을 붙들어 두고, 거부를 꾸민 뒤 다른 이름으로 다시 올릴 수 있다.
        """
        accounts.save({"boss": {"pw": {}, "role": "admin"}, "bob": {"pw": {}, "role": "deployer"}, "eve": {"pw": {}, "role": "deployer"}})
        self.first()
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/k2"], check=True)
        t2, k2 = open(f"{self.d}/k2.pub").read().split()[:2]
        fp2 = enroll.fingerprint(t2, k2)
        req = dict(self.req, principal="pc2", key_type=t2, key=k2, token_sha256="b" * 64, account="bob")
        enroll.apply(req)
        held = self.sign("signer_approve", fp2)         # 관리자가 "pc2, bob" 을 보고 서명했지만 API 서버가 보내지 않았다
        enroll.reject(fp2, "boss")
        self.assertEqual(os.stat(enroll.DECLINED).st_mode & 0o777, 0o600)
        for bad in ({"principal": "alice"}, {"account": "eve"}):
            with self.assertRaises(ValueError) as e:
                enroll.apply(dict(req, **bad))
            self.assertIn("방금", str(e.exception))
        self.assertEqual(enroll.pending(), [])
        enroll.apply(req)                               # 본 그대로의 이름과 계정이면 받는다
        enroll.manage({"account": "boss", "otp": True, "op": "signer_approve", "fingerprint": fp2, "approval": held})
        self.assertIn(f"pc2 namespaces", open(enroll.ALLOWED).read())
        # 계정을 지워 요청이 버려진 것, 서버에서 이름으로 버린 것도 같다
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/k3"], check=True)
        t3, k3 = open(f"{self.d}/k3.pub").read().split()[:2]
        req = dict(self.req, principal="pc3", key_type=t3, key=k3, token_sha256="c" * 64, account="eve")
        enroll.apply(req)
        enroll.drop_account_pending("eve")
        with self.assertRaises(ValueError):
            enroll.apply(dict(req, account="bob"))
        # 승인이 더는 살아 있을 수 없는 때가 지나면 다시 받는다
        data = c.read_json(enroll.DECLINED)
        data[k3][2] = time.time() - 1
        c.write_json(enroll.DECLINED, data)
        enroll.apply(dict(req, account="bob", principal="other"))
        self.assertEqual([(p["principal"], p["account"]) for p in enroll.pending()], [("other", "bob")])
        # 기한을 멀리 적어 둔 기록은 믿지 않는다(파일이 깨졌거나 시계가 바뀌었다)
        c.write_json(enroll.DECLINED, {k3: ["x", "y", time.time() + 10 ** 6], "bad": 1})
        self.assertEqual(enroll._declined(), {})

    def test_same_name_warns_before_replacing_the_old_device(self):
        """같은 이름의 기기가 이미 있으면, 새 키의 요청·승인 이벤트와 승인 결과가 기존 기기의 조회가 끊긴다고 알린다."""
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
        self.assertEqual(open(enroll.TOKENS).read(), self.req["token_sha256"] + f" pc1 alice {self.fp}\n")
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

    def test_first_key_needs_no_approval(self):
        """허용된 키가 하나도 없는 서버에서 admin 계정이 보낸 첫 키는 승인 없이 들어간다. 둘째부터는 기다린다."""
        accounts.save({"boss": {"pw": {}, "role": "admin"}, "dan": {"pw": {}, "role": "deployer"}})
        for who in ("dan", None):                                         # admin 이 아니면 첫 키라도 기다린다
            enroll.apply(dict(self.req, account=who, otp=False))
            self.assertEqual(len(enroll.pending()), 1)
            enroll.remove_signer("pc1")
            os.unlink(enroll.DECLINED)                                    # 방금 버린 키를 다른 계정으로 올리는 것은 따로 본다
        enroll.apply(dict(self.req, account="dan", otp=False))            # 기다리는 키가 있으면 첫 키로 보지 않는다
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/k2"], check=True)
        k2 = open(f"{self.d}/k2.pub").read().split()[1]
        enroll.apply(dict(self.req, principal="pc2", key=k2, account="boss", otp=False))
        self.assertEqual(len(enroll.pending()), 2)
        enroll.remove_signer("pc1"), enroll.remove_signer("pc2")
        enroll.apply(dict(self.req, account="boss", otp=False))           # 첫 키. 방금 버린 키여도 된다(쓸 승인이 있을 수 없다)
        self.assertIn(self.req["key"], open(enroll.ALLOWED).read())
        ev = [json.loads(l) for l in open(c.EVENTS)][-1]
        self.assertEqual(ev["type"], "signer_added")
        self.assertIn("첫 키라서 승인 없이", ev["detail"])
        enroll.apply(dict(self.req, principal="pc2", key=k2, account="boss", otp=True, token_sha256="b" * 64))
        self.assertEqual([p["principal"] for p in enroll.pending()], ["pc2"])

    def test_no_first_key_after_revoking(self):
        """한 번이라도 키를 폐기한 서버는 첫 키 길을 닫는다(키를 모두 지워 승인 없이 넣는 길을 막는다)."""
        accounts.save({"boss": {"pw": {}, "role": "admin"}})
        enroll.apply(dict(self.req, account="boss", otp=False))
        self.assertIn(self.req["key"], open(enroll.ALLOWED).read())        # 첫 키
        enroll.remove_signer("pc1")                                        # 모두 지웠다
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/k2"], check=True)
        k2 = open(f"{self.d}/k2.pub").read().split()[1]
        enroll.apply(dict(self.req, principal="pc1", key=k2, account="boss", otp=True, token_sha256="b" * 64))
        self.assertEqual([p["principal"] for p in enroll.pending()], ["pc1"])     # 기다린다
        self.assertNotIn(k2, open(enroll.ALLOWED).read())
        self.assertIn("넣었습니다", enroll.add_signer("pc2", f"{self.d}/k2.pub"))   # 서버에서는 넣는다

    def test_taken_name_waits(self):
        """이미 허용된 이름으로 온 새 키도 승인을 기다리고, 그 기기의 조회 토큰은 그대로다."""
        self.first()
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/k2"], check=True)
        k2 = open(f"{self.d}/k2.pub").read().split()[1]
        enroll.apply(dict(self.req, key=k2, token_sha256="b" * 64, account="boss"))       # 같은 이름, 다른 키
        self.assertNotIn(k2, open(enroll.ALLOWED).read())
        self.assertEqual([p["principal"] for p in enroll.pending()], ["pc1"])
        self.assertEqual(open(enroll.TOKENS).read(), "a" * 64 + f" pc1 boss {self.fp}\n")

    def test_removed_account_loses_device_tokens(self):
        open(enroll.TOKENS, "w").write("a" * 64 + " pc1 dan\n" + "b" * 64 + " pc2 amy\n" + "c" * 64 + " pc3\n")
        self.assertEqual(enroll.drop_account_tokens("dan"), ["pc1"])
        self.assertEqual(open(enroll.TOKENS).read(), "b" * 64 + " pc2 amy\n" + "c" * 64 + " pc3\n")
        self.assertEqual(enroll.drop_account_tokens("nobody"), [])

    def test_removed_account_loses_pending_requests(self):
        """지운 계정이 보낸 등록 요청은 버린다. 같은 이름의 새 계정을 만들어도 옛 기기가 그 범위를 얻지 못한다."""
        self.first()
        ks = []
        for n in ("k2", "k3"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/{n}"], check=True)
            ks.append(open(f"{self.d}/{n}.pub").read().split()[1])
        enroll.apply(dict(self.req, principal="old-pc", key=ks[0], token_sha256="b" * 64, account="dan"))
        enroll.apply(dict(self.req, principal="amy-pc", key=ks[1], token_sha256="c" * 64, account="amy"))
        self.assertEqual(enroll.drop_account_pending("dan"), ["old-pc"])
        self.assertEqual([p["principal"] for p in enroll.pending()], ["amy-pc"])
        with self.assertRaises(ValueError):
            enroll.approve("old-pc")
        w = json.load(open(enroll.waiting_path()))                        # 그 PC 의 앱은 거부됐다고 안다
        self.assertEqual((w["pending"], list(w["declined"])), (["c" * 64], ["b" * 64]))
        self.assertEqual(self.events()[-1], "signer_declined")
        n = len(self.events())
        self.assertEqual(enroll.drop_account_pending("nobody"), [])
        self.assertEqual(len(self.events()), n)

    def test_add_signer_command(self):
        """signet add-signer: 서버에서 공개 키를 바로 넣는다. 줄로도, .pub 파일로도 받는다."""
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/k2"], check=True)
        line = open(f"{self.d}/k2.pub").read()
        self.assertIn("넣었습니다", enroll.add_signer("pc1", f"{self.d}/k.pub"))
        self.assertIn("넣었습니다", enroll.add_signer("pc2", line))
        text = open(enroll.ALLOWED).read()
        self.assertIn(f'pc1 namespaces="git" ssh-ed25519 {self.req["key"]}', text)
        self.assertIn(f'pc2 namespaces="git" ssh-ed25519 {line.split()[1]}', text)
        self.assertEqual(open(enroll.TOKENS).read(), "")                  # 조회 토큰은 앱에서 등록할 때 받는다
        self.assertEqual(self.events(), ["signer_added", "signer_added"])
        for name, key in (("pc1", line), ("pc3", line), ("a b", line), ("pc3", "ssh-rsa AAAA"), ("pc3", "nothing")):
            with self.assertRaises(ValueError):
                enroll.add_signer(name, key)
        fp = enroll.fingerprint(self.req["key_type"], self.req["key"])  # 그 PC 의 앱이 같은 키로 등록: 서명하고 토큰만 받는다
        enroll.apply(dict(self.req, token_sha256="c" * 64, approval=self.sign("token_renew", fp)))
        self.assertEqual(open(enroll.TOKENS).read(), "c" * 64 + " pc1\n")
        enroll.remove_signer("pc2")
        with self.assertRaises(ValueError):                               # 폐기한 키는 다시 넣지 못한다
            enroll.add_signer("pc2", line)

    def test_same_name_keys_are_removed_one_by_one(self):
        """PC 를 바꿔 이름이 같은 키가 둘이 됐을 때, 하나를 빼면서 다른 것까지 폐기하지 않는다(폐기는 되돌릴 수 없다)."""
        self.first()
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/k2"], check=True)
        k2 = open(f"{self.d}/k2.pub").read().split()[1]
        fp2 = enroll.fingerprint("ssh-ed25519", k2)
        new = dict(self.req, key=k2, token_sha256="b" * 64, account="boss")
        enroll.apply(new)
        run = lambda **q: enroll.manage(dict({"op": "signer_remove", "account": "boss", "otp": True}, **q))   # noqa: E731
        with self.assertRaisesRegex(ValueError, "이름이 아닙니다"):
            run(name="pc9", fingerprint=self.fp)
        # 옛 키를 먼저 빼도 같은 이름으로 기다리는 새 키의 요청은 남는다
        saved = [open(p).read() for p in (enroll.ALLOWED, enroll.TOKENS)]
        run(name="pc1", fingerprint=self.fp)
        self.assertEqual([p["fingerprint"] for p in enroll.pending()], [fp2])
        for p, text in zip((enroll.ALLOWED, enroll.TOKENS, enroll.REVOKED), saved + [""]):
            open(p, "w").write(text)
        enroll.approve("pc1")                                             # 이제 둘 다 허용된다. 토큰은 새 PC 의 것이다
        both = open(enroll.ALLOWED).read()
        for ask in (lambda: run(name="pc1"), lambda: enroll.remove_signer("pc1")):     # 이름만으로는 고르지 않는다
            with self.assertRaisesRegex(ValueError, "지문으로 골라"):
                ask()
        self.assertEqual(open(enroll.ALLOWED).read(), both)
        run(name="pc1", fingerprint=self.fp)
        self.assertNotIn(self.req["key"], open(enroll.ALLOWED).read())
        self.assertIn(k2, open(enroll.ALLOWED).read())
        self.assertNotIn(k2, open(enroll.REVOKED).read())
        self.assertEqual(open(enroll.TOKENS).read(), "b" * 64 + f" pc1 boss {fp2}\n")
        # 새 키를 빼면 옛 키가 남아 있어도 새 PC 의 토큰은 없앤다. 지문이 적히지 않은 옛 줄은 마지막 키의 것으로 본다
        for line in (f" pc1 boss {fp2}\n", " pc1 boss\n"):
            open(enroll.ALLOWED, "w").write(both), open(enroll.TOKENS, "w").write("b" * 64 + line)
            enroll.remove_signer(fp2)
            self.assertIn(self.req["key"], open(enroll.ALLOWED).read())
            self.assertEqual(open(enroll.TOKENS).read(), "")

    def test_refused_enrolment_does_not_wait_for_approval(self):
        """API 서버가 토큰을 준 뒤에 거부한 등록: 그 PC 가 승인을 마냥 기다리지 않게 거부한 토큰으로 적는다."""
        old = enroll.ENROLL
        self.addCleanup(setattr, enroll, "ENROLL", old)
        enroll.ENROLL = f"{self.d}/enroll"
        os.makedirs(enroll.ENROLL)
        self.first()
        enroll.remove_signer("pc1")
        c.write_json(f"{enroll.ENROLL}/r.json", dict(self.req, token_sha256="e" * 64, account="boss"))
        self.assertEqual(enroll.main(), 1)
        self.assertEqual(list(json.load(open(enroll.waiting_path()))["declined"]), ["e" * 64])
        ev = [json.loads(l) for l in open(c.EVENTS)][-1]
        self.assertEqual((ev["type"], ev["principal"], ev["account"]), ("signer_rejected", "pc1", "boss"))
        os.makedirs(f"{enroll.ENROLL}/x.json/y")                          # 남으면 systemd 가 이 프로세스를 끝없이 깨운다
        enroll.main()
        self.assertEqual(os.listdir(enroll.ENROLL), [])

    def test_remove_and_revoke(self):
        self.first()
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


class StackApprovalTest(unittest.TestCase):
    """스택 추가와 제외(명세 6.3·6.4): 서명한 승인이 요청과 맞을 때만 반영한다(0.16)."""
    tearDown, sign, first, events = EnrollTest.tearDown, EnrollTest.sign, EnrollTest.first, EnrollTest.events

    def setUp(self):
        EnrollTest.setUp(self)
        d = self.d
        for obj, name, value in ((c, "STACKS_D", f"{d}/stacks.d"), (c, "GH_OWNER_FILE", f"{d}/gh-owner"), (enroll, "ENROLL", f"{d}/enroll")):
            self.addCleanup(setattr, obj, name, getattr(obj, name))
            setattr(obj, name, value)
        for p in ("enroll", "watch", "root"):
            os.makedirs(f"{d}/{p}")
        with open(c.GH_OWNER_FILE, "w") as f:
            f.write("me\n")
        with open(f"{d}/projects.toml", "w") as f:
            f.write(f'[remote_stacks]\ndeploy_root = "{d}/root"\n')
        accounts.save({"boss": {"pw": {}, "role": "admin"}})
        self.first()                                       # pc1 이 허용된 키다

    def run_req(self, action, **kw):
        req = {"action": action, "name": "app", "account": "boss", "otp": True, "ip": "1.2.3.4", "at": c.now()}
        req.update(kw)
        with open(f"{enroll.ENROLL}/r.json", "w") as f:
            json.dump(req, f)
        return enroll.main()

    def test_add_needs_a_matching_approval(self):
        body = {"repo": "me/app", "branch": "main"}
        self.assertEqual(self.run_req("stack_add", **body), 1)                                 # 승인이 없다
        for action, target in (("stack_add", "app:me/other:main"), ("stack_add", "app:me/app:dev"), ("stack_add", "blog:me/app:main"),
                               ("stack_remove", "app:me/app:main")):                           # 다른 저장소·브랜치·이름, 다른 일의 승인
            self.assertEqual(self.run_req("stack_add", approval=self.sign(action, target), **body), 1, target)
        self.assertEqual(list(c.load_config()["stacks"]), [])
        ap = self.sign("stack_add", "app:me/app:main")
        self.assertEqual(self.run_req("stack_add", approval=ap, **body), 0)
        self.assertEqual(list(c.load_config()["stacks"]), ["app"])
        self.assertEqual(self.events()[-1], "stack_added")
        self.assertEqual(self.run_req("stack_add", name="app2", approval=ap, **body), 1)       # 쓴 승인은 다시 못 쓴다

    def test_remove_approval_covers_what_is_cleaned(self):
        """무엇을 정리할지도 서명에 들어간다. API 서버가 '그대로 두기'로 받은 승인에 '지우기'를 붙여 보내지 못한다."""
        self.assertEqual(self.run_req("stack_add", repo="me/app", approval=self.sign("stack_add", "app:me/app:main")), 0)
        self.assertEqual(self.run_req("stack_remove"), 1)
        self.assertEqual(self.run_req("stack_remove", cleanup="all", approval=self.sign("stack_remove", "app:none")), 1)
        self.assertEqual(self.run_req("stack_remove", cleanup="containers", approval=self.sign("stack_remove", "app:all")), 1)
        self.assertEqual(self.run_req("stack_remove", approval=self.sign("stack_remove", "app:all")), 1)
        self.assertEqual(list(c.load_config()["stacks"]), ["app"])
        self.assertFalse(os.path.exists(stacks.teardown_path("app")))
        self.assertEqual(self.run_req("stack_remove", cleanup="all", approval=self.sign("stack_remove", "app:all")), 0)
        self.assertEqual(list(c.load_config()["stacks"]), [])
        t = c.read_json(stacks.teardown_path("app"))
        self.assertEqual((t["cleanup"], t["deploy_dir"], t["account"]), ("all", f"{self.d}/root/app", "boss"))
        with open(c.EVENTS) as f:
            ev = [json.loads(l) for l in f][-1]
        self.assertEqual((ev["type"], ev["cleanup"], ev["account"]), ("stack_removed", "all", "boss"))


class HistoryAcceptTest(unittest.TestCase):
    """이력 이어 받기(명세 6.15): 서명한 승인이 맞을 때만 .history 를 적는다."""
    tearDown, sign, first, events = EnrollTest.tearDown, EnrollTest.sign, EnrollTest.first, EnrollTest.events

    def setUp(self):
        EnrollTest.setUp(self)
        d = self.d
        c.STACKS_D = f"{d}/stacks.d"
        enroll.ENROLL = f"{d}/enroll"
        os.makedirs(enroll.ENROLL)
        with open(f"{d}/projects.toml", "w") as f:
            f.write(f'[stacks.shop]\nrepo = "me/shop"\ndeploy_dir = "{d}/shop"\n'
                    f'[stacks.blog]\nrepo = "me/blog"\ndeploy_dir = "{d}/blog"\nsigners = ["someone"]\n')
        accounts.save({"boss": {"pw": {}, "role": "admin"}, "dan": {"pw": {}, "role": "deployer"},
                       "vic": {"pw": {}, "role": "viewer"}})
        self.first()                                       # pc1 이 허용된 키다
        self.tip, self.other = "1" * 40, "2" * 40
        os.makedirs(f"{c.STATE}/stacks")
        for n in ("shop", "blog"):
            c.write_json(f"{c.STATE}/stacks/{n}.json", {"tip": self.tip})

    def run_req(self, **kw):
        req = {"action": "history_accept", "name": "shop", "commit": self.tip, "account": "dan", "otp": True,
               "ip": "1.2.3.4", "at": c.now()}
        req.update(kw)
        with open(f"{enroll.ENROLL}/r.json", "w") as f:
            json.dump(req, f)
        return enroll.main()

    def hist(self, name="shop"):
        return c.read_json(f"{c.STATE}/deploy/{name}.history")

    def test_accept(self):
        self.assertEqual(self.run_req(approval=self.sign("history_accept", f"shop:{self.tip}")), 0)
        h = self.hist()
        self.assertEqual((h["commit"], h["by"], h["account"]), (self.tip, "pc1", "dan"))
        self.assertGreater(h["expires"], c.now())
        self.assertEqual(self.events()[-1], "history_accept_requested")

    def test_rejects(self):
        ok = lambda: self.sign("history_accept", f"shop:{self.tip}")   # noqa: E731
        bad = [
            {},                                                            # 승인 없음
            {"approval": self.sign("history_accept", f"blog:{self.tip}")},  # 다른 스택을 승인한 것
            {"approval": self.sign("history_accept", f"shop:{self.other}")},  # 다른 커밋
            {"approval": self.sign("stack_rollback", f"shop:{self.tip}")},  # 다른 일
            {"commit": self.other, "approval": self.sign("history_accept", f"shop:{self.other}")},  # 마지막 커밋이 아님
            {"account": "vic", "approval": ok()},                          # viewer 는 못 한다
            {"name": "blog", "approval": self.sign("history_accept", f"blog:{self.tip}")},  # signers 밖의 서명자
        ]
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{self.d}/k2"], check=True)
        bad.append({"approval": self.sign("history_accept", f"shop:{self.tip}", "k2")})   # 허용되지 않은 키
        for kw in bad:
            self.assertEqual(self.run_req(**kw), 1, kw)
            self.assertIsNone(self.hist())
        self.assertIsNone(self.hist("blog"))
        self.assertTrue(all(e == "stack_rejected" for e in self.events()[1:]), self.events())
        ap = ok()
        self.assertEqual(self.run_req(approval=ap), 0)
        os.unlink(f"{c.STATE}/deploy/shop.history")
        self.assertEqual(self.run_req(approval=ap), 1)                     # 같은 승인은 한 번만
        self.assertIsNone(self.hist())

    def test_accept_history_checks_before_signature(self):
        """마지막 커밋이 아니면 승인을 확인하기 전에 거절한다(승인을 헛되이 쓰지 않는다)."""
        called = []
        with self.assertRaises(stacks.Rejected):
            stacks.accept_history({"name": "shop", "commit": self.other}, lambda t: called.append(t) or "pc1")
        self.assertEqual(called, [])
