"""도메인 연결 시험: 설정 파일 읽기, 블록 적용·되돌림."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import common as c, edge  # noqa: E402


class L:
    def __init__(self): self.lines = []
    def w(self, s): self.lines.append(s)


class EdgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        os.makedirs(f"{d}/state"); os.makedirs(f"{d}/repo"); os.makedirs(f"{d}/sites")
        c.STATE, c.EVENTS = f"{d}/state", f"{d}/state/events.jsonl"
        self.e = {"domain": "example.com", "network": "edge-net", "sites_dir": f"{d}/sites",
                  "validate": ["true"], "reload": ["true"], "check_urls": ["https://a/", "https://b/"]}
        self.alive = {"https://a/": 200, "https://b/": 502}
        edge.probe = lambda url, resolve=None, insecure=True: self.alive.get(url, 0)
        self._sleep, edge.time.sleep = edge.time.sleep, lambda s: None

    def tearDown(self):
        edge.time.sleep = self._sleep
        self.tmp.cleanup()

    def conf(self, text):
        with open(f"{self.d}/repo/{edge.FILE}", "w") as f:
            f.write(text)

    def test_read(self):
        self.assertEqual(edge.read_project(f"{self.d}/repo")["hosts"], {})
        self.conf('[expose]\nsubdomain="app"\nservice="web"\nport=8000\n[check]\npath="/healthz"\n')
        pl = edge.plan("app", f"{self.d}/repo", self.e)
        self.assertEqual((pl["hosts"], pl["services"]["web"]["upstream"], pl["check"]),
                         ({"main": "app.example.com"}, "app-web:8000", ["https://app.example.com/healthz"]))
        self.assertIn("reverse_proxy app-web:8000", pl["content"])
        self.assertIsNone(edge.plan("app", f"{self.d}/repo", None))     # 엣지를 안 쓰는 서버

    def test_reject(self):
        for bad in ('[expose]\nsubdomain="a.b"\nservice="web"\nport=1\n',
                    '[expose]\nsubdomain="shop.example.com"\nservice="web"\nport=1\n',
                    '[expose]\nsubdomain="App"\nservice="web"\nport=1\n',
                    '[expose]\nsubdomain="a {\\n respond 200 }"\nservice="web"\nport=1\n',
                    '[expose]\nsubdomain="a"\nservice="web:1 evil"\nport=1\n',
                    '[expose]\nsubdomain="a"\nservice="web"\nport=70000\n',
                    '[expose]\nsubdomain="a"\nservice="web"\nport="80"\n',
                    '[expose]\nsubdomain="a"\nservice="web"\nport=1\n[check]\npath="/a b"\n',
                    '[expose]\nsubdomain="a"\nservice="web"\nport=1\n[edge]\nfile="x"\n',
                    '[edge]\nfile="../x"\n[services]\na=1\n[hosts]\napp="a"\n',
                    '[edge]\nfile="site.caddy"\n[hosts]\napp="a"\n',
                    '[edge]\nfile="site.caddy"\n[services]\na=1\n',
                    '[edge]\nfile="site.caddy"\n[services]\na=1\n[hosts]\napp="a.b.c"\n',
                    '[edge]\nfile="missing.caddy"\n[services]\na=1\n[hosts]\napp="a"\n',
                    'not toml ==='):
            self.conf(bad)
            with self.assertRaises(edge.ConfigError, msg=bad):
                edge.read_project(f"{self.d}/repo")

    DIRECT = ('[services]\napi=3000\nweb=8080\n[edge]\nfile="deploy/site.caddy"\n'
              '[branch.main.hosts]\napp="shop"\nmedia="media.shop"\n'
              '[branch.dev.hosts]\napp="shop-dev"\nmedia="media.shop-dev"\n'
              '[check]\nhost="app"\npath="/api/healthz"\n')
    BLOCK = ('# 주석\n{signet.host.app} {\n\timport secure_headers\n'
             '\t@admin {\n\t\tpath /admin/*\n\t\tremote_ip {signet.lan}\n\t}\n'
             '\thandle @admin {\n\t\treverse_proxy {signet.svc.api}\n\t}\n'
             '\t@brand path_regexp brand ^/[A-Za-z0-9]{1,31}$\n'
             '\thandle {\n\t\treverse_proxy {signet.svc.web}\n\t}\n'
             '\thandle_errors {\n\t\trespond "{signet.stack} 준비 중" 503\n\t}\n}\n\n'
             '{signet.host.media} {\n\treverse_proxy {signet.svc.api}\n}\n')

    def direct(self, block=None):
        self.conf(self.DIRECT)
        os.makedirs(f"{self.d}/repo/deploy", exist_ok=True)
        with open(f"{self.d}/repo/deploy/site.caddy", "w") as f:
            f.write(self.BLOCK if block is None else block)

    def test_direct_per_branch(self):
        self.direct()
        e = dict(self.e, lan="10.0.0.0/8")
        m = edge.plan("shop", f"{self.d}/repo", e, "main")
        d = edge.plan("shop-dev", f"{self.d}/repo", e, "dev")
        self.assertEqual(m["hosts"], {"app": "shop.example.com", "media": "media.shop.example.com"})
        self.assertEqual(d["hosts"]["app"], "shop-dev.example.com")
        self.assertIn("shop.example.com {", m["content"])
        self.assertIn("reverse_proxy shop-api:3000", m["content"])
        self.assertIn("reverse_proxy shop-dev-web:8080", d["content"])
        self.assertIn("remote_ip 10.0.0.0/8", m["content"])
        self.assertIn('"shop-dev 준비 중"', d["content"])
        self.assertIn("{1,31}", m["content"])
        self.assertEqual(m["check"], ["https://shop.example.com/api/healthz"])
        self.conf(self.DIRECT.replace('path="/api/healthz"', 'paths=["/a", "/b"]'))
        self.assertEqual(edge.plan("shop", f"{self.d}/repo", e, "main")["check"],
                         ["https://shop.example.com/a", "https://shop.example.com/b"])
        x = edge.plan("other", f"{self.d}/repo", e, "feature")      # 적지 않은 브랜치: 열지 않는다
        self.assertEqual((x["hosts"], x["content"], x["services"]), ({}, None, {}))
        with self.assertRaises(edge.ConfigError):                    # lan 값이 없는 서버
            edge.plan("shop", f"{self.d}/repo", self.e, "main")

    def test_direct_block_rules(self):
        ok = "{signet.host.app} {\n\t%s\n}\n"
        for bad in ("{\n\tadmin :2019\n}\n" + ok % "respond 200",                 # 전역 설정
                    "evil.example.com {\n\trespond 200\n}\n",                     # 이름을 직접 적음
                    "{signet.host.app}, evil.example.com {\n\trespond 200\n}\n",
                    "(snip) {\n\trespond 200\n}\n" + ok % "import snip",          # 조각 정의
                    ok % "file_server",
                    ok % "root * /data",
                    ok % "reverse_proxy 10.0.0.5:8080",                            # 자리 표시 밖의 대상
                    ok % "reverse_proxy {signet.svc.api} 10.0.0.1:3300",
                    ok % "reverse_proxy {signet.svc.nope}",                           # 없는 서비스
                    ok % "import /etc/caddy/geo/*.caddy",
                    ok % "respond <<EOF\n\tx\n\tEOF 200",
                    ok % "tls internal",
                    ok % "respond {signet.host.zzz}",
                    "{signet.host.app} {\n\trespond 200\n"):                        # 괄호
            self.direct(bad)
            with self.assertRaises(edge.ConfigError, msg=bad):
                edge.plan("shop", f"{self.d}/repo", dict(self.e, lan="x"), "main")

    def test_conflict(self):
        self.conf('[expose]\nsubdomain="app"\nservice="web"\nport=8000\n')
        c.write_json(edge.owners_path(), {"other": {"labels": ["app"]}})
        with self.assertRaises(edge.ConfigError):
            edge.plan("mine", f"{self.d}/repo", self.e)
        edge.plan("other", f"{self.d}/repo", self.e)
        c.write_json(edge.owners_path(), {})
        with self.assertRaises(edge.ConfigError):
            edge.plan("x", f"{self.d}/repo", dict(self.e, reserved=["app"]))
        c.write_json(edge.owners_path(), {"x": {"labels": ["app"]}})   # 기본 블록으로 이미 쓰던 이름
        edge.plan("x", f"{self.d}/repo", dict(self.e, reserved=["app"]))

    def test_deploy_steps(self):
        self.conf('[deploy]\nbefore=[{service="api", run="node dist/migrate.js --all", name="마이그레이션"}]\n'
                  'after=[{service="api", run=["sh","-c","echo \'a b\'; id"]}]\noptional=["mailer"]\nwait_timeout=60\n')
        dp = edge.read_project(f"{self.d}/repo")["deploy"]
        self.assertEqual(dp["before"][0]["argv"], ["node", "dist/migrate.js", "--all"])
        self.assertEqual((dp["optional"], dp["wait_timeout"]), (["mailer"], 60))
        tpl = os.path.join(os.path.dirname(__file__), "..", "templates", "compose.sh")
        body = edge.compose_script(tpl, dp)
        self.assertIn("step '배포 전: 마이그레이션' docker compose run --rm -T api node dist/migrate.js --all", body)
        self.assertIn("""docker compose exec -T api sh -c 'echo '"'"'a b'"'"'; id'""", body)
        self.assertLess(body.index("배포 전"), body.index('step "컨테이너 교체·확인"'))
        self.assertLess(body.index('step "컨테이너 교체·확인"'), body.index("배포 후"))
        import subprocess
        self.assertEqual(subprocess.run(["bash", "-n"], input=body, text=True).returncode, 0)
        self.conf('[deploy]\nbefore=[{service="api", run="m"}]\nafter=[{service="api", run="b"}]\noptional=["d"]\n'
                  '[branch.dev.deploy]\nafter=[]\n')
        main, dev = (edge.read_project(f"{self.d}/repo", b)["deploy"] for b in ("main", "dev"))
        self.assertEqual((len(main["after"]), len(dev["after"]), len(dev["before"]), dev["optional"]), (1, 0, 1, ["d"]))
        for bad in ('[deploy]\nbefore=[{service="a b", run="x"}]\n',
                    '[deploy]\nbefore=[{service="api", run=""}]\n',
                    '[deploy]\nbefore=[{service="api", run="x\\ny"}]\n',
                    '[deploy]\nbefore=[{service="api", run="--privileged x"}]\n',
                    '[deploy]\nafter=[{service="api", run="x", name="a\\nstep evil"}]\n',
                    '[deploy]\noptional=["a;b"]\n',
                    '[deploy]\nwait_timeout=5\n',
                    '[deploy]\nbefore="rm -rf /"\n'):
            self.conf(bad)
            with self.assertRaises(edge.ConfigError, msg=bad):
                edge.read_project(f"{self.d}/repo")

    def site(self, name="app"):
        try:
            with open(f"{self.d}/sites/{name}.caddy") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def test_apply_and_remove(self):
        self.conf('[expose]\nsubdomain="app"\nservice="web"\nport=8000\n')
        pl = edge.plan("app", f"{self.d}/repo", self.e)
        self.assertEqual(edge.apply_stack("app", pl, self.e, L()), (True, True, None))
        self.assertIn("app.example.com {", self.site())
        self.assertEqual(c.read_json(edge.owners_path())["app"]["labels"], ["app"])
        self.assertEqual(edge.apply_stack("app", pl, self.e, L()), (True, False, None))   # 그대로면 반영 없음
        os.unlink(f"{self.d}/repo/{edge.FILE}")
        pl = edge.plan("app", f"{self.d}/repo", self.e)
        self.assertEqual(edge.apply_stack("app", pl, self.e, L()), (True, True, None))
        self.assertIsNone(self.site())
        self.assertEqual(c.read_json(edge.owners_path()), {})

    def test_base_block(self):
        os.makedirs(f"{self.d}/base")
        with open(f"{self.d}/base/app.caddy", "w") as f:
            f.write("app.example.com {\n\trespond 200\n}\n")
        e = dict(self.e, base_dir=f"{self.d}/base")
        c.write_json(edge.owners_path(), {"app": {"labels": ["app"], "hosts": ["app.example.com"],
                     "base_labels": ["app"], "base_hosts": ["app.example.com"], "source": "base"}})
        none = edge.plan("app", f"{self.d}/repo", e)            # 저장소에 설정이 없다 → 기본 블록
        edge.apply_stack("app", none, e, L())
        self.assertIn("respond 200", self.site())
        self.conf('[expose]\nsubdomain="app"\nservice="web"\nport=8000\n')
        edge.apply_stack("app", edge.plan("app", f"{self.d}/repo", e), e, L())      # 설정이 생겼다 → 교체
        self.assertIn("reverse_proxy app-web:8000", self.site())
        self.assertEqual(c.read_json(edge.owners_path())["app"]["source"], "repo")
        edge.drop_stack("app", e, L())                          # 스택이 빠졌다 → 기본 블록으로
        self.assertIn("respond 200", self.site())
        self.assertEqual(c.read_json(edge.owners_path())["app"]["source"], "base")

    def test_others_unchanged(self):
        def conf(routes, **kw):
            return {"admin": kw.get("admin", {"listen": "unix//x"}), "logging": {"n": len(routes)},
                    "apps": {"http": {"servers": {"srv0": {"routes": routes, "logs": {"x": len(routes)}}}}}}
        a = {"match": [{"host": ["a.example.com"]}], "handle": [1]}
        b = {"match": [{"host": ["b.example.com"]}], "handle": [2]}
        b2 = {"match": [{"host": ["b.example.com"]}], "handle": [3]}
        mine = {"b.example.com"}
        self.assertEqual(edge.others(conf([a]), mine), edge.others(conf([a, b]), mine))
        self.assertEqual(edge.others(conf([b, a]), mine), edge.others(conf([a, b2]), mine))
        self.assertNotEqual(edge.others(conf([a]), mine), edge.others(conf([b]), mine))          # a 가 사라졌다
        self.assertNotEqual(edge.others(conf([a]), mine), edge.others(conf([a], admin={}), mine))  # 전역 설정
        x, y = conf([a]), conf([a, b])
        x["apps"]["http"]["servers"]["srv0"]["errors"] = {"routes": [a]}
        y["apps"]["http"]["servers"]["srv0"]["errors"] = {"routes": [a, b2]}
        self.assertEqual(edge.others(x, mine), edge.others(y, mine))                             # handle_errors
        both = {"match": [{"host": ["a.example.com", "b.example.com"]}], "handle": [9]}
        self.assertNotEqual(edge.others(conf([a]), mine), edge.others(conf([a, both]), mine))    # 남의 이름을 끼워 넣음

    def test_validate_fail_restores(self):
        edge.apply(self.e, "app", "old\n", L())
        e = dict(self.e, validate=["false"], reload=["sh", "-c", f"touch {self.d}/reloaded"])
        self.assertEqual(edge.apply(e, "app", "new\n", L()), (False, False, "엣지 설정 검증 실패"))
        self.assertEqual(self.site(), "old\n")
        self.assertFalse(os.path.exists(f"{self.d}/reloaded"))      # 검증에서 걸리면 재시작하지 않는다

    def test_dead_after_reload_rolls_back(self):
        edge.apply(self.e, "app", "old\n", L())
        # 새 내용이 들어가 있는 동안에는 a 가 죽는다고 치자
        edge.probe = lambda url, resolve=None, insecure=True: (
            0 if url == "https://a/" and self.site() == "new\n" else self.alive.get(url, 0))
        ok, changed, why = edge.apply(self.e, "app", "new\n", L(), wait=0)
        self.assertEqual((ok, changed), (False, True))
        self.assertIn("되돌림", why)
        self.assertEqual(self.site(), "old\n")

    def test_already_dead_site_does_not_block(self):
        # b 는 처음부터 죽어 있었다. 그것 때문에 되돌리지 않는다.
        self.assertEqual(edge.apply(self.e, "app", "x\n", L(), wait=0), (True, True, None))


if __name__ == "__main__":
    unittest.main()
