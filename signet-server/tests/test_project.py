"""저장소의 signet.config.toml 테스트: [deploy] 읽기, 배포 절차에 끼워 넣기."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import project  # noqa: E402

TPL = os.path.join(os.path.dirname(__file__), "..", "templates", "compose.sh")


class ProjectTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def conf(self, text):
        with open(f"{self.d}/{project.FILE}", "w", encoding="utf-8") as f:
            f.write(text)

    def test_no_file(self):
        self.assertEqual(project.read_deploy(self.d), project.DEFAULT)
        self.assertIsNot(project.read_deploy(self.d)["before"], project.DEFAULT["before"])

    def test_steps(self):
        self.conf('[deploy]\nbefore=[{service="api", run="node dist/migrate.js --all", name="마이그레이션"}]\n'
                  'after=[{service="api", run=["sh","-c","echo \'a b\'; id"]}]\noptional=["mailer"]\nwait_timeout=60\n')
        dp = project.read_deploy(self.d)
        self.assertEqual(dp["before"][0]["argv"], ["node", "dist/migrate.js", "--all"])
        self.assertEqual((dp["optional"], dp["wait_timeout"]), (["mailer"], 60))
        body = project.compose_script(TPL, dp)
        self.assertIn("step '배포 전: 마이그레이션' docker compose run --rm -T api node dist/migrate.js --all", body)
        self.assertIn("""docker compose exec -T api sh -c 'echo '"'"'a b'"'"'; id'""", body)
        self.assertLess(body.index("배포 전"), body.index('step "컨테이너 교체·확인"'))
        self.assertLess(body.index('step "컨테이너 교체·확인"'), body.index("배포 후"))
        self.assertEqual(subprocess.run(["bash", "-n"], input=body, text=True).returncode, 0)

    def test_per_branch(self):
        self.conf('[deploy]\nbefore=[{service="api", run="m"}]\nafter=[{service="api", run="b"}]\noptional=["d"]\n'
                  '[branch.dev.deploy]\nafter=[]\n')
        main, dev = (project.read_deploy(self.d, b) for b in ("main", "dev"))
        self.assertEqual((len(main["after"]), len(dev["after"]), len(dev["before"]), dev["optional"]), (1, 0, 1, ["d"]))

    def test_reject(self):
        for bad in ('[deploy]\nbefore=[{service="a b", run="x"}]\n',
                    '[deploy]\nbefore=[{service="api", run=""}]\n',
                    '[deploy]\nbefore=[{service="api", run="x\\ny"}]\n',
                    '[deploy]\nbefore=[{service="api", run="--privileged x"}]\n',
                    '[deploy]\nafter=[{service="api", run="x", name="a\\nstep evil"}]\n',
                    '[deploy]\noptional=["a;b"]\n',
                    '[deploy]\nwait_timeout=5\n',
                    '[deploy]\nbefore="rm -rf /"\n',
                    'deploy = 3\n',
                    '[branch]\ndev = 1\n[deploy]\nbroken = [\n'):
            self.conf(bad)
            with self.assertRaises(project.ConfigError, msg=bad):
                project.read_deploy(self.d)

    def test_symlink_refused(self):
        os.symlink("/etc/passwd", f"{self.d}/{project.FILE}")
        with self.assertRaises(project.ConfigError):
            project.read_deploy(self.d)

    def test_other_tables_ignored(self):
        """예전 형식의 표(주소 연결)가 남아 있어도 배포를 막지 않는다. 읽지 않을 뿐이다."""
        self.conf('[expose]\nservice="web"\nport=80\n[edge]\nfile="deploy/site.caddy"\n[check]\npaths=["/"]\n'
                  '[deploy]\nwait_timeout=90\n')
        self.assertEqual(project.read_deploy(self.d)["wait_timeout"], 90)


if __name__ == "__main__":
    unittest.main()
