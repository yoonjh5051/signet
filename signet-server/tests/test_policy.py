"""정책 검사 테스트: compose 설정에서 호스트에 접근하는 것을 걸러 내는지."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import policy  # noqa: E402


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dd = os.path.realpath(self.tmp.name) + "/app"
        os.makedirs(f"{self.dd}/data")

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, services, allow=None, **top):
        return policy.violations({"services": services, **top}, self.dd, policy.read_allow({"allow": allow or {}}))

    def test_plain_stack_passes(self):
        self.assertEqual(self.check({
            "web": {"image": "nginx", "build": {"context": self.dd, "dockerfile": "Dockerfile"},
                    "network_mode": "service:db", "cap_drop": ["ALL"],
                    "security_opt": ["no-new-privileges:true"],
                    "volumes": [{"type": "bind", "source": f"{self.dd}/data", "target": "/data"},
                                {"type": "volume", "source": "pg", "target": "/var/lib/postgresql"},
                                {"type": "tmpfs", "target": "/tmp"}]},
            "db": {"image": "postgres"}}, volumes={"pg": {"name": "app_pg"}}), [])

    def test_host_reach_is_refused(self):
        cases = {
            "privileged": {"privileged": True},
            "network_mode": {"network_mode": "host"},
            "pid": {"pid": "host"},
            "ipc": {"ipc": "container:other"},
            "userns_mode": {"userns_mode": "host"},
            "cap_add": {"cap_add": ["SYS_ADMIN"]},
            "device": {"devices": [{"source": "/dev/sda", "target": "/dev/sda"}]},
            "security_opt": {"security_opt": ["seccomp=unconfined"]},
            "volumes_from": {"volumes_from": ["container:other"]},
            "docker.sock": {"volumes": [{"type": "bind", "source": "/var/run/docker.sock", "target": "/s"}]},
            "호스트 경로 /": {"volumes": [{"type": "bind", "source": "/", "target": "/host"}]},
            "빌드 context": {"build": {"context": "/etc"}},
            "build.privileged": {"build": {"context": self.dd, "privileged": True}},
        }
        for word, svc in cases.items():
            got = self.check({"x": svc})
            self.assertEqual(len(got), 1, (word, got))
            self.assertIn(word.split()[-1] if word.startswith("호스트") else word.split()[0], got[0])
        self.assertTrue(self.check({"x": {"volumes": [{"type": "bind", "source": f"{self.dd}/../other", "target": "/o"}]}}))
        self.assertEqual(policy.violations({}, self.dd, policy.read_allow({})), ["compose 설정을 읽을 수 없음"])

    def test_symlink_does_not_escape(self):
        """배포 폴더 안의 심볼릭 링크로 밖을 가리켜도 통과하지 못한다."""
        os.symlink("/etc", f"{self.dd}/data/out")
        got = self.check({"x": {"volumes": [{"type": "bind", "source": f"{self.dd}/data/out", "target": "/o"}]}})
        self.assertEqual(len(got), 1)

    def test_named_volume_and_secret_paths(self):
        got = self.check({"x": {"secrets": [{"source": "key"}]}},
                         volumes={"pg": {"driver_opts": {"type": "none", "o": "bind", "device": "/srv/db"}},
                                  "nfs": {"driver_opts": {"type": "nfs", "device": ":/export"}}},
                         secrets={"key": {"file": "/etc/shadow"}})
        self.assertEqual(len(got), 3, got)
        got = self.check({"x": {"secrets": [{"source": "key"}]}},
                         volumes={"pg": {"driver_opts": {"type": "none", "o": "bind", "device": "/srv/db/pg"}}},
                         secrets={"key": {"file": f"{self.dd}/secret.txt"}}, allow={"binds": ["/srv/db"]})
        self.assertEqual(got, [])

    def test_names_that_are_paths(self):
        """compose 는 볼륨을 "이름:컨테이너 경로" 로 넘긴다. 이름이 / 로 시작하면 docker 는 호스트 경로로 읽는다."""
        svc = {"x": {"volumes": [{"type": "volume", "source": "r", "target": "/host"}]}}
        for bad in ("/", "/etc", "..", "./x", "a:/etc", "a\n", "-x"):
            for vol in ({"external": True, "name": bad}, {"name": bad}):
                self.assertEqual(len(self.check(svc, volumes={"r": vol})), 1, vol)
        for ok in ("app_pg", "a.b-c", "0"):
            self.assertEqual(self.check(svc, volumes={"r": {"external": True, "name": ok}}), [])
        self.assertEqual(self.check(svc, volumes={"r": None}), [])
        self.assertEqual(len(self.check({"x": {"volumes": [{"type": "volume", "source": "/etc", "target": "/h"}]}})), 1)
        self.assertEqual(len(self.check({"x": {}}, networks={"n": {"name": "container:db"}})), 1)
        self.assertEqual(self.check({"x": {}}, networks={"n": {"name": "app_default"}}), [])

    def test_last_mount_option_wins(self):
        svc = {"x": {"build": {"context": f"{self.dd}/data/src"}}}
        for o, n in (("bind,ro", 0), ("bind,rw,ro", 0), ("bind", 1), ("bind,ro,rw", 1), ("bind,ro, rw", 1)):
            got = self.check(svc, volumes={"v": {"driver_opts": {"type": "none", "device": f"{self.dd}/data", "o": o}}})
            self.assertEqual(len(got), n, (o, got))

    def reads(self, files, binds=(), start=("compose.yaml",)):
        """files 를 배포 폴더에 두고 outside_reads 를 부른다. YAML 대신 JSON 으로 적으면 가짜 parse 가 읽는다."""
        import json
        for name, text in files.items():
            p = f"{self.dd}/{name}"
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.write(text if isinstance(text, str) else json.dumps(text))

        def parse(text):
            body = text.split("x-f0:\n", 1)[1]
            try:
                return [json.loads(d) for d in __import__("re").split(r"\nx-f\d+:\n", body)], None
            except ValueError:
                return None, "문법 오류"
        return policy.outside_reads(self.dd, [s if s.startswith("/") else f"{self.dd}/{s}" for s in start], list(binds), parse)

    def test_files_compose_reads_while_merging(self):
        """include·extends 의 파일, include 의 env_file, label_file 은 compose 결과에 경로가 남지 않는다."""
        out = os.path.dirname(self.dd) + "/other"
        os.makedirs(out)
        with open(f"{out}/.env", "w") as f:
            f.write("DB_PASSWORD=x\n")
        svc = lambda **k: {"services": {"w": k}}     # noqa: E731
        inside = {"sub/a.yaml": {"include": ["../b.yaml"]}, "b.yaml": svc(image="b")}
        self.assertEqual(self.reads({"compose.yaml": {"include": ["sub/a.yaml"]}, **inside}), [])
        self.assertEqual(self.reads({"compose.yaml": svc(extends={"service": "b"})}), [])
        self.assertEqual(self.reads({"compose.yaml": svc(extends={"file": "b.yaml", "service": "w"}, label_file="l.txt")}), [])
        for bad in ({"include": ["../other/c.yaml"]}, {"include": "../other/c.yaml"}, {"include": [f"{out}/c.yaml"]},
                    {"include": [{"path": ["b.yaml", "../other/c.yaml"]}]},
                    {"include": [{"path": "b.yaml", "env_file": "../other/.env"}]},
                    {"include": [{"path": "b.yaml", "project_directory": "../other"}]},
                    {"include": ["https://github.com/a/b.git"]}, {"include": ["${X}/b.yaml"]}, {"include": ["~/b.yaml"]},
                    {"include": [{"path": 1}]}, {"include": [{}]},
                    svc(extends={"file": "../other/c.yaml", "service": "w"}), svc(label_file=["l.txt", "../other/.env"])):
            self.assertTrue(self.reads({"compose.yaml": bad}), bad)
        # 안에 있는 파일이 다시 밖을 가리키는 것. 경로의 기준은 그 파일의 폴더다
        got = self.reads({"compose.yaml": {"include": ["sub/a.yaml"]}, "sub/a.yaml": {"include": ["../../other/c.yaml"]}})
        self.assertEqual((len(got), got[0].split(":")[0]), (1, "sub/a.yaml"))
        # 링크: 파일이 밖을 가리키거나, include 가 자동으로 읽는 그 폴더의 .env 가 밖을 가리킨다
        os.symlink(f"{out}/.env", f"{self.dd}/sub/.env")
        self.assertTrue(self.reads({"compose.yaml": {"include": ["sub/a.yaml"]}, **inside}))
        os.symlink(out, f"{self.dd}/link")
        self.assertTrue(self.reads({"compose.yaml": {"include": ["link/c.yaml"]}}))
        self.assertTrue(self.reads({"compose.yaml": {"include": ["link/../other/c.yaml"]}}))
        # 허용한 폴더는 밖이어도 읽는다. 서버에만 있는 파일(override, .env 의 COMPOSE_FILE)도 허용 없이는 안 된다:
        # 배포 폴더를 쓰기로 마운트한 컨테이너가 만들 수 있다
        self.assertEqual(self.reads({"compose.yaml": {"include": ["../other/c.yaml"]}}, binds=[out]), [])
        start = ("compose.yaml", "compose.override.yaml")
        plain = {"compose.yaml": svc(image="w")}
        over = {"compose.override.yaml": {"include": [{"path": "b.yaml", "env_file": "../other/.env"}]}, "b.yaml": svc(image="b")}
        self.assertTrue(self.reads({**plain, **over}, start=start))
        self.assertEqual(self.reads({**plain, **over}, start=start, binds=[out]), [])
        self.assertTrue(self.reads({**plain, "compose.override.yaml": {"include": ["b.yaml"]},
                                    "b.yaml": {"include": ["../other/c.yaml"]}}, start=start))
        with open(f"{out}/c.yaml", "w") as f:
            f.write("{}")
        self.assertTrue(self.reads(plain, start=("compose.yaml", f"{out}/c.yaml")))
        self.assertEqual(self.reads(plain, start=("compose.yaml", f"{out}/c.yaml"), binds=[out]), [])

    def test_paths_start_from_the_first_file(self):
        """COMPOSE_FILE 이 하위 폴더를 가리키면 상대 경로의 기준은 배포 폴더가 아니라 맨 처음 파일의 폴더다."""
        out = os.path.dirname(self.dd) + "/other"
        os.makedirs(out), os.makedirs(f"{self.dd}/sub")
        with open(f"{out}/c.yaml", "w") as f:
            f.write("{}")
        os.symlink(f"{out}/c.yaml", f"{self.dd}/sub/c.yaml")       # 배포 폴더에는 같은 이름의 평범한 파일이 있다
        plain = {"c.yaml": {"services": {}}, "z.yaml": {"services": {}}, "sub/z.yaml": {"services": {}}}
        for body in ({"include": ["c.yaml"]}, {"services": {"w": {"extends": {"file": "c.yaml", "service": "w"}}}},
                     {"services": {"w": {"label_file": "c.yaml"}}}):
            files = {**plain, "sub/m.yaml": body, "m.yaml": body}
            self.assertTrue(self.reads(files, start=("sub/m.yaml",)), body)
            self.assertTrue(self.reads(files, start=("sub/z.yaml", "m.yaml")), body)
            self.assertEqual(self.reads(files, start=("z.yaml", "sub/m.yaml")), [], body)
            self.assertEqual(self.reads(files, start=("sub/m.yaml",), binds=[out]), [], body)
        # 배포 폴더 안의 상위 폴더로 가는 것은 막지 않는다
        self.assertEqual(self.reads({**plain, "sub/m.yaml": {"include": ["../c.yaml"]}}, start=("sub/m.yaml",)), [])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO 를 만들 수 있어야 한다")
    def test_fifo_does_not_stop_the_check(self):
        """compose 파일 자리에 FIFO 가 있어도 검사가 멈추지 않는다. 멈추면 배포 잠금을 잡은 채라 모든 스택이 같이 멈춘다."""
        import threading
        os.mkfifo(f"{self.dd}/p.yaml")
        cases = (({"compose.yaml": {"include": ["p.yaml"]}}, ("compose.yaml",)),
                 ({"compose.yaml": {"include": [{"path": "c.yaml", "env_file": "p.yaml"}]}, "c.yaml": {"services": {}}}, ("compose.yaml",)),
                 ({"compose.yaml": {"services": {"w": {"extends": {"file": "p.yaml", "service": "w"}}}}}, ("compose.yaml",)),
                 ({"compose.yaml": {"services": {"w": {"label_file": "p.yaml"}}}}, ("compose.yaml",)),
                 ({}, ("p.yaml",)))
        for files, start in cases:
            got = []
            t = threading.Thread(target=lambda: got.append(self.reads(files, start=start)), daemon=True)
            t.start()
            t.join(10)
            self.assertFalse(t.is_alive(), files)
            self.assertEqual(len(got[0]), 1, (files, got))
            self.assertIn("p.yaml", got[0][0])
        os.mkdir(f"{self.dd}/d.yaml")                                    # 폴더는 compose 가 오류로 알린다. 여기서는 멈추지만 않으면 된다
        self.assertEqual(len(self.reads({}, start=("d.yaml",))), 1)

    def test_yaml_is_wrapped_as_a_whole(self):
        """줄 하나라도 담긴 곳을 빠져나오면 그 줄은 검사하지 않은 것이 된다."""
        got = policy.wrap_yaml("\ufeffa: 1\r\n--- {b: 2}\n---x: 3\n...\n# c")
        self.assertEqual(got, "services: {x: {image: x}}\nx-f0:\n  a: 1\nx-f1:\n      {b: 2}\n  ---x: 3\nx-f2:\n     \n  # c\n")
        for brk in "\r\x85\u2028\u2029\0":
            self.assertIsNone(policy.wrap_yaml(f"a: 1 #{brk}include: [x]"))
        for text in ('"incl\\u0075de": [x]', "!!binary aW5jbHVkZQ==: [x]", "%TAG ! tag:yaml.org,2002:\n---\na: 1", "include: [x]"):
            self.assertTrue(policy._may_read(text), text)
        self.assertFalse(policy._may_read("services:\n  web:\n    image: x   # 50% 할인\n"))
        self.assertTrue(self.reads({"compose.yaml": "include: ["}))          # 읽지 못하면 막는다
        with open(f"{self.dd}/compose.yaml", "wb") as f:
            f.write("include: [x]".encode("utf-16"))
        self.assertTrue(policy.outside_reads(self.dd, [f"{self.dd}/compose.yaml"], [], lambda t: ([], None)))

    def test_ports_on_all_addresses(self):
        """모든 주소에 여는 포트는 allow.ports 로 허용해야 한다. 주소를 정한 포트는 받는다."""
        svc = {"web": {"image": "x", "ports": [{"target": 80, "published": "8080", "protocol": "tcp"},
                                              {"target": 5432, "published": "5432", "host_ip": "127.0.0.1"},
                                              {"target": 53, "published": "53", "host_ip": "::"}]}}
        got = self.check(svc)
        self.assertEqual(len(got), 2, got)
        self.assertTrue(all("allow.ports" in x for x in got))
        self.assertEqual(policy.suggest(got), {"ports": ["8080", "53"]})
        self.assertEqual(self.check(svc, {"ports": [8080, "53"]}), [])
        self.assertEqual(self.check(svc, {"ports": ["*"]}), [])

    def test_port_without_a_host_port(self):
        """호스트 포트를 적지 않은 포트는 docker 가 고른 포트로 열린다. 컨테이너 쪽 번호를 허용한 것으로 치지 않는다."""
        svc = {"web": {"image": "x", "ports": [{"target": 80, "protocol": "tcp"}]}}
        for allow in ({}, {"ports": [80]}, {"ports": ["80"]}):
            got = self.check(svc, allow)
            self.assertEqual(len(got), 1, allow)
            self.assertEqual(policy.suggest(got, policy.read_allow({"allow": allow}))["ports"][-1], "*")
        self.assertEqual(self.check(svc, {"ports": ["*"]}), [])
        svc["web"]["ports"][0]["published"] = "0"                       # 0 도 docker 가 고른다
        self.assertEqual(len(self.check(svc, {"ports": [0, 80]})), 1)
        svc["web"]["ports"][0]["host_ip"] = "127.0.0.1"
        self.assertEqual(self.check(svc), [])

    def test_network_address_range(self):
        """대역을 적은 네트워크는 사설 대역만 받는다. 공인 대역을 적으면 호스트가 그 주소로 보내는 것이 컨테이너로 간다."""
        net = lambda **ipam: self.check({"x": {"image": "x"}}, networks={"n": {"ipam": ipam}})    # noqa: E731
        for ok in ("10.9.0.0/24", "172.28.0.0/16", "192.168.50.0/24", "fd12:3456::/64", " 10.1.2.3/24 "):
            self.assertEqual(net(config=[{"subnet": ok, "gateway": "10.9.0.1"}]), [], ok)
        self.assertEqual(net(driver="default", config=[]), [])
        self.assertEqual(self.check({"x": {"image": "x"}}, networks={"n": {"ipam": {}}}), [])
        for bad in ("8.8.8.0/24", "0.0.0.0/0", "1.1.1.1/32", "100.64.0.0/10", "172.0.0.0/8", "2001:4860::/32", "::/0", "x", None):
            got = net(config=[{"subnet": bad}])
            self.assertEqual(len(got), 1, (bad, got))
            self.assertIn("subnet", got[0])
        self.assertEqual(len(net(driver="infoblox")), 1)
        self.assertEqual(len(net(options={"a": "b"})), 1)                           # 모르는 항목
        self.assertEqual(len(net(config=[{"subnet": "10.9.0.0/24", "bridge": "x"}])), 1)
        self.assertEqual(len(net(config="10.9.0.0/24")), 1)
        # 서버에서 만든 외부 네트워크는 여기서 보지 않는다
        self.assertEqual(self.check({"x": {"image": "x", "networks": ["n"]}}, {"networks": ["n"]},
                                    networks={"n": {"external": True, "ipam": {"config": [{"subnet": "8.8.8.0/24"}]}}}), [])

    def test_port_address_spellings(self):
        """모든 주소를 뜻하는 표기는 다 같이 본다. 루프백·사설 주소만 허용 없이 받는다."""
        for ip in ("", "0.0.0.0", "::", "::0", "0:0:0:0:0:0:0:0", "::ffff:0.0.0.0", "[::]", "8.8.8.8", "localhost", "x"):
            svc = {"web": {"image": "x", "ports": [{"target": 80, "published": "80", "host_ip": ip}]}}
            self.assertEqual(len(self.check(svc)), 1, ip)
        for ip in ("127.0.0.1", "::1", "10.1.2.3", "172.28.0.1", "192.168.0.5", "fd00::1"):
            svc = {"web": {"image": "x", "ports": [{"target": 80, "published": "80", "host_ip": ip}]}}
            self.assertEqual(self.check(svc), [], ip)

    def test_resource_and_logging_limits(self):
        """OOM 을 피하는 설정·많은 복제·외부로 보내는 로그 드라이버는 허락을 받는다."""
        cases = {"oom_score_adj": ({"oom_score_adj": -500}, "privileged"),
                 "oom_kill_disable": ({"oom_kill_disable": True}, "privileged"),
                 "syslog": ({"logging": {"driver": "syslog"}}, "host"),
                 "gelf 주소": ({"logging": {"driver": "json-file", "options": {"gelf-address": "udp://1.2.3.4"}}}, "host")}
        for label, (extra, key) in cases.items():
            svc = {"web": dict({"image": "x"}, **extra)}
            self.assertEqual(len(self.check(svc)), 1, label)
            self.assertEqual(self.check(svc, {key: ["web"]}), [], label)
        for extra in ({"oom_score_adj": 300}, {"logging": {"driver": "json-file", "options": {"max-size": "10m"}}},
                      {"logging": {"driver": "local"}}, {"scale": 3}, {"deploy": {"replicas": 20}}):
            self.assertEqual(self.check({"web": dict({"image": "x"}, **extra)}), [], extra)
        for extra in ({"scale": 21}, {"deploy": {"replicas": 500}}):              # 허용으로도 넘지 못한다
            self.assertEqual(len(self.check({"web": dict({"image": "x"}, **extra)}, {"privileged": ["web"]})), 1, extra)

    def test_paths_under_a_writable_bind(self):
        """쓰기로 마운트한 배포 폴더 아래의 경로를 다른 곳(빌드, env_file 이 아닌 바인드)에서 쓰면 거부한다."""
        dd = self.dd
        os.makedirs(f"{dd}/data/conf")
        w = {"type": "bind", "source": f"{dd}/data", "target": "/data"}
        r = {"type": "bind", "source": f"{dd}/data/conf", "target": "/conf", "read_only": True}
        got = self.check({"a": {"image": "x", "volumes": [w]}, "b": {"image": "x", "volumes": [r]}})
        self.assertEqual(len(got), 1, got)
        self.assertIn("쓰기로 마운트", got[0])
        got = self.check({"a": {"image": "x", "volumes": [w]}, "b": {"build": {"context": f"{dd}/data/conf"}}})
        self.assertEqual(len(got), 1, got)
        ro = dict(w, read_only=True)                                               # 읽기 전용으로 마운트하면 된다
        self.assertEqual(self.check({"a": {"image": "x", "volumes": [ro]}, "b": {"image": "x", "volumes": [r]}}), [])
        os.makedirs(f"{dd}/data2")                                                 # 이름만 비슷한 옆 폴더는 상관없다
        r2 = dict(r, source=f"{dd}/data2")
        self.assertEqual(self.check({"a": {"image": "x", "volumes": [w]}, "b": {"image": "x", "volumes": [r2]}}), [])

        # 이름 붙은 볼륨으로 물어도 같다
        opts = {"type": "none", "o": "bind", "device": f"{dd}/data"}
        svc = {"a": {"image": "x", "volumes": [{"type": "volume", "source": "v", "target": "/d"}]}, "b": {"image": "x", "volumes": [r]}}
        got = self.check(svc, volumes={"v": {"driver_opts": opts}})
        self.assertEqual(len(got), 1, got)
        self.assertIn("volumes.v 이 쓰기로 마운트", got[0])
        self.assertEqual(self.check(svc, volumes={"v": {"driver_opts": dict(opts, o="bind,ro")}}), [])

    def test_ways_around_the_allow_list(self):
        """허용한 폴더를 .. 로 벗어나는 장치, network_mode 에 적은 외부 네트워크, 따옴표로 감춘 캐시 경로."""
        dev = lambda s: {"x": {"image": "x", "devices": [{"source": s, "target": "/dev/x"}]}}     # noqa: E731
        allow = {"devices": ["/dev/dri", "/dev/snd/../loop0"]}
        self.assertEqual(self.check(dev("/dev/dri/card0"), allow), [])
        self.assertEqual(self.check(dev("/dev/snd/../loop0"), allow), [])                         # 그대로 적어 허용한 것
        self.assertEqual(len(self.check(dev("/dev/dri/../sda"), allow)), 1)
        net = lambda m: {"x": {"image": "x", "network_mode": m}}                                   # noqa: E731
        for ok in ("none", "bridge", "service:db", ""):
            self.assertEqual(self.check(net(ok)), [], ok)
        got = self.check(net("socket-proxy"))
        self.assertEqual(policy.suggest(got), {"networks": ["socket-proxy"]})
        self.assertEqual(self.check(net("socket-proxy"), {"networks": ["socket-proxy"]}), [])
        got = self.check({"x": {"build": {"context": self.dd, "cache_to": ['"type=local",dest=/etc/x']}}})
        self.assertEqual(len(got), 1, got)

    def test_allow_list(self):
        svc = {"x": {"privileged": True, "pid": "host", "cap_add": ["NET_ADMIN", "CAP_NET_RAW"],
                     "devices": [{"source": "/dev/dri/card0"}], "security_opt": ["apparmor:unconfined"],
                     "volumes": [{"type": "bind", "source": "/srv/media/a", "target": "/m"}]}}
        self.assertEqual(len(self.check(svc)), 7)
        allow = {"privileged": ["x"], "host": ["x"], "cap_add": ["net_admin", "NET_RAW"], "devices": ["/dev/dri"],
                 "security_opt": ["apparmor:unconfined"], "binds": ["/srv/media"]}
        self.assertEqual(self.check(svc, allow), [])
        self.assertEqual(len(self.check({"y": svc["x"]}, allow)), 2)       # 다른 서비스에는 적용되지 않는다
        self.assertEqual(len(self.check({"x": {"volumes": [{"type": "bind", "source": "/srv/media2", "target": "/m"}]}},
                                        allow)), 1)                         # 이름이 비슷한 다른 경로

    def test_other_ways_to_the_host(self):
        """마운트·특권 말고도 호스트에 닿는 길들. 하나씩만 넣어도 걸려야 한다."""
        dd = self.dd
        cases = {
            "docker 소켓을 넘겨주는 서비스": ({"x": {"use_api_socket": True}}, {}),
            "호스트에서 프로그램을 실행하는 provider": ({"x": {"provider": {"type": "bash"}}}, {}),
            "훅의 privileged": ({"x": {"post_start": [{"command": ["sh"], "privileged": True}]}}, {}),
            "build.secrets 로 읽는 호스트 파일": (
                {"x": {"build": {"context": dd, "secrets": [{"source": "s"}]}}}, {"secrets": {"s": {"file": "/etc/shadow"}}}),
            "build.ssh 로 빌리는 호스트 키": ({"x": {"build": {"context": dd, "ssh": ["k=/etc/signet/watch/a__b_ed25519"]}}}, {}),
            "build.entitlements": ({"x": {"build": {"context": dd, "entitlements": ["security.insecure"]}}}, {}),
            "이름이 host 인 외부 네트워크": (
                {"x": {"networks": {"h": None}}}, {"networks": {"h": {"external": True, "name": "host"}}}),
            "기본 네트워크를 host 로": ({"x": {}}, {"networks": {"default": {"external": True, "name": "host"}}}),
            "다른 스택의 .env 를 읽는 env_file": ({"x": {"env_file": [{"path": "/srv/other/.env", "required": True}]}}, {}),
            "직접 만든 seccomp 프로필": ({"x": {"security_opt": ["seccomp=./allow-all.json"]}}, {}),
        }
        for label, (services, top) in cases.items():
            self.assertEqual(len(self.check(services, **top)), 1, label)
        ok = {"x": {"build": {"context": dd, "ssh": ["default"], "secrets": [{"source": "s"}]},
                    "env_file": [{"path": f"{dd}/app.env"}, "local.env"], "networks": {"front": None},
                    "post_start": [{"command": ["sh"]}], "security_opt": ["no-new-privileges"]}}
        self.assertEqual(self.check(ok, {"networks": ["proxy"]}, secrets={"s": {"file": f"{dd}/s.txt"}},
                                    networks={"front": {"external": True, "name": "proxy"}}), [])
        # 외부 네트워크는 허용한 것만(그 네트워크의 다른 컨테이너에 닿는다)
        got = self.check(ok, secrets={"s": {"file": f"{dd}/s.txt"}}, networks={"front": {"external": True, "name": "proxy"}})
        self.assertEqual((len(got), policy.suggest(got)), (1, {"networks": ["proxy"]}))
        allow = {"privileged": ["x"], "host": ["x"], "binds": ["/srv/other"]}
        for label in ("docker 소켓을 넘겨주는 서비스", "훅의 privileged", "이름이 host 인 외부 네트워크",
                      "다른 스택의 .env 를 읽는 env_file", "build.entitlements"):
            services, top = cases[label]
            self.assertEqual(self.check(services, allow, **top), [], label)
        services, top = cases["호스트에서 프로그램을 실행하는 provider"]      # 허용할 방법이 없다
        self.assertEqual(len(self.check(services, allow, **top)), 1)

    def test_unknown_keys_are_refused(self):
        """아는 항목만 받는다. 모르는 항목은 값이 있으면 막고, 비어 있거나 x- 로 시작하면 넘어간다."""
        got = self.check({"x": {"image": "a", "net": "host", "volume_driver": "weird", "x-note": "ok",
                                "command": None, "credential_spec": {}}})
        self.assertEqual(len(got), 2, got)
        self.assertTrue(all("검사하지 않는 항목" in g for g in got), got)
        got = self.check({"x": {"build": {"context": self.dd, "future_key": True},
                                "deploy": {"replicas": 1, "future": 1}}},
                         models={"m": {"model": "ai/x"}}, **{"x-meta": {"a": 1}})
        self.assertEqual(len(got), 3, got)
        got = self.check({"x": {}},
                         networks={"lan": {"driver": "macvlan", "driver_opts": {"parent": "eth0"}},
                                   "ok": {"driver": "bridge", "driver_opts": {"com.docker.network.driver.mtu": "1400"}},
                                   "ext": {"external": True, "name": "proxy", "driver": "macvlan"}},
                         volumes={"p": {"driver": "some-plugin"}, "e": {"external": True, "name": "e", "driver": "x"}},
                         secrets={"s": {"file": f"{self.dd}/s", "driver": "vault"}})
        self.assertEqual(len(got), 4, got)
        self.assertEqual(policy.suggest(got), {})                        # 허용 목록으로 풀 수 있는 것이 아니다

    def test_build_paths(self):
        """빌드가 읽고 쓰는 호스트 경로: Dockerfile, 추가 컨텍스트, 로컬 캐시."""
        dd = self.dd
        cases = {
            "dockerfile 절대 경로": {"context": dd, "dockerfile": "/etc/passwd"},
            "dockerfile 상대 경로": {"context": dd, "dockerfile": "../../etc/passwd"},
            "context 상대 경로": {"context": "../other"},
            "additional_contexts": {"context": dd, "additional_contexts": {"a": "/etc"}},
            "oci-layout": {"context": dd, "additional_contexts": {"a": "oci-layout:///var/lib/x@sha256:abc"}},
            "cache_to local": {"context": dd, "cache_to": ["type=local,dest=/etc/cron.d"]},
            "cache_from local": {"context": dd, "cache_from": ["type=local,src=/root"]},
            "모르는 캐시 종류": {"context": dd, "cache_to": ["type=s3,bucket=x"]},
            "모르는 접두사": {"context": dd, "additional_contexts": {"a": "../../../etc://x"}},
        }
        for label, b in cases.items():
            self.assertEqual(len(self.check({"x": {"build": b}})), 1, label)
        ok = {"context": dd, "dockerfile": "docker/Dockerfile", "dockerfile_inline": None,
              "additional_contexts": {"base": "docker-image://alpine", "src": f"{dd}/src",
                                      "up": "https://github.com/a/b.git"},
              "cache_from": ["user/app:cache", "type=registry,ref=user/app:cache", "type=gha"],
              "cache_to": ["type=inline", f"type=local,dest={dd}/.cache"]}
        self.assertEqual(self.check({"x": {"build": ok}}), [])
        # 원격 context 의 Dockerfile 은 그 안에 있다. 절대 경로로 적으면 buildx 가 호스트의 파일을 읽는다
        self.assertEqual(self.check({"x": {"build": {"context": "https://github.com/a/b.git", "dockerfile": "docker/Dockerfile"}}}), [])
        got = self.check({"x": {"build": {"context": "https://github.com/a/b.git", "dockerfile": "/srv/other/.env"}}})
        self.assertEqual(len(got), 1, got)
        self.assertIn("dockerfile", got[0])
        self.assertEqual(self.check({"x": {"build": {"context": dd, "cache_to": ["type=local,dest=/srv/cache"]}}},
                                    {"binds": ["/srv/cache"]}), [])        # 허용한 경로에는 둘 수 있다

    def test_unknown_scheme_in_build(self):
        """bake 는 cwd:// 를 떼고 호스트 경로로 읽는다. 모르는 주소 형식은 상대 경로로 보지 않고 거부한다."""
        dd = self.dd
        for v in ("cwd:///etc", "cwd://../x", "CWD:///etc", "file:///etc", "data/cwd:///etc"):
            for b in ({"context": v}, {"context": dd, "additional_contexts": {"a": v}}, {"context": dd, "dockerfile": v}):
                got = self.check({"x": {"build": b}})
                self.assertEqual(len(got), 1, (b, got))
                self.assertIn("쓸 수 없는 주소", got[0])
        self.assertEqual(len(self.check({"x": {"build": {"context": dd, "dockerfile": "https://a/b"}}})), 1)

    def test_link_inside_writable_folder(self):
        """쓰기로 마운트한 폴더 안의 링크는, 지금 어디를 가리키든 그 컨테이너가 / 로 바꿔 놓을 수 있다."""
        dd = self.dd
        os.makedirs(f"{dd}/other")
        os.symlink("../other", f"{dd}/data/link")
        os.symlink("data/link", f"{dd}/via")
        os.symlink("loop", f"{dd}/loop")
        bind = lambda src, ro=False: {"type": "bind", "source": src, "target": "/d", "read_only": ro}      # noqa: E731
        a, a_ro = {"volumes": [bind(f"{dd}/data")]}, {"volumes": [bind(f"{dd}/data", True)]}
        for p in ("data/link", "via", "data/link/deep", "other/../data/link"):
            for svc in ({"volumes": [bind(f"{dd}/{p}", True)]}, {"build": {"context": f"{dd}/{p}"}},
                        {"env_file": [f"{dd}/{p}"]}):
                self.assertTrue(any("쓰기로 마운트한" in x for x in self.check({"a": a, "b": svc})), (p, svc))
                self.assertEqual(self.check({"a": a_ro, "b": svc}), [], (p, svc))
        self.assertEqual(self.check({"a": a, "b": {"volumes": [bind(f"{dd}/other")]}}), [])
        self.assertEqual(self.check({"a": a, "b": a}), [])               # 같은 폴더를 함께 쓰는 것은 된다
        self.assertTrue(self.check({"a": a, "b": {"volumes": [bind(f"{dd}/loop", True)]}}))

    def test_writable_folder_outside(self):
        """서버가 허용한 외부 폴더도 같다."""
        out = os.path.dirname(self.dd) + "/media"
        os.makedirs(f"{out}/sub")
        bind = lambda src: {"type": "bind", "source": src, "target": "/d"}      # noqa: E731
        allow = {"binds": [out]}
        self.assertEqual(len(self.check({"a": {"volumes": [bind(out)]}, "b": {"volumes": [bind(f"{out}/sub")]}}, allow)), 1)
        self.assertEqual(self.check({"a": {"volumes": [bind(out)]}, "b": {"volumes": [bind(out)]}}, allow), [])
        got = self.check({"b": {"volumes": [bind(f"{out}/sub")]}}, allow,
                         volumes={"v": {"driver_opts": {"type": "none", "o": "bind", "device": out}}})
        self.assertEqual(len(got), 1, got)

    def test_running_containers_hold(self):
        """앞 배포의 컨테이너가 마운트한 폴더도 본다. 새 설정에서 그 서비스를 빼도 아직 돌고 있다."""
        cfg = {"services": {"b": {"volumes": [{"type": "bind", "source": f"{self.dd}/data/sub", "target": "/d"}]}}}
        allow = policy.read_allow({})
        self.assertEqual(policy.violations(cfg, self.dd, allow), [])
        got = policy.violations(cfg, self.dd, allow, [("지금 있는 컨테이너 app-a-1", f"{self.dd}/data")])
        self.assertEqual(len(got), 1)
        self.assertIn("app-a-1", got[0])

    def test_network_of_another_project(self):
        """external 을 적지 않아도 compose 는 같은 이름의 남의 네트워크에 붙인다."""
        svc = {"x": {"networks": {"default": None}}}
        self.assertEqual(self.check(svc, name="app", networks={"default": {"name": "app_default"}}), [])
        got = self.check(svc, name="app", networks={"default": {"name": "note_default"}})
        self.assertEqual(len(got), 1)
        self.assertEqual(policy.suggest(got)["networks"], ["note_default"])
        self.assertEqual(self.check(svc, {"networks": ["note_default"]}, name="app", networks={"default": {"name": "note_default"}}), [])

    def test_more_host_reach(self):
        cases = {"cgroup_parent": {"cgroup_parent": "/system.slice"},
                 "runtime": {"runtime": "nvidia"},
                 "gpus": {"gpus": [{"driver": "nvidia", "count": -1}]},
                 "deploy": {"deploy": {"resources": {"reservations": {"devices": [{"capabilities": ["gpu"]}]}}}},
                 "external_links": {"external_links": ["other_db_1:db"]},
                 "label_file": {"label_file": ["/srv/other/labels"]},
                 "마운트 종류": {"volumes": [{"type": "npipe", "source": "x", "target": "y"}]}}
        for word, svc in cases.items():
            got = self.check({"x": svc})
            self.assertEqual(len(got), 1, (word, got))
            self.assertIn(word, got[0])
        self.assertEqual(self.check({"x": {"runtime": "runc", "deploy": {"resources": {"limits": {"cpus": "1"}}}}}), [])
        allow = {"privileged": ["x"], "host": ["x"], "binds": ["/srv/other"]}
        for word in ("cgroup_parent", "runtime", "gpus", "deploy", "external_links", "label_file"):
            self.assertEqual(self.check({"x": cases[word]}, allow), [], word)
        # GPU 만 달라는 것은 gpus 로 허용한다. 그것으로 privileged 나 다른 장치까지 통과하지는 않는다
        for word in ("gpus", "deploy"):
            self.assertEqual(policy.suggest(self.check({"x": cases[word]})), {"gpus": ["x"]})
            self.assertEqual(self.check({"x": cases[word]}, {"gpus": ["x"]}), [], word)
            self.assertEqual(len(self.check({"x": cases[word]}, {"gpus": ["y"]})), 1, word)
        cdi = {"driver": "cdi", "device_ids": ["vendor.com/disk=all"], "capabilities": ["gpu"]}
        for svc in ({"privileged": True}, {"gpus": [cdi]}, {"deploy": {"resources": {"reservations": {"devices": [cdi]}}}},
                    {"deploy": {"resources": {"reservations": {"devices": [{"capabilities": ["tpu"]}]}}}}):
            got = self.check({"x": svc}, {"gpus": ["x"]})
            self.assertEqual((len(got), policy.suggest(got)), (1, {"privileged": ["x"]}), svc)

    def test_time_files_pass_only_when_read_only(self):
        """시간대 파일은 읽기 전용이면 허용 목록 없이 통과한다. 쓰기로 마운트하거나 서버에 없는 파일이면 막는다."""
        real = os.path.isfile
        self.addCleanup(setattr, os.path, "isfile", real)
        os.path.isfile = lambda p: p == "/etc/localtime" or p != "/etc/timezone" and real(p)
        vol = {"type": "bind", "source": "/etc/localtime", "target": "/etc/localtime", "read_only": True, "bind": {"create_host_path": True}}
        self.assertEqual(self.check({"x": {"volumes": [vol]}}), [])
        for bad in ({"read_only": False}, {"source": "/etc/timezone"}, {"source": "/etc/shadow"}, {"source": "/etc/localtime/../shadow"},
                    {"bind": {"selinux": "z"}}):
            self.assertEqual(len(self.check({"x": {"volumes": [{**vol, **bad}]}})), 1, bad)

    def test_advice_names_the_line_to_change(self):
        """막힌 줄마다 무엇으로 바꾸면 되는지. 제안한 포트는 서버에서 비어 있고 서로 겹치지 않는다."""
        svcs = {"web": {"ports": [{"target": 80, "published": "8080"}, {"target": 443, "published": "443", "protocol": "udp"}]},
                "api": {"ports": [{"target": 8000, "published": "8080", "host_ip": "0.0.0.0"}, {"target": 9000}]},
                "db": {"ports": [{"target": 5432, "published": "5432", "host_ip": "::"}]},
                "ok": {"ports": [{"target": 80, "published": "8080", "host_ip": "127.0.0.1"}]}}
        got, taken = self.check(svcs), {3001}
        self.assertEqual(len(got), 5, got)
        tips = [policy.advice(x, {"services": svcs}, taken) for x in got]
        self.assertIn('"8080:80" → "127.0.0.1:8080:80"', tips[0][0])
        self.assertIn("127.0.0.1:8080 ", tips[0][1])
        self.assertIn('"443:443/udp" → "127.0.0.1:3002:443/udp"', tips[1][0])
        self.assertIn("프록시라면", tips[1][2])
        self.assertIn('"0.0.0.0:8080:8000" → "127.0.0.1:3003:8000"', tips[2][0])
        self.assertIn('"9000" → "127.0.0.1:3004:9000"', tips[3][0])
        self.assertIn("db:5432", tips[4][0])
        self.assertIn('"[::]:5432:5432"', tips[4][1])
        self.assertEqual(taken, {3001, 8080, 3002, 3003, 3004, 5432})
        caddy = {"proxy": {"ports": [{"target": 80, "published": "80"}, {"target": 443, "published": "443"}]}}
        for x in self.check(caddy):
            self.assertRegex(policy.advice(x, {"services": caddy}, taken)[0], "프록시라면 허용합니다")
        for svc, word in (({"volumes": [{"type": "bind", "source": "/var/run/docker.sock", "target": "/s"}]}, "서버 전체"),
                          ({"volumes": [{"type": "bind", "source": "/data", "target": "/d"}]}, "이름 붙은 볼륨"),
                          ({"network_mode": "host"}, "network_mode 를 지우고"), ({"cap_add": ["CAP_CHOWN"]}, "기본으로")):
            self.assertIn(word, policy.advice(self.check({"x": svc})[0], {"services": {"x": svc}}, set())[0])
        self.assertEqual(policy.advice(self.check({"x": {"privileged": True}})[0], {"services": {}}, set()), [])

    def test_memory_volume_is_fine(self):
        self.assertEqual(self.check({"x": {}}, volumes={
            "cache": {"driver_opts": {"type": "tmpfs", "device": "tmpfs", "o": "size=64m"}},
            "plain": {"driver_opts": {}}}), [])
        got = self.check({"x": {}}, volumes={"raw": {"driver_opts": {"type": "none", "device": "/etc", "o": "ro"}},
                                             "disk": {"driver_opts": {"type": "ext4", "device": "/dev/sda1"}}})
        self.assertEqual(len(got), 2, got)

    def test_template_calls_docker_with_the_checked_environment(self):
        """정해진 절차는 정책 검사 때와 같은 환경 변수만 들려서 docker 를 부른다(목록이 어긋나면 검사가 뚫린다)."""
        import re
        from signet import deploy
        with open(os.path.join(os.path.dirname(__file__), "..", "templates", "compose.sh"), encoding="utf-8") as f:
            text = f.read()
        m = re.search(r"^docker\(\) \{\n(.*?)\n\}$", text, re.M | re.S)
        self.assertTrue(m, "compose.sh 에 docker 함수가 없다")
        first, body = m.group(1).replace("\\\n", " ").split("\n")
        self.assertIn('compose --env-file "$SIGNET_ENV_FILE" "$@"', first)     # .env 는 검사할 때의 사본만 읽는다
        self.assertTrue(body.strip().startswith("env -i ") and body.strip().endswith('docker "$@"'))
        passed = re.findall(r"\b([A-Z_]+)=\"\$\1\"", body)
        self.assertEqual(sorted(passed), sorted(deploy.compose_env()))
        # 그 밖에 넘기는 것은 배포 프로세스의 docker() 와 같은 셋뿐이다
        self.assertEqual(sorted(set(re.findall(r"\b([A-Z_]+)=", body)) - set(passed)),
                         ["COMPOSE_FILE", "COMPOSE_PATH_SEPARATOR", "COMPOSE_PROJECT_NAME"])
        self.assertEqual(text.count("env -i"), 1)
        self.assertNotIn("SIGNET_COMMIT", "".join(deploy.compose_env()))


if __name__ == "__main__":
    unittest.main()
