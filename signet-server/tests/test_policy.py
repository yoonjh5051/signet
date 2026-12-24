"""정책 검사 시험: compose 설정에서 호스트에 손을 뻗는 것을 걸러 내는지."""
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

    def test_ports_on_all_addresses(self):
        """모든 주소에 여는 포트는 allow.ports 로 허락해야 한다. 주소를 정한 포트는 받는다."""
        svc = {"web": {"image": "x", "ports": [{"target": 80, "published": "8080", "protocol": "tcp"},
                                              {"target": 5432, "published": "5432", "host_ip": "127.0.0.1"},
                                              {"target": 53, "published": "53", "host_ip": "::"}]}}
        got = self.check(svc)
        self.assertEqual(len(got), 2, got)
        self.assertTrue(all("allow.ports" in x for x in got))
        self.assertEqual(policy.suggest(got), {"ports": ["8080", "53"]})
        self.assertEqual(self.check(svc, {"ports": [8080, "53"]}), [])
        self.assertEqual(self.check(svc, {"ports": ["*"]}), [])

    def test_port_address_spellings(self):
        """모든 주소를 뜻하는 표기는 다 같이 본다. 루프백·사설 주소만 허락 없이 받는다."""
        for ip in ("", "0.0.0.0", "::", "::0", "0:0:0:0:0:0:0:0", "::ffff:0.0.0.0", "[::]", "8.8.8.8", "localhost", "x"):
            svc = {"web": {"image": "x", "ports": [{"target": 80, "published": "80", "host_ip": ip}]}}
            self.assertEqual(len(self.check(svc)), 1, ip)
        for ip in ("127.0.0.1", "::1", "10.1.2.3", "172.28.0.1", "192.168.0.5", "fd00::1"):
            svc = {"web": {"image": "x", "ports": [{"target": 80, "published": "80", "host_ip": ip}]}}
            self.assertEqual(self.check(svc), [], ip)

    def test_resource_and_logging_limits(self):
        """OOM 을 피하는 설정·많은 복제·바깥으로 보내는 로그 드라이버는 허락을 받는다."""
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
        for extra in ({"scale": 21}, {"deploy": {"replicas": 500}}):              # 허락으로도 넘지 못한다
            self.assertEqual(len(self.check({"web": dict({"image": "x"}, **extra)}, {"privileged": ["web"]})), 1, extra)

    def test_paths_under_a_writable_bind(self):
        """쓰기로 물린 배포 폴더 아래의 경로를 다른 곳(빌드, env_file 이 아닌 바인드)에서 쓰면 거부한다."""
        dd = self.dd
        os.makedirs(f"{dd}/data/conf")
        w = {"type": "bind", "source": f"{dd}/data", "target": "/data"}
        r = {"type": "bind", "source": f"{dd}/data/conf", "target": "/conf", "read_only": True}
        got = self.check({"a": {"image": "x", "volumes": [w]}, "b": {"image": "x", "volumes": [r]}})
        self.assertEqual(len(got), 1, got)
        self.assertIn("쓰기로 물고", got[0])
        got = self.check({"a": {"image": "x", "volumes": [w]}, "b": {"build": {"context": f"{dd}/data/conf"}}})
        self.assertEqual(len(got), 1, got)
        ro = dict(w, read_only=True)                                               # 읽기 전용으로 물면 된다
        self.assertEqual(self.check({"a": {"image": "x", "volumes": [ro]}, "b": {"image": "x", "volumes": [r]}}), [])
        os.makedirs(f"{dd}/data2")                                                 # 이름만 비슷한 옆 폴더는 상관없다
        r2 = dict(r, source=f"{dd}/data2")
        self.assertEqual(self.check({"a": {"image": "x", "volumes": [w]}, "b": {"image": "x", "volumes": [r2]}}), [])

        # 이름 붙은 볼륨으로 물어도 같다
        opts = {"type": "none", "o": "bind", "device": f"{dd}/data"}
        svc = {"a": {"image": "x", "volumes": [{"type": "volume", "source": "v", "target": "/d"}]}, "b": {"image": "x", "volumes": [r]}}
        got = self.check(svc, volumes={"v": {"driver_opts": opts}})
        self.assertEqual(len(got), 1, got)
        self.assertIn("volumes.v 이 쓰기로 물고", got[0])
        self.assertEqual(self.check(svc, volumes={"v": {"driver_opts": dict(opts, o="bind,ro")}}), [])

    def test_ways_around_the_allow_list(self):
        """허락한 폴더를 .. 로 벗어나는 장치, network_mode 에 적은 바깥 네트워크, 따옴표로 감춘 캐시 경로."""
        dev = lambda s: {"x": {"image": "x", "devices": [{"source": s, "target": "/dev/x"}]}}     # noqa: E731
        allow = {"devices": ["/dev/dri", "/dev/snd/../loop0"]}
        self.assertEqual(self.check(dev("/dev/dri/card0"), allow), [])
        self.assertEqual(self.check(dev("/dev/snd/../loop0"), allow), [])                         # 그대로 적어 허락한 것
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
        self.assertEqual(len(self.check({"y": svc["x"]}, allow)), 2)       # 다른 서비스에는 통하지 않는다
        self.assertEqual(len(self.check({"x": {"volumes": [{"type": "bind", "source": "/srv/media2", "target": "/m"}]}},
                                        allow)), 1)                         # 이름이 비슷한 다른 경로

    def test_other_ways_to_the_host(self):
        """마운트·특권 말고도 호스트에 닿는 길들. 하나씩만 넣어도 걸려야 한다."""
        dd = self.dd
        cases = {
            "docker 소켓을 내주는 서비스": ({"x": {"use_api_socket": True}}, {}),
            "호스트에서 프로그램을 실행하는 provider": ({"x": {"provider": {"type": "bash"}}}, {}),
            "훅의 privileged": ({"x": {"post_start": [{"command": ["sh"], "privileged": True}]}}, {}),
            "build.secrets 로 읽는 호스트 파일": (
                {"x": {"build": {"context": dd, "secrets": [{"source": "s"}]}}}, {"secrets": {"s": {"file": "/etc/shadow"}}}),
            "build.ssh 로 빌리는 호스트 키": ({"x": {"build": {"context": dd, "ssh": ["k=/etc/signet/watch/a__b_ed25519"]}}}, {}),
            "build.entitlements": ({"x": {"build": {"context": dd, "entitlements": ["security.insecure"]}}}, {}),
            "이름이 host 인 바깥 네트워크": (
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
        # 바깥 네트워크는 허락한 것만(그 네트워크의 다른 컨테이너에 닿는다)
        got = self.check(ok, secrets={"s": {"file": f"{dd}/s.txt"}}, networks={"front": {"external": True, "name": "proxy"}})
        self.assertEqual((len(got), policy.suggest(got)), (1, {"networks": ["proxy"]}))
        allow = {"privileged": ["x"], "host": ["x"], "binds": ["/srv/other"]}
        for label in ("docker 소켓을 내주는 서비스", "훅의 privileged", "이름이 host 인 바깥 네트워크",
                      "다른 스택의 .env 를 읽는 env_file", "build.entitlements"):
            services, top = cases[label]
            self.assertEqual(self.check(services, allow, **top), [], label)
        services, top = cases["호스트에서 프로그램을 실행하는 provider"]      # 허락할 방법이 없다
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
        self.assertEqual(policy.suggest(got), {})                        # 허락 목록으로 풀 수 있는 것이 아니다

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
        self.assertEqual(self.check({"x": {"build": {"context": "https://github.com/a/b.git", "dockerfile": "/in/repo"}}}), [])
        self.assertEqual(self.check({"x": {"build": {"context": dd, "cache_to": ["type=local,dest=/srv/cache"]}}},
                                    {"binds": ["/srv/cache"]}), [])        # 허락한 경로에는 둘 수 있다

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
        self.assertEqual(policy.suggest(self.check({"x": cases["gpus"]})), {"privileged": ["x"]})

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
        m = re.search(r"^docker\(\) \{\n((?:.*\\\n)*.*)\n\}$", text, re.M)
        self.assertTrue(m, "compose.sh 에 docker 함수가 없다")
        body = m.group(1).replace("\\\n", " ")
        self.assertTrue(body.strip().startswith("env -i ") and body.strip().endswith('docker "$@"'))
        passed = re.findall(r"\b([A-Z_]+)=\"\$\1\"", body)
        self.assertEqual(sorted(passed), sorted(deploy.compose_env()))
        self.assertEqual(text.count("env -i"), 1)
        self.assertNotIn("SIGNET_COMMIT", "".join(deploy.compose_env()))


if __name__ == "__main__":
    unittest.main()
