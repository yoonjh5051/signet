"""setup-edge 시험: 서버 상태별 판단과 만들어 내는 설정. docker 는 부르지 않는다."""
import os
import sys
import tomllib
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import edge, setup_edge as se  # noqa: E402

CLEAN = {"docker": True, "compose": True, "containers": [], "host_caddy": None, "host_caddy_running": False,
         "ports": {80: [], 443: []}, "edge": None, "ours": False}


class SetupEdgeTest(unittest.TestCase):
    def stop(self, **over):
        with self.assertRaises(se.Stop) as cm:
            se.decide(dict(CLEAN, **over), "example.com", 80, 443)
        return str(cm.exception)

    def test_decide(self):
        self.assertEqual(se.decide(dict(CLEAN), "example.com", 80, 443), [])
        self.assertIn("docker 를 먼저 설치", self.stop(docker=False))
        self.assertIn("compose 플러그인", self.stop(compose=False))
        self.assertIn("이미 설정돼", self.stop(edge={"domain": "example.com"}))
        # 이미 웹 서버로 쓰는 Caddy 컨테이너: 새로 띄우지 않고 연결 방법을 알려 준다
        msg = self.stop(containers=[{"name": "my-caddy", "image": "caddy:2", "running": True, "public": True}],
                        ports={80: ["docker-proxy"], 443: ["docker-proxy"]})
        for part in ("my-caddy", "admin unix//config/admin.sock", "import sites/*.caddy", "[edge]", 'domain    = "example.com"'):
            self.assertIn(part, msg)
        # 바깥에 열지 않은 Caddy 컨테이너(다른 용도)는 걸림돌이 아니다
        self.assertEqual(se.decide(dict(CLEAN, containers=[{"name": "x", "image": "caddy:2", "running": True,
                                                            "public": False}]), "example.com", 80, 443), [])
        # 서버에 직접 설치한 Caddy
        self.assertIn("systemctl disable --now caddy",
                      self.stop(host_caddy="/usr/bin/caddy", host_caddy_running=True, ports={80: ["caddy"], 443: ["caddy"]}))
        notes = se.decide(dict(CLEAN, host_caddy="/usr/bin/caddy"), "example.com", 80, 443)
        self.assertTrue(len(notes) == 1 and "그대로 둡니다" in notes[0])
        # 다른 웹 서버가 포트를 쓰고 있다
        msg = self.stop(ports={80: ["nginx"], 443: []})
        self.assertTrue("nginx" in msg and "80번 포트" in msg)

    def test_generated_config(self):
        text = se.edge_toml("example.com", "signet.example.com", 443)
        e = edge.settings(tomllib.loads(text))
        self.assertTrue(e)
        self.assertEqual((e["domain"], e["network"], e["reserved"]), ("example.com", se.NAME, ["signet", "www"]))
        self.assertEqual(e["check_urls"], ["https://signet.example.com/ops/v1/status"])
        self.assertIn("unix//config/admin.sock", e["reload"])
        self.assertIn(":8443/", tomllib.loads(se.edge_toml("example.com", "ops.other.net", 8443))["edge"]["check_urls"][0])
        self.assertEqual(tomllib.loads(se.edge_toml("example.com", "ops.other.net", 443))["edge"]["reserved"], ["www"])
        cf = se.caddyfile("example.com", "signet.example.com", "172.30.0.1:3300", "me@example.com", False)
        for part in ("admin unix//config/admin.sock", "email me@example.com", "signet.example.com {",
                     "reverse_proxy 172.30.0.1:3300", "import sites/*.caddy"):
            self.assertIn(part, cf)
        self.assertNotIn("local_certs", cf)
        self.assertIn("local_certs", se.caddyfile("example.com", "signet.example.com", "x:1", None, True))
        y = se.compose_yaml(80, 443)
        self.assertTrue('"80:80"' in y and '"443:443/udp"' in y and f"{se.SITES}:/etc/caddy/sites:ro" in y)

    def test_set_listen(self):
        cases = ['mode = "observe"\n\n[ops]\nlisten = "127.0.0.1:3300"   # 주석\n\n[host]\ndisks = ["/"]\n',
                 'mode = "observe"\n\n[ops]\n\n[host]\ndisks = ["/"]\n',
                 'mode = "observe"\n\n[host]\ndisks = ["/"]\nlisten = "x"\n',
                 '[stacks.a]\nrepo = "o/r"\n[ops]\nlisten="0.0.0.0:1"']
        for text in cases:
            got = tomllib.loads(se.set_listen(text, "172.30.0.1:3300"))
            self.assertEqual(got["ops"]["listen"], "172.30.0.1:3300", text)
            want = tomllib.loads(text)
            want.setdefault("ops", {})["listen"] = "172.30.0.1:3300"
            self.assertEqual(got, want, text)                       # 다른 값은 그대로

    def test_firewall_help(self):
        real = se.run
        try:
            se.run = lambda cmd, timeout=0: (0, "Status: active\n", "") if cmd[0] == "ufw" else (1, "", "")
            kind, cmd = se.firewall_help("172.30.0.0/16", "172.30.0.1", "3300")
            self.assertEqual(kind, "ufw")
            self.assertIn("from 172.30.0.0/16 to 172.30.0.1 port 3300", cmd)
            se.run = lambda cmd, timeout=0: (0, "Status: inactive\n", "") if cmd[0] == "ufw" else (0, "", "")
            self.assertEqual(se.firewall_help("172.30.0.0/16", "172.30.0.1", "3300")[0], "firewalld")
            se.run = lambda cmd, timeout=0: (1, "", "")
            self.assertIsNone(se.firewall_help("172.30.0.0/16", "172.30.0.1", "3300"))
        finally:
            se.run = real


if __name__ == "__main__":
    unittest.main()
