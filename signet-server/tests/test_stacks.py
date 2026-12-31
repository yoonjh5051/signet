"""스택 추가·제외 테스트: 임시 폴더에서 요청 검사와 설정 반영을 확인한다."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import common as c, stacks, deploy  # noqa: E402


class StacksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        for p in ("state", "etc/watch", "root"):
            os.makedirs(f"{d}/{p}")
        c.STATE, c.ETC, c.EVENTS = f"{d}/state", f"{d}/etc", f"{d}/state/events.jsonl"
        c.STACKS_D, c.GH_OWNER_FILE = f"{d}/etc/stacks.d", f"{d}/etc/gh-owner"
        with open(c.GH_OWNER_FILE, "w") as f:
            f.write("me\n")
        with open(f"{d}/etc/projects.toml", "w") as f:
            f.write(f'[stacks.old]\nrepo = "me/old"\nbranch = "main"\ndeploy_dir = "{d}/root/old"\n'
                    f'[remote_stacks]\ndeploy_root = "{d}/root"\n')
        self.req = {"action": "stack_add", "name": "app", "repo": "Me/app", "branch": "main",
                    "ip": "1.2.3.4", "otp": True}

    def tearDown(self):
        self.tmp.cleanup()

    def events(self):
        try:
            with open(c.EVENTS) as f:
                return [json.loads(l)["type"] for l in f]
        except OSError:
            return []

    def test_remove_can_ask_for_cleanup(self):
        """제외하면서 고른 정리는 배포 프로세스에 맡긴다. 처리 전의 한 번짜리 요청은 정리한다: 남으면 되살릴 때 옛 요청이 실행된다."""
        self.assertEqual((stacks.add_target(self.req), stacks.remove_target({"name": "app", "cleanup": "all"}),
                          stacks.remove_target({"name": "app"})), ("app:Me/app:main", "app:all", "app:none"))
        for bad in ({"name": "app", "cleanup": "everything"}, {"name": 3}, {}):
            with self.assertRaises(stacks.Rejected):
                stacks.remove_target(bad)
        stacks.add(self.req)
        with self.assertRaises(stacks.Rejected):
            stacks.remove({"name": "app", "cleanup": "everything"})
        os.makedirs(f"{c.STATE}/deploy", exist_ok=True)
        for ext in (".rollback", ".retry", ".approval.json", ".history", ".paused", ".json"):
            c.write_json(f"{c.STATE}/deploy/app{ext}", {"x": 1})
        stacks.remove({"name": "app", "otp": True, "account": "alice", "cleanup": "containers"})
        self.assertEqual(sorted(os.listdir(f"{c.STATE}/deploy")), ["app.json", "app.paused", "app.teardown"])
        t = c.read_json(stacks.teardown_path("app"))
        self.assertEqual((t["cleanup"], t["deploy_dir"], t["repo"], t["account"]),
                         ("containers", f"{self.d}/root/app", "me/app", "alice"))
        with open(c.EVENTS) as f:
            ev = [json.loads(l) for l in f][-1]
        self.assertEqual((ev["type"], ev["cleanup"]), ("stack_removed", "containers"))
        self.assertIn("컨테이너를 내립니다", ev["detail"])
        with self.assertRaises(stacks.Rejected):                       # 정리가 끝나기 전에는 되살리지 않는다
            stacks.add(self.req)
        os.unlink(stacks.teardown_path("app"))
        stacks.add(self.req)
        c.write_json(f"{c.STATE}/deploy/app.retry", {})
        stacks.remove({"name": "app", "otp": True})                    # 고르지 않으면 자동 배포만 멈춘다. 옛 요청은 그래도 정리한다
        self.assertEqual(sorted(os.listdir(f"{c.STATE}/deploy")), ["app.json", "app.paused"])

    def test_name_is_free_after_everything_is_gone(self):
        """배포 프로세스가 폴더까지 모두 지운 스택(.gone)은 정의도 정리한다. 그 이름을 다른 저장소가 쓸 수 있다."""
        stacks.add(self.req)
        stacks.remove({"name": "app", "cleanup": "all"})
        other = dict(self.req, repo="me/other")
        with self.assertRaises(stacks.Rejected):                       # 정리하는 중
            stacks.add(other)
        os.unlink(stacks.teardown_path("app"))
        with self.assertRaises(stacks.Rejected):                       # 정리하지 못했다: 폴더와 컨테이너가 남은 이름이다
            stacks.add(other)
        c.write_json(stacks.gone_path("app"), {"at": c.now()})
        with open(c.app_allow_path("app"), "w") as f:
            f.write('repo = "me/other"\n[allow]\nhost = ["web"]\n')
        stacks.add(other)
        self.assertEqual(c.load_config()["stacks"]["app"]["repo"], "me/other")
        self.assertNotIn("allow", c.load_config()["stacks"]["app"])        # 새 스택은 허용한 것 없이 시작한다
        self.assertFalse(os.path.exists(stacks.gone_path("app")))
        # 서버 설정에 적은 스택은 제외 표시를 지우면 되살아난다. 표시를 그대로 둔다
        open(f"{c.STACKS_D}/old.removed", "w").close()
        c.write_json(stacks.gone_path("old"), {})
        stacks.forget_gone()
        self.assertTrue(os.path.exists(f"{c.STACKS_D}/old.removed"))
        self.assertEqual(sorted(c.load_config()["stacks"]), ["app"])

    def test_add_remove_restore(self):
        stacks.add(self.req)
        st = c.load_config()["stacks"]["app"]
        self.assertEqual((st["repo"], st["deploy_dir"], st["mode"], st["template"], st["managed"]),
                         ("me/app", f"{self.d}/root/app", "enforce", "compose", True))
        self.assertTrue(os.path.exists(f"{c.ETC}/watch/me__app_ed25519.pub"))
        self.assertEqual(os.stat(f"{c.ETC}/watch/me__app_ed25519").st_mode & 0o777, 0o600)
        stacks.remove({"name": "app", "otp": True})
        with self.assertRaises(stacks.Rejected):                       # 서버 설정에 적은 스택은 서버에서만 뺀다
            stacks.remove({"name": "old", "otp": True})
        self.assertEqual(list(c.load_config()["stacks"]), ["old"])
        stacks.add(self.req)                                           # 같은 내용으로 다시 → 복구
        self.assertEqual(sorted(c.load_config()["stacks"]), ["app", "old"])
        self.assertEqual(self.events(), ["stack_added", "stack_removed", "stack_added"])
        with open(f"{self.d}/etc/projects.toml", "a") as f:            # 전부 앱에서 다루겠다고 적은 서버
            f.write("manage_all = true\n")
        stacks.remove({"name": "old", "otp": True})
        self.assertEqual(list(c.load_config()["stacks"]), ["app"])

    def test_stale_removed_mark(self):
        """설정에서 지운 스택의 제외 표시가 남아 있어도, 같은 이름으로 새로 추가하면 등록된다."""
        os.makedirs(c.STACKS_D)
        open(f"{c.STACKS_D}/app.removed", "w").close()
        stacks.add(self.req)
        self.assertEqual(sorted(c.load_config()["stacks"]), ["app", "old"])
        self.assertFalse(os.path.exists(f"{c.STACKS_D}/app.removed"))

    def test_otp_is_optional(self):
        """OTP 는 선택이다. 켜지 않은 계정의 요청도 추가·제외·재배포가 된다(로그인은 API 서버가 확인했다)."""
        stacks.add(dict(self.req, otp=False))
        self.assertEqual(sorted(c.load_config()["stacks"]), ["app", "old"])
        stacks.redeploy({"name": "old"})
        stacks.remove({"name": "app", "otp": False})
        self.assertEqual(sorted(c.load_config()["stacks"]), ["old"])

    def test_rejects(self):
        bad = [
            {"repo": "attacker/evil"}, {"repo": "me/../x"}, {"repo": "me/a b"}, {"repo": "me"},
            {"name": "App"}, {"name": "../x"}, {"name": "old"},
            {"branch": "a..b"}, {"branch": "-x"},
            {"template": "custom"}, {"repo": "me/old"},
        ]
        for b in bad:
            with self.assertRaises(stacks.Rejected, msg=str(b)):
                stacks.add(dict(self.req, **b))
        self.assertFalse(os.path.exists(c.STACKS_D) and os.listdir(c.STACKS_D))
        os.unlink(c.GH_OWNER_FILE)                                      # 소유자를 모르면 거부
        with self.assertRaises(stacks.Rejected):
            stacks.add(self.req)
        with self.assertRaises(stacks.Rejected):
            stacks.remove({"name": "nope", "otp": True})

    def test_limits_owners_and_stack_fields(self):
        with open(f"{self.d}/etc/projects.toml", "a") as f:
            f.write('owners = ["My-Org"]\nsigners = ["alice"]\n[limits]\nremote_stacks = 2\naccounts = 0\nbogus = 3\n'
                    '[host]\nname = "home"\n')
        bad = []
        lim = c.limits(bad)
        self.assertEqual((lim["remote_stacks"], lim["accounts"], lim["signers"]), (2, 16, 8))     # 범위를 벗어난 값은 기본값
        self.assertEqual(sorted(bad), ["accounts", "bogus"])
        stacks.add(dict(self.req, name="a1", repo="my-org/tool"))                 # 조직 저장소: 설정에 적힌 표기로 저장
        st = c.load_config()["stacks"]["a1"]
        self.assertEqual((st["repo"], st["signers"]), ("My-Org/tool", ["alice"]))  # 원격 스택의 서명자는 서버 설정에서만 온다
        with self.assertRaises(stacks.Rejected):
            stacks.add(dict(self.req, name="a2", repo="stranger/x"))
        stacks.add(dict(self.req, name="a2"))
        with self.assertRaises(stacks.Rejected):                                  # 한도 2
            stacks.add(dict(self.req, name="a3", repo="me/third"))
        # 제외한 스택은 한도에 세지 않는다. 되살릴 때도 자리가 있어야 한다
        stacks.remove({"name": "a2"})
        stacks.add(dict(self.req, name="a3", repo="me/third"))
        with self.assertRaises(stacks.Rejected) as e:
            stacks.add(dict(self.req, name="a2"))
        self.assertIn("2개", str(e.exception))
        stacks.remove({"name": "a3"})
        with self.assertRaises(stacks.Rejected) as e:                              # 제외한 이름을 다른 저장소가 잇지 못한다
            stacks.add(dict(self.req, name="a2", repo="me/other"))
        self.assertIn("제외한 스택(me/app", str(e.exception))
        stacks.add(dict(self.req, name="a4"))                                      # 같은 저장소를 새 이름으로
        with self.assertRaises(stacks.Rejected) as e:                              # 그러면 옛 이름은 되살리지 못한다(두 번 배포된다)
            stacks.add(dict(self.req, name="a2"))
        self.assertIn("a4 스택으로 이미", str(e.exception))
        stacks.remove({"name": "a4"})
        stacks.add(dict(self.req, name="a2"))
        # 요청이 스스로 정할 수 없는 항목은 읽을 때 버린다
        p = f"{c.STACKS_D}/a2.json"
        st = json.load(open(p)); st.update(signers=["mallory"], group="prod", allow={"privileged": ["x"]})
        json.dump(st, open(p, "w"))
        got = c.load_config()["stacks"]["a2"]
        self.assertEqual((got["signers"], got.get("group"), got.get("allow")), (["alice"], None, None))
        for bad_toml in ('signers = []\n', 'signers = ["a b"]\n', 'group = "x y"\n'):
            with open(f"{c.STACKS_D}/z.toml", "w") as f:
                f.write('repo = "me/z"\n' + bad_toml)
            with self.assertRaises(ValueError, msg=bad_toml):
                c.load_config()
        os.unlink(f"{c.STACKS_D}/z.toml")

    def test_event_carries_account(self):
        stacks.add(dict(self.req, account="alice"))
        with open(c.EVENTS) as f:
            ev = [json.loads(l) for l in f][-1]
        self.assertEqual((ev["type"], ev["account"], ev["ip"]), ("stack_added", "alice", "1.2.3.4"))
        self.assertIn("alice 계정이", ev["detail"])
        stacks.remove({"name": "app", "ip": "1.2.3.4", "account": "bad name!"})     # 형식이 틀린 이름은 싣지 않는다
        with open(c.EVENTS) as f:
            self.assertIsNone([json.loads(l) for l in f][-1].get("account"))

    def test_misplaced_key_under_allow(self):
        """allow 표 아래에 적힌 스택 항목은 아무 알림 없이 빠지지 않고 설정 오류가 된다."""
        with open(f"{self.d}/etc/projects.toml", "a") as f:
            f.write('[stacks.old.allow]\nbinds = ["/srv/x"]\nmode = "enforce"\n')
        with self.assertRaises(ValueError) as e:
            c.load_config()
        self.assertIn("mode", str(e.exception))

    def test_disabled_without_root(self):
        with open(f"{self.d}/etc/projects.toml", "w") as f:
            f.write("mode = 'observe'\n")
        with self.assertRaises(stacks.Rejected):
            stacks.add(self.req)

    def test_first_deploy_needs_empty_dir(self):
        st = {"deploy_dir": f"{self.d}/root/app", "managed": True}
        self.assertIsNone(deploy.prepare_new_dir(st))
        self.assertTrue(os.path.isdir(st["deploy_dir"]))
        self.assertIsNone(deploy.prepare_new_dir(st))                   # 비어 있으면 통과
        with open(f"{st['deploy_dir']}/x", "w") as f:
            f.write("1")
        self.assertIn("이미 있음", deploy.prepare_new_dir(st))


    def test_redeploy_request(self):
        with self.assertRaises(stacks.Rejected):
            stacks.redeploy({"name": "nope", "otp": True})
        stacks.redeploy({"name": "old", "otp": True, "ip": "1.2.3.4"})
        self.assertTrue(os.path.exists(f"{c.STATE}/deploy/old.retry"))
        self.assertIn("deploy_retry", self.events())


if __name__ == "__main__":
    unittest.main()
