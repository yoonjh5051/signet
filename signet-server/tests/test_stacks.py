"""스택 추가·제외 시험: 임시 폴더에서 요청 검사와 설정 반영을 확인한다."""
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
            f.write(f'[remote_stacks]\ndeploy_root = "{d}/root"\n'
                    f'[stacks.old]\nrepo = "me/old"\nbranch = "main"\ndeploy_dir = "{d}/root/old"\n')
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

    def test_add_remove_restore(self):
        stacks.add(self.req)
        st = c.load_config()["stacks"]["app"]
        self.assertEqual((st["repo"], st["deploy_dir"], st["mode"], st["template"], st["managed"]),
                         ("me/app", f"{self.d}/root/app", "enforce", "compose", True))
        self.assertTrue(os.path.exists(f"{c.ETC}/watch/me__app_ed25519.pub"))
        self.assertEqual(os.stat(f"{c.ETC}/watch/me__app_ed25519").st_mode & 0o777, 0o600)
        stacks.remove({"name": "app", "otp": True})
        stacks.remove({"name": "old", "otp": True})                    # 설정 파일의 스택도 제외된다
        self.assertEqual(list(c.load_config()["stacks"]), [])
        stacks.add(self.req)                                           # 같은 내용으로 다시 → 복구
        self.assertEqual(list(c.load_config()["stacks"]), ["app"])
        self.assertEqual(self.events(), ["stack_added", "stack_removed", "stack_removed", "stack_added"])

    def test_rejects(self):
        bad = [
            {"otp": False}, {"otp": None},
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
        with self.assertRaises(stacks.Rejected):
            stacks.remove({"name": "old", "otp": False})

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
            stacks.redeploy({"name": "old", "otp": False})
        with self.assertRaises(stacks.Rejected):
            stacks.redeploy({"name": "nope", "otp": True})
        stacks.redeploy({"name": "old", "otp": True, "ip": "1.2.3.4"})
        self.assertTrue(os.path.exists(f"{c.STATE}/deploy/old.retry"))
        self.assertIn("deploy_retry", self.events())


if __name__ == "__main__":
    unittest.main()
