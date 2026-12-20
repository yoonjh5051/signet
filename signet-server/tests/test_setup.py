"""서버 준비·스택 관리 명령 시험: 설정 고치기, 스택별 파일, add-stack/remove-stack, 허락 목록 제안."""
import os
import pwd
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import common as c, deploy, policy, setup  # noqa: E402

ME = pwd.getpwuid(os.getuid()).pw_name


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        for p in ("state", "etc/watch", "root"):
            os.makedirs(f"{d}/{p}")
        c.STATE, c.ETC, c.EVENTS = f"{d}/state", f"{d}/etc", f"{d}/state/events.jsonl"
        c.STACKS_D = f"{d}/etc/stacks.d"
        with open(f"{d}/etc/projects.toml", "w") as f:
            f.write(f'mode = "observe"\n[ops]\nlisten = "127.0.0.1:3300"   # 주석\n'
                    f'[stacks.old]\nrepo = "me/old"\ndeploy_dir = "{d}/root/old"\n'
                    f'[remote_stacks]\ndeploy_root = "{d}/root"\ndeploy_user = "{ME}"\n')

    def tearDown(self):
        self.tmp.cleanup()

    def test_set_key(self):
        t = '# 머리\n[ops]\nlisten = "a:1"   # 듣는 곳\n\n[host]\ndisks = ["/"]\n'
        t2 = setup.set_key(t, "ops", "listen", '"b:2"')
        self.assertEqual(tomllib.loads(t2)["ops"]["listen"], "b:2")
        self.assertIn("# 듣는 곳", t2)                       # 주석은 남는다
        t3 = setup.set_key(t2, "ops", "trusted_proxies", '["1.2.3.4"]')
        self.assertEqual(tomllib.loads(t3)["ops"], {"listen": "b:2", "trusted_proxies": ["1.2.3.4"]})
        self.assertEqual(tomllib.loads(t3)["host"], {"disks": ["/"]})
        t4 = setup.set_key(t3, "accounts", "web_requests", "true")      # 없는 표는 끝에 만든다
        self.assertIs(tomllib.loads(t4)["accounts"]["web_requests"], True)

    def test_stack_file(self):
        os.makedirs(c.STACKS_D)
        with open(f"{c.STACKS_D}/blog.toml", "w") as f:
            f.write('repo = "me/blog"\ndeploy_dir = "/srv/blog"\nrollback = true\n[allow]\nbinds = ["/srv/data"]\n')
        st = c.load_config()["stacks"]["blog"]
        self.assertEqual((st["branch"], st["rollback"], st["allow"]), ("main", True, {"binds": ["/srv/data"]}))
        self.assertNotIn("managed", st)                      # 서버에서 적은 것: 허락 목록과 옵션이 살아 있다
        with open(f"{c.STACKS_D}/blog.toml", "a") as f:
            f.write('mode = "enforce"\n')                    # [allow] 아래에 적힌 스택 항목
        with self.assertRaises(ValueError):
            c.load_config()
        with open(f"{c.STACKS_D}/blog.toml", "w") as f:
            f.write('[stacks.blog]\nrepo = "me/blog"\n')     # projects.toml 의 머리글을 그대로 옮긴 경우
        with self.assertRaises(ValueError) as e:
            c.load_config()
        self.assertIn("[stacks]", str(e.exception))
        os.unlink(f"{c.STACKS_D}/blog.toml")
        with open(f"{c.STACKS_D}/old.toml", "w") as f:
            f.write('repo = "me/old"\n')                     # 양쪽에 같은 이름
        with self.assertRaises(ValueError):
            c.load_config()

    def test_add_and_remove_stack(self):
        out = setup.add_stack(["blog", "me/blog", "--url", "https://blog.example.com", "--ci", "ci.yml"])
        dd = f"{self.d}/root/blog"
        st = c.load_config()["stacks"]["blog"]
        self.assertEqual((st["repo"], st["branch"], st["deploy_dir"], st["mode"], st["template"], st["require"],
                          st["url"], st["ci_workflow"]),
                         ("me/blog", "main", dd, "observe", "compose", [".env"], "https://blog.example.com", "ci.yml"))
        self.assertEqual(os.stat(f"{dd}/.env").st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(dd).st_mode & 0o777, 0o755)
        self.assertTrue(os.path.exists(f"{c.ETC}/watch/me__blog_ed25519"))
        self.assertIn("ssh-ed25519 ", out)
        self.assertIn("settings/keys/new", out)
        self.assertTrue(deploy.fresh_dir(st))                # .env 만 있는 폴더: 서명한 첫 커밋을 바로 배포할 수 있다
        open(f"{dd}/app.py", "w").close()
        self.assertFalse(deploy.fresh_dir(st))
        for bad in (["blog", "me/other"], ["b2", "me/blog"], ["b3", "me/x", "--dir", dd], ["Bad", "me/x"],
                    ["b4", "me/x", "--dir", "/etc"], ["b5", "nope"]):
            with self.assertRaises(ValueError, msg=bad):
                setup.add_stack(bad)
        setup.add_stack(["blog-dev", "me/blog", "--branch", "dev", "--enforce"])     # 같은 저장소의 다른 브랜치
        self.assertEqual(c.load_config()["stacks"]["blog-dev"]["mode"], "enforce")
        setup.remove_stack(["blog"])
        self.assertNotIn("blog", c.load_config()["stacks"])
        self.assertTrue(os.path.exists(f"{c.STACKS_D}/blog.toml.off"))
        self.assertTrue(os.path.isdir(dd))                   # 폴더는 그대로
        with self.assertRaises(ValueError):
            setup.remove_stack(["old"])                      # projects.toml 의 것은 그 파일에서 지운다

    def test_add_stack_needs_user(self):
        with open(f"{self.d}/etc/projects.toml", "a") as f:
            pass
        t = open(f"{self.d}/etc/projects.toml").read().replace(f'deploy_user = "{ME}"', 'deploy_user = "no-such-user-x"')
        open(f"{self.d}/etc/projects.toml", "w").write(t)
        with self.assertRaises(ValueError) as e:
            setup.add_stack(["blog", "me/blog"])
        self.assertIn("signet init", str(e.exception))
        self.assertFalse(os.path.exists(f"{self.d}/root/blog"))

    def test_env_names_and_suggest(self):
        self.assertEqual(setup.env_names("A=1\n# B=2\nexport C = 3\n D=\nnot a var\n"), {"A", "C", "D"})
        found = ["web: cap_add NET_BIND_SERVICE — 허락하려면 allow.cap_add",
                 "db: 호스트 경로 /srv/x (→ /data) — 허락하려면 allow.binds",
                 "web: 빌드 context 가 배포 폴더 밖 (/x)"]
        need = policy.suggest(found, {"binds": ["/srv/old"], "cap_add": []})
        self.assertEqual(need, {"binds": ["/srv/old", "/srv/x"], "cap_add": ["NET_BIND_SERVICE"]})
        self.assertEqual(tomllib.loads(setup.toml_allow(need))["allow"], need)
        # 실제 검사 결과에서 뽑은 제안을 넣으면 통과한다
        conf = {"services": {"web": {"cap_add": ["NET_ADMIN"], "privileged": True, "network_mode": "host",
                                     "volumes": [{"type": "bind", "source": "/srv/y", "target": "/d"}]}}}
        empty = policy.read_allow({})
        got = policy.violations(conf, "/srv/app", empty)
        self.assertEqual(len(got), 4)
        self.assertEqual(policy.violations(conf, "/srv/app", policy.read_allow({"allow": policy.suggest(got)})), [])


if __name__ == "__main__":
    unittest.main()
