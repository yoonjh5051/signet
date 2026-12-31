"""서버 준비·스택 관리 명령 테스트: 설정 고치기, 스택별 파일, add-stack/remove-stack, 허용 목록 제안."""
import json
import os
import pwd
import re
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

    def test_set_key_over_many_lines(self):
        """여러 줄에 걸친 값도 통째로 바꾼다. 배열 안의 줄을 표 헤더로 보지 않는다."""
        t = ('[ops]  # API 서버\nnets = [\n  ["a"],   # 하나\n]\ntrusted_proxies = [\n  "172.20.0.5",   # 프록시\n  "172.20.0.6",\n]\n'
             'listen = "a:1"\n\n[host]\ndisks = ["/"]\n')
        out = setup.set_key(t, "ops", "trusted_proxies", '["1.2.3.4"]')
        self.assertEqual(tomllib.loads(out), {"ops": {"nets": [["a"]], "trusted_proxies": ["1.2.3.4"], "listen": "a:1"},
                                              "host": {"disks": ["/"]}})
        self.assertIn("# API 서버", out)
        self.assertEqual(tomllib.loads(setup.set_key(t, "ops", "listen", '"b:2"'))["ops"]["listen"], "b:2")

    def test_listen_is_ipv4_only(self):
        """API 서버는 IPv4 로만 듣는다. IPv6 주소를 적으면 서비스가 뜨지 못하므로 받지 않는다."""
        for ok in ("127.0.0.1:3300", "172.20.0.1:65535"):
            self.assertTrue(setup.valid_listen(ok), ok)
        for bad in ("[::1]:3300", "::1:3300", "127.0.0.1", "127.0.0.1:0", "127.0.0.1:65536", "1.2.3:80", ":3300", "127.0.0.1:"):
            self.assertFalse(setup.valid_listen(bad), bad)
        before = open(f"{self.d}/etc/projects.toml").read()
        for argv in (["--proxy", "host", "--listen", "[::1]:3300"], ["--proxy", "container", "--proxy-ip", "fd00::5"]):
            with self.assertRaises(setup.Fail):
                setup.init(argv)
        self.assertEqual(open(f"{self.d}/etc/projects.toml").read(), before)

    def test_stack_file(self):
        os.makedirs(c.STACKS_D)
        with open(f"{c.STACKS_D}/blog.toml", "w") as f:
            f.write('repo = "me/blog"\ndeploy_dir = "/srv/blog"\nrollback = true\n[allow]\nbinds = ["/srv/data"]\n')
        st = c.load_config()["stacks"]["blog"]
        self.assertEqual((st["branch"], st["rollback"], st["allow"]), ("main", True, {"binds": ["/srv/data"]}))
        self.assertNotIn("managed", st)                      # 서버에서 적은 것: 허용 목록과 옵션이 살아 있다
        with open(f"{c.STACKS_D}/blog.toml", "a") as f:
            f.write('mode = "enforce"\n')                    # [allow] 아래에 적힌 스택 항목
        with self.assertRaises(ValueError):
            c.load_config()
        with open(f"{c.STACKS_D}/blog.toml", "w") as f:
            f.write('[stacks.blog]\nrepo = "me/blog"\n')     # projects.toml 의 헤더를 그대로 옮긴 경우
        with self.assertRaises(ValueError) as e:
            c.load_config()
        self.assertIn("[stacks]", str(e.exception))
        os.unlink(f"{c.STACKS_D}/blog.toml")
        with open(f"{c.STACKS_D}/old.toml", "w") as f:
            f.write('repo = "me/old"\n')                     # 양쪽에 같은 이름
        with self.assertRaises(ValueError):
            c.load_config()

    def test_stack_host(self):
        """host 를 적은 스택은 그 호스트에서 읽는다. 적지 않으면 전처럼 GitHub 이다."""
        os.makedirs(c.STACKS_D)

        def load(extra, name="blog", repo="me/blog"):
            with open(f"{c.STACKS_D}/{name}.toml", "w") as f:
                f.write(f'repo = "{repo}"\ndeploy_dir = "/srv/{name}"\n{extra}')
            return c.load_config()["stacks"][name]

        self.assertEqual(c.git_url(load("")), "git@github.com:me/blog.git")
        self.assertEqual(c.git_url(c.load_config()["stacks"]["old"]), "git@github.com:me/old.git")
        st = load('host = "github.com"\n')
        self.assertNotIn("host", st)
        self.assertEqual(c.git_url(load('host = "git.example.com"\n')), "git@git.example.com:me/blog.git")
        self.assertEqual(c.git_url(load('host = "git.example.com:2222"\n')), "ssh://git@git.example.com:2222/me/blog.git")
        self.assertEqual(c.git_url(load('host = "10.0.0.5"\n')), "git@10.0.0.5:me/blog.git")
        # 주소에 그대로 들어가는 값이다. 호스트 이름과 포트 말고는 받지 않는다(ssh 옵션으로 읽힐 값 포함)
        for bad in ('"-oProxyCommand=x"', '"git.example.com/x"', '"a b"', '"GIT.example.com"', '"git.example.com:0"',
                    '"git.example.com:70000"', '"git.example.com:22:22"', '"user@git.example.com"', '""', "5",
                    '".example.com"', '"ex..com"'):
            with self.assertRaises(ValueError, msg=bad):
                load(f"host = {bad}\n")
        with self.assertRaises(ValueError) as e:             # CI 기다리기는 GitHub 저장소에서만 된다
            load('host = "git.example.com"\nci_workflow = "ci.yml"\n')
        self.assertIn("ci_workflow", str(e.exception))
        # 같은 이름의 저장소를 두 호스트에서 읽지 못한다(보관소와 배포 키가 저장소 이름으로 나뉜다)
        load('host = "git.example.com"\n')
        with self.assertRaises(ValueError):
            load('branch = "dev"\n', name="blog2", repo="Me/Blog")
        self.assertEqual(c.stack_host(load('branch = "dev"\nhost = "git.example.com"\n', name="blog2")), "git.example.com")
        # 앱에서 추가한 스택은 host 를 정하지 못한다
        with open(f"{c.STACKS_D}/app.json", "w") as f:
            json.dump({"repo": "me/app", "branch": "main", "deploy_dir": "/srv/app", "host": "evil.example.com"}, f)
        st = c.load_config()["stacks"]["app"]
        self.assertNotIn("host", st)
        self.assertEqual(c.git_url(st), "git@github.com:me/app.git")

    def test_proxy_help_lists_every_post_path(self):
        """프록시에서 경로를 골라 넘기는 사람이 이 안내만 보고 적는다. API 서버가 받는 POST 경로가 빠지면 그 기능이 막힌다."""
        text = setup.proxy_help("127.0.0.1:3300", None)
        for p in c.OPS_POST:
            want = "/ops/v1/manage/*" if p.startswith("/manage/") else "/ops/v1" + p
            self.assertRegex(text, re.escape(want) + r"(?![\w/-])", p)

    def test_add_stack_on_other_host(self):
        out = setup.add_stack(["wiki", "me/wiki", "--host", "git.example.com:2222"])
        st = c.load_config()["stacks"]["wiki"]
        self.assertEqual((st["host"], c.git_url(st)), ("git.example.com:2222", "ssh://git@git.example.com:2222/me/wiki.git"))
        self.assertIn("ssh-keyscan -p 2222 git.example.com", out)
        self.assertNotIn("github.com", out)
        for argv in (["w2", "me/w2", "--host", "git.example.com", "--ci", "ci.yml"],       # CI 는 GitHub 에서만
                     ["w3", "me/w3", "--host", "git.example.com/x"],
                     ["w4", "me/wiki", "--branch", "dev"]):                                # 같은 저장소를 GitHub 에서
            with self.assertRaises(setup.Fail, msg=argv):
                setup.add_stack(argv)
        self.assertNotIn("host", c.load_config()["stacks"].get("old", {}))
        out = setup.add_stack(["w5", "me/w5", "--host", "github.com"])                     # GitHub 를 적은 것은 적지 않은 것과 같다
        self.assertIn("https://github.com/me/w5/settings/keys/new", out)
        self.assertNotIn("host", c.load_config()["stacks"]["w5"])

    def test_add_and_remove_stack(self):
        with self.assertRaisesRegex(setup.Fail, "https://"):          # 화면에 나가지 않을 주소는 받지 않는다
            setup.add_stack(["blog", "me/blog", "--url", "http://blog.example.com"])
        out = setup.add_stack(["blog", "me/blog", "--url", "https://blog.example.com", "--ci", "ci.yml"])
        dd = f"{self.d}/root/blog"
        st = c.load_config()["stacks"]["blog"]
        self.assertEqual((st["repo"], st["branch"], st["deploy_dir"], st["mode"], st["template"], st["require"],
                          st["url"], st["ci_workflow"]),
                         ("me/blog", "main", dd, "observe", "compose", [".env"], "https://blog.example.com", "ci.yml"))
        self.assertEqual(os.stat(f"{dd}/.env").st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(dd).st_mode & 0o777, 0o755)
        if os.name != "nt":                                  # umask 가 077 이어도 감시 프로세스(signet 계정)이 읽을 수 있어야 한다
            old = os.umask(0o077)
            try:
                setup.add_stack(["tight", "me/tight"])
            finally:
                os.umask(old)
            self.assertEqual(os.stat(f"{c.STACKS_D}/tight.toml").st_mode & 0o777, 0o644)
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

    def test_remove_stack_can_clean_up(self):
        """서버 명령으로 뺄 때도 컨테이너를 내리거나 폴더까지 지우게 맡길 수 있다. 이미 뺀 스택은 정리만 따로 맡긴다."""
        from signet import stacks
        for bad in (["blog", "--force"], ["blog", "--down", "--purge"], ["--down"], []):
            with self.assertRaises(setup.Fail):
                setup.remove_stack(bad)
        os.makedirs(c.STACKS_D, exist_ok=True)
        with open(f"{c.STACKS_D}/blog.toml", "w") as f:
            f.write(f'repo = "me/blog"\ndeploy_dir = "{self.d}/srv/blog"\n')
        self.assertIn("컨테이너를 내립니다", setup.remove_stack(["blog", "--down"]))
        t = c.read_json(stacks.teardown_path("blog"))
        self.assertEqual((t["cleanup"], t["deploy_dir"], t["by"]), ("containers", f"{self.d}/srv/blog", "서버 명령"))
        os.unlink(stacks.teardown_path("blog"))
        with self.assertRaises(setup.Fail):                 # 이미 뺐다: 무엇을 할지 적어야 한다
            setup.remove_stack(["blog"])
        self.assertIn("정리를 맡겼습니다", setup.remove_stack(["blog", "--purge"]))
        self.assertEqual(c.read_json(stacks.teardown_path("blog"))["cleanup"], "all")
        with self.assertRaises(setup.Fail):
            setup.remove_stack(["nope", "--purge"])

    def test_add_stack_over_stale_removed_mark(self):
        """설정에서 지운 스택의 제외 표시가 남아 있으면, "더했다"고 하면서 감시하지 않았다."""
        os.makedirs(c.STACKS_D)
        open(f"{c.STACKS_D}/blog.removed", "w").close()
        setup.add_stack(["blog", "me/blog"])
        self.assertIn("blog", c.load_config()["stacks"])
        open(f"{c.STACKS_D}/blog.removed", "w").close()      # 설정 파일이 남아 있으면(앱에서 제외) 실패하고, 제외도 풀리지 않는다
        with self.assertRaises((ValueError, OSError)):
            setup.add_stack(["blog", "me/blog"])
        self.assertNotIn("blog", c.load_config()["stacks"])

    def test_add_stack_needs_user(self):
        with open(f"{self.d}/etc/projects.toml", "a") as f:
            pass
        t = open(f"{self.d}/etc/projects.toml").read().replace(f'deploy_user = "{ME}"', 'deploy_user = "no-such-user-x"')
        open(f"{self.d}/etc/projects.toml", "w").write(t)
        with self.assertRaises(ValueError) as e:
            setup.add_stack(["blog", "me/blog"])
        self.assertIn("signet init", str(e.exception))
        self.assertFalse(os.path.exists(f"{self.d}/root/blog"))

    def test_check_tells_what_is_missing_from_dotenv(self):
        """예시에서 # 으로 꺼 둔 이름도 보이고, compose 가 쓰는데 없는 이름은 문제로 센다."""
        setup.add_stack(["blog", "me/blog"])
        dd = f"{self.d}/root/blog"
        for o, k in ((deploy, "compose_config"), (deploy, "held_writes")):
            self.addCleanup(setattr, o, k, getattr(o, k))
        unset = {}
        deploy.compose_config = lambda name, st: ({"services": {}, deploy.ENV_RAW: b"PW=a$bc\n", **unset}, None)
        deploy.held_writes = lambda name, st: []

        def put(fn, text):
            with open(f"{dd}/{fn}", "w", encoding="utf-8") as f:
                f.write(text)

        def lines():
            out, bad = setup.check(["blog"])
            return [ln.strip() for ln in out.splitlines() if ".env" in ln], bad
        put("compose.yaml", "services: {}\n")
        put(".env.example", "# 마스터 키\n# MASTER_KEY=\n# KEY_API=\n")
        got, base = lines()
        self.assertEqual(len(got), 1)                       # 켜 둔 이름이 없으면 "확인" 이라고 하지 않는다
        self.assertRegex(got[0], r"^참고 .*KEY_API, MASTER_KEY")
        put(".env", "MASTER_KEY=x\nKEY_API=y\n")
        self.assertEqual(lines(), ([], base))
        put(".env.example", "DB_PASSWORD=\nPORT=80\nHOST=\n")
        put(".env", "PORT=\n")
        unset[deploy.UNSET] = ["DB_PASSWORD", "bc"]
        got, bad = lines()
        self.assertEqual(bad, base + 1)
        self.assertRegex(got[0], r"^문제 .*없는 이름: DB_PASSWORD\. ")
        self.assertRegex(got[1], r"^참고 .*\$bc .*작은따옴표")
        self.assertRegex(got[2], r"^참고 .*없는 이름: HOST$")  # 문제로 센 이름은 반복하지 않는다
        self.assertRegex(got[3], r"^참고 .*비어 있는 이름: PORT$")
        self.assertEqual(len(got), 4)
        unset.clear()
        put(".env", "DB_PASSWORD=a\nPORT=1\nHOST=h\n")
        got, bad = lines()
        self.assertEqual((len(got), bad), (1, base))
        self.assertRegex(got[0], r"^확인 ")

    def test_env_names_and_suggest(self):
        self.assertEqual(setup.env_names("A=1\n# B=2\nexport C = 3\n D=\nnot a var\n"), {"A", "C", "D"})
        self.assertEqual(setup.env_off("# 값을 적는다: a=1\n# B=2\n  #C =\n#export D=1\nE=1\n# E=2\n# lower=1\n"), {"B", "C", "D"})
        self.assertEqual(setup.env_blank("A=\nB=1\nC=''\nD=\"\" # 설명\nE= # 설명\nF=#1\n# G=\nH=\nH=2\nI=2\nI=\n"), {"A", "C", "D", "E", "I"})
        found = ["web: cap_add NET_BIND_SERVICE — 허용하려면 allow.cap_add",
                 "db: 호스트 경로 /srv/x (→ /data) — 허용하려면 allow.binds",
                 "web: 빌드 context 가 배포 폴더 밖 (/x)"]
        need = policy.suggest(found, {"binds": ["/srv/old"], "cap_add": []})
        self.assertEqual(need, {"binds": ["/srv/old", "/srv/x"], "cap_add": ["NET_BIND_SERVICE"]})
        self.assertEqual(set(policy.ALLOW), c.ALLOW_KEYS)
        self.assertEqual(set(setup.ALLOW_HELP) | set(setup.ALLOW_FORM), c.ALLOW_KEYS)
        # 실제 검사 결과에서 뽑은 제안을 넣으면 통과한다
        conf = {"services": {"web": {"cap_add": ["NET_ADMIN"], "privileged": True, "network_mode": "host",
                                     "volumes": [{"type": "bind", "source": "/srv/y", "target": "/d"}]}}}
        empty = policy.read_allow({})
        got = policy.violations(conf, "/srv/app", empty)
        self.assertEqual(len(got), 4)
        self.assertEqual(policy.violations(conf, "/srv/app", policy.read_allow({"allow": policy.suggest(got)})), [])

    def test_check_shows_the_fix_and_the_command(self):
        self.addCleanup(setattr, setup, "used_ports", setup.used_ports)
        setup.used_ports = lambda projects: {8080}
        conf = {"name": "shop", "services": {
            "web": {"ports": [{"target": 80, "published": "8080"}], "volumes": [{"type": "bind", "source": "/srv/y", "target": "/d"}]},
            "etc": {"ports": [{"target": 1, "published": "3001", "host_ip": "127.0.0.1"}]}}}
        allow = policy.read_allow({"allow": {"binds": ["/srv/old"]}})
        out = setup.check_policy("shop", {}, conf, policy.violations(conf, "/srv/shop", allow), allow)
        self.assertEqual(out[0].strip(), "web: 모든 주소에 여는 포트 8080")
        self.assertIn('"127.0.0.1:3002:80"', out[1])          # 8080 은 다른 것이, 3001 은 이 compose 가 쓴다
        self.assertEqual([ln.strip() for ln in out[-2:]], ["sudo signet allow shop binds /srv/y", "sudo signet allow shop ports 8080"])

    def test_used_ports(self):
        self.addCleanup(setattr, c, "run", c.run)
        c.run = lambda *a, **k: (0, "shop\t0.0.0.0:8080->80/tcp, [::]:8080->80/tcp\nother\t127.0.0.1:7001-7003->1-3/tcp, 9/tcp\n", "")
        got = setup.used_ports({"shop"})
        self.assertTrue({7001, 7002, 7003} <= got)
        self.assertNotIn(8080, got)

    def test_own_ports_are_offered_again(self):
        """새 커밋은 임시 폴더에서 봐서 프로젝트 이름이 다르다. 그래도 이 스택이 지금 쓰는 포트는 비어 있는 것으로 본다."""
        self.addCleanup(setattr, c, "run", c.run)
        c.run = lambda *a, **k: (0, "my-app\t127.0.0.1:47001->8080/tcp\nother\t127.0.0.1:47002->1/tcp\n", "")
        conf = {"name": "zcheck-1-app", "services": {"web": {"ports": [{"target": 8080, "published": "47001", "protocol": "tcp"}]}}}
        allow = policy.read_allow({})
        found = policy.violations(conf, "/srv/My-App", allow)
        text = "\n".join(setup.check_policy("app", {"deploy_dir": "/srv/My-App/"}, conf, found, allow))
        self.assertIn('"47001:8080" → "127.0.0.1:47001:8080"', text)
        self.addCleanup(setattr, deploy, "checked_project", deploy.checked_project)
        deploy.checked_project = lambda name: "other"            # 배포할 때 쓴 이름이 있으면 폴더 이름보다 그것이 맞다
        self.assertEqual(setup.own_projects("app", {"deploy_dir": "/srv/My-App"}, conf), {"zcheck-1-app", "other"})

    def test_allow_command(self):
        """허용 목록을 명령으로 고친다: 스택 파일, projects.toml, 앱에서 추가한 스택."""
        def allowed(name):
            return {k: v for k, v in policy.read_allow(c.load_config()["stacks"][name]).items() if v}
        setup.add_stack(["blog", "me/blog"])
        self.assertIn("없습니다", setup.allow_cmd(["blog"]))
        self.assertIn("signet check blog", setup.allow_cmd(["blog", "networks", "proxy"]))
        setup.allow_cmd(["blog", "networks", "proxy", "edge"])
        setup.allow_cmd(["blog", "ports", "80", "443"])
        self.assertEqual(allowed("blog"), {"networks": ["proxy", "edge"], "ports": ["80", "443"]})
        self.assertIn("바뀐 것이 없습니다", setup.allow_cmd(["blog", "networks", "edge"]))
        self.assertIn("목록에 없던 값: x", setup.allow_cmd(["blog", "networks", "proxy", "x", "--remove"]))
        self.assertEqual(allowed("blog")["networks"], ["edge"])
        self.assertIn("networks: edge", setup.allow_cmd(["blog"]))
        self.assertIn("주의", setup.allow_cmd(["blog", "privileged", "web"]))
        with open(f"{c.STACKS_D}/blog.toml", encoding="utf-8") as f:
            self.assertIn("# rollback = true", f.read())       # 주석은 남는다
        # projects.toml 의 스택: 다른 스택과 표는 그대로다
        before = c.load_config()
        setup.allow_cmd(["old", "binds", "/srv/old data"])
        after = c.load_config()
        self.assertEqual(after["stacks"]["old"].pop("allow"), {"binds": ["/srv/old data"]})
        self.assertEqual(after, before)
        for bad in (["blog", "networks"], ["nope", "networks", "x"], ["blog", "nets", "x"], ["blog", "ports", "0"], ["blog", "ports", "70000"],
                    ["blog", "binds", "data"], ["blog", "binds", "/srv/../etc"], ["blog", "devices", "/etc"], ["blog", "networks", "a b"],
                    ["blog", "networks", 'x"]\n[ops'], ["blog", "--remove"], [], ["blog", "--x", "a", "b"]):
            with self.assertRaises(setup.Fail, msg=bad):
                setup.allow_cmd(bad)
        # 줄 단위로 고칠 수 없는 모양이면 파일을 건드리지 않는다
        with open(f"{c.STACKS_D}/one.toml", "w") as f:
            f.write('repo = "me/one"\nallow = {networks = ["a"]}\n')
        with self.assertRaisesRegex(setup.Fail, "직접 고쳐"):
            setup.allow_cmd(["one", "networks", "b"])
        self.assertEqual(allowed("one"), {"networks": ["a"]})

    def test_allow_for_a_stack_added_in_the_app(self):
        """앱이 만든 정의에 든 allow 는 읽지 않는다. 서버에서 허용한 것만, 그 저장소에만 쓴다."""
        os.makedirs(c.STACKS_D)
        path = f"{c.STACKS_D}/app.json"

        def put(repo):
            with open(path, "w") as f:
                json.dump({"repo": repo, "branch": "main", "deploy_dir": "/srv/app", "allow": {"host": ["web"]}}, f)
        put("me/app")
        self.assertNotIn("allow", c.load_config()["stacks"]["app"])
        self.assertIn("app.allow", setup.allow_cmd(["app", "networks", "proxy"]))
        setup.allow_cmd(["app", "gpus", "ai"])
        self.assertEqual(c.load_config()["stacks"]["app"]["allow"], {"networks": ["proxy"], "gpus": ["ai"]})
        put("me/other")
        self.assertNotIn("allow", c.load_config()["stacks"]["app"])
        setup.allow_cmd(["app", "ports", "80"])
        self.assertEqual(c.load_config()["stacks"]["app"]["allow"], {"ports": ["80"]})

    def test_add_stack_with_a_proxy_network(self):
        with self.assertRaises(setup.Fail):
            setup.add_stack(["blog", "me/blog", "--proxy-network", "/x"])
        self.assertFalse(os.path.exists(f"{self.d}/root/blog"))
        self.addCleanup(setattr, c, "run", c.run)
        real, found = c.run, [1]
        c.run = lambda cmd, **k: (found[0], "", "") if cmd[0] == "docker" else real(cmd, **k)
        self.assertIn("찾지 못했습니다", setup.add_stack(["blog", "me/blog", "--proxy-network", "edge-net"]))
        self.assertEqual(c.load_config()["stacks"]["blog"]["allow"], {"networks": ["edge-net"]})
        found[0] = 0
        self.assertNotIn("찾지 못했습니다", setup.add_stack(["b2", "me/b2", "--proxy-network", "edge-net"]))

    def test_waking_units_are_not_rate_limited(self):
        """.path 가 깨우는 서비스가 systemd 의 시작 한도(10초에 5번)에 걸리면 .path 까지 멈춰 요청이 쌓이기만 한다."""
        d = os.path.join(os.path.dirname(__file__), "..", "systemd")
        woken = [fn[:-5] for fn in os.listdir(d) if fn.endswith(".path")]
        self.assertEqual(len(woken), 3)
        for u in woken:
            with open(f"{d}/{u}.service", encoding="utf-8") as f:
                head = f.read().split("[Service]")[0]
            self.assertIn("\nStartLimitIntervalSec=0\n", head, u)

    def test_units_only_name_paths_that_exist(self):
        """유닛이 반드시 있어야 하는 경로(앞에 - 없음)로 없앤 폴더를 적어 두면 프로세스가 뜨지 못한다."""
        root = os.path.join(os.path.dirname(__file__), "..")
        installer = "\n".join(ln for ln in open(os.path.join(root, "install.sh"), encoding="utf-8").read().splitlines()
                              if "install -d" in ln or "mkdir" in ln)       # 폴더를 만드는 줄만 본다
        for fn in os.listdir(os.path.join(root, "systemd")):
            text = open(os.path.join(root, "systemd", fn), encoding="utf-8").read()
            for line in text.splitlines():
                if line.startswith(("ReadWritePaths=", "ReadOnlyPaths=", "BindPaths=", "BindReadOnlyPaths=")):
                    for p in line.split("=", 1)[1].split():
                        p = p.split(":")[0]
                        if p.startswith("/var/lib/signet/"):
                            sub = p[len("/var/lib/signet/"):].split("/")[0]
                            self.assertRegex(installer, rf"\$VAR/{sub}(\s|/|$)", f"{fn}: {p} 를 install.sh 가 만들지 않는다")


if __name__ == "__main__":
    unittest.main()
