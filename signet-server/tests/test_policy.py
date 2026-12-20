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


if __name__ == "__main__":
    unittest.main()
