"""배포 테스트: 임시 저장소·임시 배포 폴더에서 판정과 파일 반영을 실제로 돌려 본다."""
import json
import os
import shutil
import subprocess
import time
import types
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import common as c, deploy, verify  # noqa: E402

ENV = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
           GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@t")


def sh(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, env=ENV, check=True, capture_output=True, text=True).stdout.strip()


PRECHECK = deploy.precheck              # DeployTest 는 이 함수를 바꿔 끼운다


class PrecheckTest(unittest.TestCase):
    """배포하기 전의 확인: 배포 폴더, 필요한 파일, 배포 스크립트의 소유자와 권한."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = self.d = tmp.name
        os.makedirs(f"{d}/dest"), os.makedirs(f"{d}/scripts")
        self.addCleanup(setattr, deploy, "SCRIPTS", deploy.SCRIPTS)
        deploy.SCRIPTS = f"{d}/scripts"
        self.script = f"{d}/scripts/s.sh"
        with open(self.script, "w") as f:
            f.write("true\n")
        os.chmod(self.script, 0o700)
        self.st = {"repo": "o/r", "branch": "main", "deploy_dir": f"{d}/dest", "trust_deploy_owner": True}

    def check(self, first=False, **over):
        return PRECHECK("s", dict(self.st, **over), first)

    def test_deploy_dir(self):
        for bad in ("", "dest", "/", "/etc", "/usr/", f"{self.d}/../x"):
            self.assertEqual(self.check(deploy_dir=bad), "deploy_dir 미설정", bad)
        self.assertEqual(self.check(deploy_dir=f"{self.d}/none"), "배포 폴더 없음")
        self.assertEqual(self.check(first=True, managed=True, deploy_dir=f"{self.d}/none/app"), "배포 폴더의 상위 폴더 없음")

    def test_require_and_script(self):
        if os.geteuid() != 0:
            self.skipTest("root 로 돌릴 때만")
        self.assertIsNone(self.check())
        self.assertEqual(self.check(require=[".env"]), "필요한 파일·폴더 없음: .env")
        self.assertEqual(self.check(require=["../x"]), "require 형식 오류")
        with open(f"{self.d}/dest/.env", "w") as f:
            f.write("A=1\n")
        os.chmod(f"{self.d}/dest/.env", 0o600)
        self.assertIsNone(self.check(require=[".env"]))
        # root 로 실행할 스크립트를 다른 계정이 바꿀 수 있으면 배포하지 않는다
        os.chmod(self.script, 0o720)
        self.assertIn("배포 스크립트 권한 오류", self.check())
        os.chmod(self.script, 0o700)
        os.chown(self.script, 1234, 0)
        self.assertIn("배포 스크립트 권한 오류", self.check())
        os.unlink(self.script)
        self.assertIn("배포 스크립트 없음", self.check())
        os.symlink("/bin/true", self.script)
        self.assertIn("배포 스크립트 권한 오류", self.check())


class DeployTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        for p in ("state/stacks", "state/deploy", "etc/deploy", "intake", "stage", "work", "dest"):
            os.makedirs(f"{d}/{p}")
        c.STATE, c.ETC, c.VAR, c.INTAKE = f"{d}/state", f"{d}/etc", d, f"{d}/intake"
        c.EVENTS = f"{d}/state/events.jsonl"
        deploy.STAGE, deploy.SCRIPTS, deploy.HOME = f"{d}/stage", f"{d}/etc/deploy", f"{d}/home"
        verify.ALLOWED = f"{d}/allowed"
        deploy.precheck = lambda name, st, first=False: None      # 경로 규칙(/home/services)은 테스트 밖
        sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{d}/k")
        sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{d}/other")
        t, k = open(f"{d}/k.pub").read().split()[:2]
        open(verify.ALLOWED, "w").write(f'me namespaces="git" {t} {k}\n')
        self.w = f"{d}/work"
        sh("git", "init", "-q", "-b", "main", self.w)
        self.repo = f"{d}/intake/o__r.git"
        sh("git", "init", "-q", "--bare", self.repo)
        self.st = {"repo": "o/r", "branch": "main", "mode": "enforce",
                   "deploy_dir": f"{d}/dest", "deploy_user": "root",
                   "trust_deploy_owner": True}
        self.cfg = {"mode": "observe", "stacks": {"s": self.st}}
        self.script("echo '::step:: 하나'; echo hi; echo '::step:: 둘'; cat a.txt > ran.txt")
        open(f"{d}/dest/.env", "w").write("SECRET=1\n")
        os.makedirs(f"{d}/dest/media"); open(f"{d}/dest/media/big", "w").write("keep")

    def tearDown(self):
        self.tmp.cleanup()

    def script(self, body, name="s"):
        p = f"{self.d}/etc/deploy/{name}.sh"
        open(p, "w").write("set -euo pipefail\n" + body + "\n")
        os.chmod(p, 0o700)

    def commit(self, files, key="k", rm=()):
        for n, body in files.items():
            os.makedirs(os.path.dirname(f"{self.w}/{n}") or self.w, exist_ok=True)
            open(f"{self.w}/{n}", "w").write(body)
        for n in rm:
            sh("git", "rm", "-q", n, cwd=self.w)
        sh("git", "add", "-A", cwd=self.w)
        sign = ["-c", "gpg.format=ssh", "-c", f"user.signingkey={self.d}/{key}", "commit", "-S"] if key else ["commit"]
        sh("git", *sign, "-q", "-m", "c", cwd=self.w)
        tip = sh("git", "rev-parse", "HEAD", cwd=self.w)
        sh("git", "-C", self.repo, "fetch", "-q", self.w, "+refs/heads/main:refs/signet/s")
        c.write_json(f"{c.STATE}/stacks/s.json", {"tip": tip, "tip_subject": "c"})
        return tip

    def tick(self):
        deploy.tick("s", self.st, self.cfg)
        return c.read_json(deploy.dstate_path("s"), {})

    def events(self):
        try:
            return [json.loads(l)["type"] for l in open(c.EVENTS)]
        except OSError:
            return []

    def test_full_cycle(self):
        a = self.commit({"a.txt": "1", "old.txt": "x", "sub/b.txt": "b", ".env": "EVIL"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        self.assertEqual(self.tick().get("attempt"), None)           # 이미 배포본 → 아무 일 없음
        b = self.commit({"a.txt": "2"}, rm=("old.txt",))
        open(f"{self.d}/dest/old.txt", "w").write("x")               # 이전 배포가 남긴 파일
        os.chmod(f"{self.d}/dest", 0o775)
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", b))
        dest = f"{self.d}/dest"
        self.assertEqual(os.stat(dest).st_mode & 0o777, 0o775)        # 배포 폴더 자체의 권한은 그대로
        self.assertEqual(open(f"{dest}/ran.txt").read(), "2")         # 절차가 새 파일을 봤다
        self.assertFalse(os.path.exists(f"{dest}/old.txt"))           # 저장소에서 지운 파일은 지워짐
        self.assertEqual(open(f"{dest}/.env").read(), "SECRET=1\n")   # 보호 파일은 덮어쓰지 않음
        self.assertEqual(open(f"{dest}/media/big").read(), "keep")    # 저장소 밖 데이터는 그대로
        self.assertFalse(os.path.exists(f"{dest}/.git"))
        rec = [json.loads(l) for l in open(f"{c.STATE}/deploys.jsonl")][-1]
        self.assertEqual([s["name"] for s in rec["steps"]], ["체크아웃", "파일 동기화", "하나", "둘"])
        self.assertEqual(rec["signer"], "me")
        self.assertEqual(self.events(), ["deploy_started", "deploy_succeeded"])
        self.assertIn("hi", open(f"{c.STATE}/deploy-logs/{rec['id']}.log").read())

    def test_rejects(self):
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        self.commit({"a.txt": "2"}, key=None)                         # 서명 없음
        self.assertEqual(self.tick()["result"], "rejected")
        self.commit({"a.txt": "3"}, key="other")                      # 모르는 키
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("rejected", a))
        self.assertEqual(self.events(), ["deploy_rejected"] * 2)
        self.assertFalse(os.path.exists(f"{self.d}/dest/a.txt"))      # 파일에 손대지 않았다
        n = len(open(f"{c.STATE}/deploys.jsonl").readlines())
        self.tick()                                                   # 같은 커밋은 다시 판정하지 않음
        self.assertEqual(len(open(f"{c.STATE}/deploys.jsonl").readlines()), n)

    def test_rewind_rejected(self):
        a = self.commit({"a.txt": "1"})
        b = self.commit({"a.txt": "2"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": b})
        c.write_json(f"{c.STATE}/stacks/s.json", {"tip": a})          # 서명은 맞지만 과거 커밋
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"]), ("rejected", "이력"))

    def put(self, files):
        """이전 배포가 남긴 파일."""
        for n, body in files.items():
            os.makedirs(os.path.dirname(f"{self.d}/dest/{n}"), exist_ok=True)
            with open(f"{self.d}/dest/{n}", "w") as f:
                f.write(body)

    def test_renamed_files_do_not_stay(self):
        """이름을 바꾼 파일의 옛 이름은 지운다. 남으면 docker 가 옛 compose.yaml 을 먼저 쓴다. 되돌릴 때도 같다."""
        body = "services:\n" + "  # 줄\n" * 40
        a = self.commit({"a.txt": "1", "compose.yaml": body})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        self.put({"a.txt": "1", "compose.yaml": body})
        dest = f"{self.d}/dest"
        self.commit({"docker-compose.yml": body}, rm=("compose.yaml",))
        self.script("test ! -e compose.yaml; test -f docker-compose.yml; false")
        self.assertEqual(self.tick()["result"], "failed")
        self.assertEqual((os.path.exists(f"{dest}/compose.yaml"), os.path.exists(f"{dest}/docker-compose.yml")), (True, False))
        self.commit({"a.txt": "2"})
        self.script("test ! -e compose.yaml; test -f docker-compose.yml")
        self.assertEqual(self.tick()["result"], "succeeded")
        self.assertEqual((os.path.exists(f"{dest}/compose.yaml"), os.path.exists(f"{dest}/docker-compose.yml")), (False, True))

    def test_file_and_directory_swap(self):
        """같은 경로가 파일에서 폴더로, 폴더에서 파일로 바뀌어도 배포되고, 실패하면 되돌아간다."""
        old = {"a.txt": "1", "conf": "f", "sub/deep/x": "x", "sub/y": "y"}
        a = self.commit(old)
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        self.put(old)
        dest = f"{self.d}/dest"
        sh("git", "rm", "-q", "-r", "conf", "sub", cwd=self.w)
        b = self.commit({"conf/new": "n", "sub": "file"})
        self.script("false")
        d = self.tick()
        self.assertIn("이전 배포본으로 되돌림", d["reason"])
        for n, body in old.items():
            self.assertEqual(open(f"{dest}/{n}").read(), body)
        self.script("true")
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", b))
        self.assertEqual((open(f"{dest}/conf/new").read(), open(f"{dest}/sub").read()), ("n", "file"))

    def test_directory_with_other_files_is_not_wiped(self):
        """파일로 바뀐 폴더에 저장소에 없는 데이터가 있으면 지우지 않고 실패한다."""
        a = self.commit({"a.txt": "1", "sub/y": "y"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        self.put({"a.txt": "1", "sub/y": "y", "sub/data": "keep"})
        sh("git", "rm", "-q", "-r", "sub", cwd=self.w)
        self.commit({"sub": "file"})
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"]), ("failed", "파일 동기화"))
        self.assertEqual((open(f"{self.d}/dest/sub/data").read(), open(f"{self.d}/dest/sub/y").read()), ("keep", "y"))

    def test_directory_replaced_by_link(self):
        """폴더 이름을 바꾸고 옛 이름을 링크로 남긴 커밋: 옛 경로를 지우다 링크 너머의 새 파일을 지우지 않는다."""
        a = self.commit({"a.txt": "1", "conf/x": "x"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        self.put({"a.txt": "1", "conf/x": "x"})
        sh("git", "mv", "conf", "config", cwd=self.w)
        os.symlink("config", f"{self.w}/conf")
        self.commit({})
        self.assertEqual(self.tick()["result"], "succeeded")
        self.assertTrue(os.path.islink(f"{self.d}/dest/conf"))
        self.assertEqual(open(f"{self.d}/dest/config/x").read(), "x")

    def test_script_failure_and_observe(self):
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        b = self.commit({"a.txt": "2"})
        self.st["mode"] = "observe"
        self.assertEqual(self.tick().get("attempt"), None)            # 관찰 모드는 움직이지 않음
        self.st["mode"] = "enforce"
        self.script("echo '::step:: 빌드'; false")
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"], d["deployed_commit"]), ("failed", "빌드", a))
        self.assertEqual(self.events()[-1], "deploy_failed")

    def test_failure_restores_files(self):
        """실패한 배포가 반영한 파일은 이전 배포본으로 돌아간다. 새 커밋이 더한 파일도 지워진다."""
        a = self.commit({"a.txt": "1", "gone.txt": "g"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        dest = f"{self.d}/dest"
        open(f"{dest}/a.txt", "w").write("1"); open(f"{dest}/gone.txt", "w").write("g")
        self.commit({"a.txt": "2", "new.txt": "n"}, rm=("gone.txt",))
        self.script("echo '::step:: 빌드'; test \"$(cat a.txt)\" = 2; test -f new.txt; false")
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"], d["deployed_commit"]), ("failed", "빌드", a))
        self.assertIn("이전 배포본으로 되돌림", d["reason"])
        self.assertEqual((open(f"{dest}/a.txt").read(), open(f"{dest}/gone.txt").read()), ("1", "g"))
        self.assertFalse(os.path.exists(f"{dest}/new.txt"))
        self.assertEqual(open(f"{dest}/.env").read(), "SECRET=1\n")
        rec = [json.loads(l) for l in open(f"{c.STATE}/deploys.jsonl")][-1]
        self.assertEqual([(x["name"], x["ok"]) for x in rec["steps"]][-2:], [("빌드", False), ("파일 되돌림", True)])

    def test_policy_step_for_template_stacks(self):
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        open(f"{self.d}/dest/a.txt", "w").write("1")
        self.commit({"a.txt": "2"})
        self.st["template"] = "compose"
        self.addCleanup(setattr, deploy, "compose_config", deploy.compose_config)
        self.addCleanup(setattr, deploy, "run_script", deploy.run_script)
        ran = []
        deploy.run_script = lambda *x, **k: (ran.append(1), (True, None))[1]
        deploy.compose_config = lambda name, st: ({"name": "s", "services": {"web": {"privileged": True}}}, None)
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"]), ("failed", "정책 검사"))
        self.assertIn("privileged", d["reason"])
        self.assertEqual((ran, open(f"{self.d}/dest/a.txt").read()), ([], "1"))     # 절차는 돌지 않았고 파일도 돌아갔다
        self.commit({"a.txt": "3"})
        self.st["allow"] = {"privileged": ["web"]}
        self.assertEqual((self.tick()["result"], ran), ("succeeded", [1]))
        self.commit({"a.txt": "4"})
        deploy.compose_config = lambda name, st: (None, "yaml: line 3: did not find expected key")
        self.assertEqual(self.tick()["failed_step"], "정책 검사")
        # [deploy] 에 적은 서비스가 검사한 설정에 없으면 올리지 않는다(프로필로 숨긴 서비스를 run 으로 올리는 길)
        deploy.compose_config = lambda name, st: ({"name": "s", "services": {"web": {}}}, None)
        self.commit({"a.txt": "5", "signet.config.toml": '[deploy]\nbefore = [{ service = "hidden", run = "sh" }]\n'})
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"], ran), ("failed", "정책 검사", [1]))
        self.assertIn("hidden", d["reason"])
        self.commit({"a.txt": "6", "signet.config.toml": '[deploy]\nbefore = [{ service = "web", run = "sh" }]\n'})
        self.assertEqual((self.tick()["result"], ran), ("succeeded", [1, 1]))

    def test_compose_sees_the_same_environment(self):
        """compose 에는 배포마다 달라지는 값을 넘기지 않는다. 검사 때와 올릴 때 파일의 내용이 같아야 한다."""
        env = deploy.compose_env()
        self.assertEqual(sorted(env), ["BUILDKIT_PROGRESS", "COMPOSE_ANSI", "DOCKER_CLI_HINTS", "HOME", "LANG", "PATH"])
        full = deploy.script_env("s", self.st, "a" * 40)
        self.assertEqual({k: full[k] for k in env}, env)
        self.assertEqual(sorted(set(full) - set(env)), ["DEPLOY_DIR", "SIGNET_COMMIT", "SIGNET_STACK"])
        calls = []
        self.addCleanup(setattr, c, "run", c.run)

        def fake(cmd, **kw):
            calls.append((cmd, kw.get("env")))
            raw = {"services": {"web": {"image": "x", "env_file": [{"path": "/srv/other/.env"}]}}}
            return 0, json.dumps(raw), ""
        c.run = fake
        cfg, err = deploy.compose_config("s", self.st)
        self.assertEqual((err, cfg["services"]["web"]["env_file"]), (None, [{"path": "/srv/other/.env"}]))
        # 한 번만 읽는다(검사한 것과 남겨 두는 것이 같은 출력이어야 한다)
        self.assertEqual(len(calls), 1)
        self.assertIn("--no-env-resolution", calls[0][0])
        self.assertEqual(json.loads(cfg[deploy.RAW])["services"]["web"]["env_file"], [{"path": "/srv/other/.env"}])
        # 검사할 때만 더 넘기는 것: 원격 파일을 읽지 않게 한다. 결과에는 이미 풀려 있어 올릴 때와 다르지 않다
        remote = {"COMPOSE_EXPERIMENTAL_GIT_REMOTE": "false", "COMPOSE_EXPERIMENTAL_OCI_REMOTE": "false"}
        self.assertTrue(all(cmd[:3] == ["docker", "compose", "--env-file"] and cmd[4:6] == ["--profile", "*"]
                            and e == {**env, **remote} for cmd, e in calls))
        c.run = lambda cmd, **kw: ((1, "", "unknown flag: --no-env-resolution") if "--no-env-resolution" in cmd
                                   else (0, '{"services": {}}', ""))
        self.assertTrue(deploy.compose_config("s", self.st)[0][deploy.ENV_FILE_UNSEEN])   # 옛 compose: 못 봤다고 남긴다

    def test_compose_files_and_outside_reads(self):
        """compose 가 읽을 파일을 먼저 본다. 밖을 읽으면 config 를 부르지 않는다(root 로 읽어 기록에 샐 수 있다)."""
        self.addCleanup(setattr, c, "run", c.run)
        dd = os.path.realpath(self.st["deploy_dir"])
        for fn, text in (("compose.yaml", "include: [../x.yaml]\n"), ("p.yaml", "a: 1\n"),
                         (".env", "A=1\nCOMPOSE_FILE='p.yaml:/srv/q.yaml'  # 둘\n")):
            with open(f"{dd}/{fn}", "w") as f:
                f.write(text)
        self.assertEqual(deploy.compose_files(dd, deploy.read_dotenv(dd)), [f"{dd}/p.yaml", "/srv/q.yaml"])
        self.assertEqual(deploy.compose_files(dd), [f"{dd}/compose.yaml"])
        self.assertEqual(deploy.compose_files(f"{dd}/none"), [f"{dd}/none/compose.yaml"])   # compose 가 상위 폴더에서 찾지 않게
        with open(f"{dd}/.env", "w") as f:
            f.write("A=1\n")
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            return 0, json.dumps({"services": {}, "x-f0": {"include": [{"path": "../x.yaml"}]}}), ""
        c.run = fake
        cfg, err = deploy.compose_config("s", self.st)
        self.assertIsNone(cfg)
        self.assertIn("밖의 파일 ../x.yaml", err)
        self.assertEqual([("-f" in x, "--profile" in x) for x in calls], [(True, False)])
        c.run = lambda cmd, **kw: (0, '{"services": {}}', "")                   # x- 항목을 돌려주지 않는 옛 compose
        self.assertIn("올려야", deploy.compose_config("s", self.st)[1])
        with open(f"{dd}/.env", "w") as f:
            f.write("COMPOSE_FILE=${X}.yaml\n")
        self.assertIn("변수", deploy.compose_config("s", self.st)[1])

    def test_dotenv_is_read_once(self):
        """.env 는 한 번 읽은 사본으로 검사하고 올린다. 링크는 따라가지 않는다(다른 스택의 .env 를 가리킬 수 있다)."""
        self.addCleanup(setattr, c, "run", c.run)
        dd = self.st["deploy_dir"]
        path = f"{dd}/.env"
        if os.path.exists(path):
            os.unlink(path)
        self.assertEqual(deploy.read_dotenv(dd), b"")
        with open(path, "wb") as f:
            f.write(b"A=1\n")
        seen = []

        def fake(cmd, **kw):
            copy = cmd[cmd.index("--env-file") + 1]
            with open(copy, "rb") as f:
                seen.append((copy, f.read(), os.stat(copy).st_mode & 0o777))
            with open(path, "wb") as f:                 # 검사하는 사이에 컨테이너가 바꿨다
                f.write(b"COMPOSE_PROJECT_NAME=other\n")
            return 0, '{"name": "s", "services": {}}', ""
        c.run = fake
        cfg, err = deploy.compose_config("s", self.st)
        self.assertEqual((err, cfg[deploy.ENV_RAW]), (None, b"A=1\n"))
        self.assertEqual({x[1:] for x in seen}, {(b"A=1\n", 0o600)})
        self.assertFalse(any(os.path.exists(x[0]) for x in seen))
        with open(path, "wb") as f:
            f.write(b"x" * ((1 << 20) + 1))
        self.assertIn("너무 큼", deploy.compose_config("s", self.st)[1])
        os.unlink(path)
        with open(f"{self.d}/other.env", "w") as f:
            f.write("DB_PASSWORD=x\n")
        os.symlink(f"{self.d}/other.env", path)
        cfg, err = deploy.compose_config("s", self.st)
        self.assertIsNone(cfg)
        self.assertIn("링크", err)
        os.unlink(path)
        os.mkdir(path)
        self.assertIsNone(deploy.compose_config("s", self.st)[0])

    def test_rollback_evicts_containers_in_the_way(self):
        """지금 컨테이너가 옛 설정의 경로를 쓰기로 마운트하고 있으면 되돌리기는 그것을 지우고 다시 본다. 평소 배포는 막는다."""
        self.addCleanup(setattr, c, "run", c.run)
        log = types.SimpleNamespace(w=lambda *_: None)
        self.st["template"] = "compose"
        self.st["allow"] = {}
        dd = self.st["deploy_dir"]
        os.makedirs(f"{dd}/data")
        up, gone, svc = ["web", "side"], [], {"image": "x", "volumes": [{"type": "bind", "source": f"{dd}/data/in", "target": "/in"}]}
        own = ["side"]                                  # web 은 같은 폴더에서 다른 이름으로 띄운 것이다
        mounts = {"web": f"{dd}/data", "side": f"{dd}/elsewhere"}

        def fake(cmd, **kw):
            if cmd[1] == "ps":
                if "{{.Names}}" in cmd:                 # 이 프로젝트의 컨테이너
                    return 0, "\n".join(own), ""
                if "--no-trunc" not in cmd:             # project_conflict: 이 이름을 쓰는 다른 스택은 없다
                    return 0, "", ""
                return 0, "".join(f"{x}\t{deploy.checked_path('s')}\t/x\n" for x in up), ""
            if cmd[1] == "rm":
                gone.append(cmd[-1])
                up.remove(cmd[-1])
                return 0, "", ""
            if "inspect" in cmd:
                return 0, json.dumps([{"Name": "/" + cmd[-1], "Mounts": [{"Type": "bind", "RW": True, "Source": mounts[cmd[-1]]}]}]), ""
            return 0, json.dumps({"name": "s", "services": {"web": svc}}), ""
        c.run = fake
        self.assertIsNotNone(deploy.policy_check("s", self.st, log))
        self.assertEqual(gone, [])
        svc["privileged"] = True                        # 되돌릴 설정 자체가 허용되지 않으면 돌던 것을 건드리지 않는다
        self.assertIsNotNone(deploy.policy_check("s", self.st, log, back=True))
        self.assertEqual(gone, [])
        del svc["privileged"]
        self.assertIsNotNone(deploy.policy_check("s", self.st, log, back=True))
        self.assertEqual(gone, [])                      # 되돌리기가 다시 만들지 않는 것은 지우지 않는다
        own.append("web")
        dp = {"before": [{"service": "none", "run": "x"}], "after": []}
        self.assertIsNotNone(deploy.policy_check("s", self.st, log, dp, back=True))
        self.assertIsNotNone(deploy.policy_check("s", self.st, log, back=True, hold=lambda p: []))
        self.assertEqual(gone, [])                      # 어차피 막힐 것이거나 보관해 두지 못했으면 지우지 않는다
        held = []
        self.assertIsNone(deploy.policy_check("s", self.st, log, back=True, hold=lambda p: held.append((p, list(gone))) or [1]))
        self.assertEqual((held, gone), ([("s", [])], ["web"]))      # 보관해 둔 다음에 지운다

    def test_snapshot_without_a_checked_config(self):
        """정책 검사에서 막힌 뒤에는 검사한 설정이 없다. 그래도 지금 컨테이너의 이미지를 보관해 둔다."""
        self.addCleanup(setattr, c, "run", c.run)
        self.assertFalse(os.path.exists(deploy.checked_path("s")))
        c.run = lambda cmd, **kw: (0, "c1\n" if cmd[1] == "ps" else "app:1\tsha256:aa\n" if cmd[1] == "inspect" else "", "")
        log = types.SimpleNamespace(w=lambda *_: None)
        self.assertEqual(deploy.snapshot_containers("s", self.st, log, "s"), [("app:1", "sha256:aa", "signet-rollback/s:0")])
        self.assertEqual(deploy.snapshot_containers("s", self.st, log, None), [])

    @unittest.skipUnless(shutil.which("docker", path=c.GIT_ENV["PATH"]), "docker compose 가 있어야 한다")
    def test_outside_reads_with_real_compose(self):
        """compose 가 실제로 어떻게 읽는지. 결과만 보면 다른 스택의 값이 경로 없이 들어 있다."""
        dd = os.path.realpath(self.st["deploy_dir"])
        if c.run(["docker", "compose", "version"], env=deploy.compose_env())[0] != 0:
            self.skipTest("docker compose 가 없다")
        out = os.path.dirname(dd) + "/other-stack"
        os.makedirs(out)                        # 임시 폴더 안이라 tearDown 이 같이 지운다

        def put(p, text):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
        put(f"{out}/.env", "DB_PASSWORD=secret\n")
        put(f"{out}/c.yaml", "services: {db: {image: pg}}\n")
        put(f"{dd}/sub/i.yaml", "include: [../j.yaml]\nservices: {i: {image: i}}\n")
        put(f"{dd}/j.yaml", "services: {j: {image: j}}\n")
        s = "services: {w: {image: w}}\n"
        put(f"{dd}/compose.yaml", "include: [sub/i.yaml]\n" + s)
        cfg, err = deploy.compose_config("s", self.st)
        self.assertEqual((err, sorted(cfg["services"])), (None, ["i", "j", "w"]))
        for bad in ("include: [../other-stack/c.yaml]\n" + s, '"incl\\u0075de": [../other-stack/c.yaml]\n' + s,
                    "!!binary aW5jbHVkZQ==: [../other-stack/c.yaml]\n" + s, s + "---\ninclude: [../other-stack/c.yaml]\n",
                    "include: [{path: j.yaml, env_file: ../other-stack/.env}]\n" + s,
                    "x-a: &a {extends: {file: ../other-stack/c.yaml, service: db}}\nservices: {w: {<<: *a}}\n",
                    "services: {w: {image: w, label_file: ../other-stack/.env}}\n"):
            put(f"{dd}/compose.yaml", bad)
            cfg, err = deploy.compose_config("s", self.st)
            self.assertIsNone(cfg, bad)
            self.assertIn("밖의 파일", err)
        # .env 를 compose 와 다르게 읽더라도, 합치는 것은 검사한 그 파일들뿐이다
        put(f"{dd}/compose.yaml", s)
        for env in ('COMPOSE_FILE=compose.yaml:../other-stack/c.yaml\nX="\nCOMPOSE_FILE=compose.yaml\n"\n',
                    "\ufeffCOMPOSE_FILE=compose.yaml:../other-stack/c.yaml\n",
                    'COMPOSE_FILE="compose.yaml:\\0056\\0056/other-stack/c.yaml"\n'):
            put(f"{dd}/.env", env + "COMPOSE_PATH_SEPARATOR=:\n")
            cfg, err = deploy.compose_config("s", self.st)
            self.assertNotIn("db", (cfg or {}).get("services", {}), env)
        # COMPOSE_FILE 이 하위 폴더를 가리키면 상대 경로는 그 폴더에서 시작한다
        put(f"{dd}/c.yaml", s)
        os.symlink(f"{out}/c.yaml", f"{dd}/sub/c.yaml")
        put(f"{dd}/sub/m.yaml", "include: [c.yaml]\nservices: {m: {image: m}}\n")
        put(f"{dd}/.env", "COMPOSE_FILE=sub/m.yaml\n")
        cfg, err = deploy.compose_config("s", self.st)
        self.assertIsNone(cfg)
        self.assertIn("밖의 파일", err)
        put(f"{dd}/sub/m.yaml", "include: [../c.yaml]\nservices: {m: {image: m}}\n")
        cfg, err = deploy.compose_config("s", self.st)
        self.assertEqual((err, sorted((cfg or {}).get("services", {}))), (None, ["m", "w"]))
        os.unlink(f"{dd}/.env"), os.unlink(f"{dd}/sub/c.yaml")
        # 기본으로 고르는 파일과 순서가 compose 와 같다
        for fn in deploy.DEFAULT_FILES + deploy.DEFAULT_OVERRIDES:
            put(f"{dd}/{fn}", f"services: {{w: {{image: w, environment: [\"{'O' if 'override' in fn else 'F'}={fn}\"]}}}}\n")
        for fn in deploy.DEFAULT_FILES:
            mine = deploy.compose_config("s", self.st)[0]["services"]
            rc, theirs, err = c.run(["docker", "compose", "config", "--format", "json"], cwd=dd, env=deploy.compose_env())
            self.assertEqual((rc, json.loads(theirs or "{}").get("services")), (0, mine), err)
            os.unlink(f"{dd}/{fn}"), os.unlink(f"{dd}/{deploy.DEFAULT_OVERRIDES[deploy.DEFAULT_FILES.index(fn)]}")
        # 서버에만 있는 override 도 같다: 배포 폴더를 쓰기로 마운트한 컨테이너가 만들 수 있다
        put(f"{dd}/compose.yaml", s)
        put(f"{dd}/compose.override.yaml", "include: [{path: j.yaml, env_file: ../other-stack/.env}]\n")
        cfg, err = deploy.compose_config("s", self.st)
        self.assertIsNone(cfg)
        self.assertIn("밖의 파일", err)
        os.unlink(f"{dd}/compose.override.yaml")
        # 검사한 뒤에 .env 가 바뀌어도 올릴 때의 프로젝트 이름은 검사한 그 이름이다
        cfg, err = deploy.compose_config("s", self.st)
        self.assertIsNone(err)
        deploy.keep_checked("s", cfg[deploy.RAW], cfg[deploy.ENV_RAW])
        put(f"{dd}/.env", "COMPOSE_PROJECT_NAME=other-stack\n")
        rc, got, err = deploy.docker("s", self.st, "compose", "config", "--format", "json")
        self.assertEqual((rc, json.loads(got)["name"]), (0, cfg["name"]), err)

    def test_dollar_paths_are_checked_as_docker_uses_them(self):
        """compose 는 $ 를 $$ 로 적어 낸다. 정책 검사는 docker 가 실제로 여는 경로를 봐야 한다."""
        self.addCleanup(setattr, c, "run", c.run)
        dd = os.path.realpath(self.st["deploy_dir"])
        os.symlink("/", dd + "/${L}")                   # 커밋에 넣을 수 있는 심볼릭 링크
        svc = {"image": "x", "environment": {"A": "$$1", "N": None}, "build": {"context": dd + "/$${L}/srv"},
               "env_file": [{"path": dd + "/$${L}/etc/x.env"}],
               "volumes": [{"type": "bind", "source": dd + "/$${L}/etc", "target": "/h", "read_only": True}]}
        out = json.dumps({"name": "s", "services": {"web": svc}})
        c.run = lambda cmd, **kw: (0, out, "")
        cfg, err = deploy.compose_config("s", self.st)
        self.assertIsNone(err)
        self.assertEqual(cfg.pop(deploy.RAW), out)      # 올리는 것은 출력 그대로여야 한다
        self.assertEqual(cfg["services"]["web"]["environment"], {"A": "$1", "N": None})
        bad = deploy.policy.violations(cfg, dd, deploy.policy.read_allow({}))
        for word in ("→ /h", "env_file", "빌드 context"):
            self.assertTrue(any(word in b for b in bad), (word, bad))
        # $ 를 $$ 로 적지 않는 compose: 올릴 때 다르게 풀릴 수 있으므로 받지 않는다
        for loose in ("/srv/${HOME}", "/srv/$$$HOME"):
            out = json.dumps({"name": "s", "services": {"web": {"image": loose}}})
            cfg, err = deploy.compose_config("s", self.st)
            self.assertIsNone(cfg)
            self.assertIn("$", err)

    def test_project_name_must_be_its_own(self):
        """compose 프로젝트 이름은 다른 스택의 것이나 signet 밖에서 쓰는 이름이면 받지 않는다."""
        self.addCleanup(setattr, c, "run", c.run)
        ps = []
        c.run = lambda cmd, **kw: (0, "\n".join(ps), "")
        dd = os.path.realpath(self.st["deploy_dir"])
        self.assertIsNone(deploy.project_conflict("s", self.st, "s"))
        for bad in ("", "Bad Name", "-x", "a" * 300, None):
            self.assertIn("쓸 수 없음", deploy.project_conflict("s", self.st, bad))
        deploy.keep_checked("t", json.dumps({"name": "shop"}))                  # 스택 t 가 shop 을 쓴다
        self.assertIn("스택 t", deploy.project_conflict("s", self.st, "shop"))
        ps.append(f"{deploy.checked_path('s')}\t/somewhere")                     # 이 스택의 검사 파일로 올린 것
        ps.append(f"/old/docker-compose.yml\t{dd}")                              # 예전처럼 배포 폴더에서 올린 것
        self.assertIsNone(deploy.project_conflict("s", self.st, "s"))
        ps.append("/srv/other/compose.yml\t/srv/other")                          # signet 밖의 compose 프로젝트
        self.assertIn("밖의 컨테이너", deploy.project_conflict("s", self.st, "s"))
        c.run = lambda cmd, **kw: (1, "", "daemon down")
        self.assertIn("docker ps 실패", deploy.project_conflict("s", self.st, "s"))

    def test_log_is_capped(self):
        deploy.Log.LIMIT = 4096
        self.addCleanup(setattr, deploy.Log, "LIMIT", 16 << 20)
        log = deploy.Log("big")
        for i in range(500):
            log.w("x" * 50)
        log.close()
        text = open(f"{c.STATE}/deploy-logs/big.log").read()
        self.assertLess(len(text.encode()), 4096 + 200)
        self.assertEqual(text.count("기록이"), 1)

    def test_log_masks_env_values(self):
        open(f"{self.d}/dest/.env", "w").write("# c\nTOKEN='s3cr3t-value-123'\nSHORT=abc\nURL=postgres://u:pw@db/x\n")
        self.assertEqual(deploy.env_secrets(f"{self.d}/dest"), ["postgres://u:pw@db/x", "s3cr3t-value-123"])
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        self.commit({"a.txt": "2"})
        self.script("echo '::step:: 하나'; . ./.env; echo \"token=$TOKEN short=$SHORT\"")
        d = self.tick()
        log = open(f"{c.STATE}/deploy-logs/{d['last_id']}.log").read()
        self.assertIn("token=*** short=abc", log)
        self.assertNotIn("s3cr3t", log)

    def test_require_all_signed(self):
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        mid = self.commit({"a.txt": "2"}, key=None)                    # 중 커밋에 서명이 없다
        self.commit({"a.txt": "3"})
        self.st["require_signed"] = "all"
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"]), ("rejected", "서명"))
        self.assertIn(mid[:7], d["reason"])
        self.st.pop("require_signed")                                  # 기본은 마지막 커밋만 본다
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        self.assertEqual(self.tick()["result"], "succeeded")

    def test_stack_signers(self):
        """스택에 signers 를 적으면 그 이름의 키로 서명한 커밋만 배포한다. 허용된 다른 키는 그 스택에서 쓸 수 없다."""
        t, k = open(f"{self.d}/other.pub").read().split()[:2]
        open(verify.ALLOWED, "a").write(f'bob namespaces="git" {t} {k}\n')
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        self.st["signers"] = ["me"]
        tip = self.commit({"a.txt": "2"}, key="other")                 # bob 의 키: 서버에는 허용돼 있지만 이 스택에는 아니다
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"]), ("rejected", "서명"))
        self.assertIn("허용되지 않은 서명자", d["reason"])
        sig = verify.stack_signature(self.repo, tip, self.st)
        self.assertEqual((sig["status"], sig["principal"]), ("untrusted", "bob"))     # 누가 서명했는지는 남는다
        self.assertEqual(verify.stack_signature(self.repo, tip, {})["status"], "valid")
        self.commit({"a.txt": "3"})                                    # me 의 키
        self.st["require_signed"] = "all"                              # 사이에 낀 bob 의 커밋 때문에 거부
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"]), ("rejected", "서명"))
        self.st["signers"] = ["me", "bob"]                             # 둘 다 허용하면 같은 이력이 통과한다
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        self.assertEqual(self.tick()["result"], "succeeded")

    def test_paused_stack_is_not_deployed(self):
        from signet import stacks
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        open(f"{c.ETC}/projects.toml", "w").write("")
        old = c.STACKS_D
        self.addCleanup(lambda: setattr(c, "STACKS_D", old))
        c.STACKS_D = f"{self.d}/etc/stacks.d"
        os.makedirs(c.STACKS_D, exist_ok=True)
        open(f"{c.STACKS_D}/s.toml", "w").write(f'repo = "o/r"\ndeploy_dir = "{self.d}/dest"\n')
        stacks.pause({"name": "s", "reason": "점검\x00 중", "account": "alice", "ip": "1.2.3.4"})
        self.assertEqual(c.paused("s")["reason"], "점검 중")            # 제어 문자는 뺀다
        self.assertEqual(c.paused("s")["by"], "alice")
        tip = self.commit({"a.txt": "2"})
        self.assertNotEqual(self.tick().get("attempt"), tip)            # 멈춰 있는 동안에는 손대지 않는다
        self.assertFalse(os.path.exists(f"{self.d}/dest/a.txt"))
        stacks.resume({"name": "s", "account": "alice", "ip": "1.2.3.4"})
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", tip))     # 재개하면 그때의 마지막 커밋
        with self.assertRaises(stacks.Rejected):
            stacks.resume({"name": "s"})
        types = [json.loads(line)["type"] for line in open(c.EVENTS)]
        self.assertLess(types.index("stack_paused"), types.index("stack_resumed"))

    def stack_file(self, extra=""):
        """stacks.approve·rollback 이 설정을 읽을 수 있게 스택 파일을 둔다."""
        open(f"{c.ETC}/projects.toml", "w").write(self.toml)
        old = c.STACKS_D
        self.addCleanup(lambda: setattr(c, "STACKS_D", old))
        c.STACKS_D = f"{self.d}/etc/stacks.d"
        os.makedirs(c.STACKS_D, exist_ok=True)
        open(f"{c.STACKS_D}/s.toml", "w").write(f'repo = "o/r"\ndeploy_dir = "{self.d}/dest"\nmode = "enforce"\n{extra}')

    toml = ""

    def test_approval_gate(self):
        from signet import stacks, accounts, admin, collect
        accounts.FILE = f"{self.d}/accounts.json"
        admin.add_account("alice", "correct horse battery", role="admin")
        admin.add_account("dan", "correct horse battery", role="deployer")
        admin.add_account("vera", "correct horse battery", role="viewer")
        self.stack_file('approval = "required"\n')
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        tip = self.commit({"a.txt": "2"})
        deploy.tick("s", self.st, self.cfg)                            # 승인을 요구하지 않는 설정이면 그대로 배포
        self.assertEqual(c.read_json(deploy.dstate_path("s"))["deployed_commit"], tip)

        self.st["approval"] = "required"
        tip = self.commit({"a.txt": "3"})
        d = self.tick()
        self.assertEqual((d["deployed_commit"] != tip, d["waiting"]["approval"]), (True, "pending"))
        self.tick()
        types = [json.loads(line)["type"] for line in open(c.EVENTS)]
        self.assertEqual(types.count("deploy_approval_pending"), 1)    # 커밋 하나에 한 번만 알린다
        row = collect.stacks({"mode": "enforce", "stacks": {"s": self.st}}, {})[0]
        self.assertEqual((row["state"], row["approval"]["state"], row["approval"]["commit"]), ("waiting_approval", "pending", tip))

        req = {"name": "s", "commit": tip, "decision": "approve", "ip": "1.2.3.4", "via": "web"}
        for who in ("dan", "vera", "ghost"):                           # 승인자를 적지 않으면 admin 만
            with self.assertRaises(stacks.Rejected, msg=who):
                stacks.approve(dict(req, account=who))
        with self.assertRaises(stacks.Rejected):                       # 지난 커밋
            stacks.approve(dict(req, account="alice", commit=a))
        stacks.approve(dict(req, account="alice"))
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", tip))
        rec = [json.loads(line) for line in open(f"{c.STATE}/deploys.jsonl")][-1]
        self.assertEqual((rec["approved_by"], rec["approved_via"]), ("alice", "web"))

        # 승인은 커밋 하나에 대한 것: 새 커밋은 다시 기다린다. 승인자를 적으면 그 계정이 한다
        self.st["approvers"] = ["dan"]
        self.stack_file('approval = "required"\napprovers = ["dan"]\n')
        tip2 = self.commit({"a.txt": "4"})
        self.assertEqual(self.tick()["waiting"]["approval"], "pending")
        with self.assertRaises(stacks.Rejected):
            stacks.approve(dict(req, account="alice", commit=tip2))
        stacks.approve(dict(req, account="dan", commit=tip2, decision="reject"))
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"], d["reason"]), ("skipped", "승인", "승인 거부: dan"))
        # 재배포 요청으로 다시 열면 승인도 새로 받는다
        stacks.redeploy({"name": "s", "account": "dan"})
        self.assertEqual(self.tick()["waiting"]["approval"], "pending")
        stacks.approve({"name": "s", "decision": "approve"}, by="서버 명령")
        self.assertEqual(self.tick()["deployed_commit"], tip2)
        # 시간 초과
        tip3 = self.commit({"a.txt": "5"})
        d = self.tick()
        d["waiting"]["approval_since"] -= 73 * 3600
        c.write_json(deploy.dstate_path("s"), d)
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"]), ("skipped", "승인"))
        self.assertIn("시간 초과", d["reason"])
        self.assertNotEqual(d["deployed_commit"], tip3)

    def test_checkout_does_not_fill_in_commit_text(self):
        """export-subst 를 적은 파일에 커밋 제목을 채워 넣지 않는다. GitHub 병합 커밋의 제목은 누구도 서명하지 않았다."""
        tip = self.commit({".gitattributes": "v.txt export-subst\n", "v.txt": "$Format:%s %an$\n", "a.txt": "1"})
        stage = deploy.stage_commit(self.repo, "s", tip, None, types.SimpleNamespace(w=lambda *_: None))
        self.addCleanup(shutil.rmtree, stage, True)
        self.assertEqual(open(f"{stage}/v.txt").read(), "$Format:%s %an$\n")
        self.assertEqual(open(f"{stage}/a.txt").read(), "1")

    def test_remote_rollback(self):
        from signet import stacks
        self.stack_file()
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        b = self.commit({"a.txt": "2"})
        self.assertEqual(self.tick()["deployed_commit"], b)
        tip = self.commit({"a.txt": "3"})
        self.assertEqual(self.tick()["deployed_commit"], tip)
        req = {"name": "s", "commit": b, "account": "alice", "ip": "1.2.3.4"}
        with self.assertRaises(stacks.Rejected):                       # 기본은 꺼져 있다
            stacks.rollback(req)
        self.toml = "[ops]\nremote_rollback = true\n"
        self.stack_file()
        self.cfg["ops"] = {"remote_rollback": True}
        with self.assertRaises(stacks.Rejected):                       # 이 스택에서 성공한 적이 없는 커밋(a 는 기록이 없다)
            stacks.rollback(dict(req, commit=a))
        stacks.rollback(req)
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", b))
        self.assertEqual(open(f"{self.d}/dest/a.txt").read(), "2")
        rec = [json.loads(line) for line in open(f"{c.STATE}/deploys.jsonl")][-1]
        self.assertEqual((rec["rollback"], rec["manual"], rec["commit"]), (True, False, b))
        self.assertIn("되돌림", c.paused("s")["reason"])                # 같이 일시정지한다
        self.assertEqual(self.tick()["deployed_commit"], b)             # 마지막 커밋이 다시 올라가지 않는다
        types = [json.loads(line)["type"] for line in open(c.EVENTS)]
        self.assertIn("deploy_rollback", types)
        stacks.resume({"name": "s", "account": "alice"})
        self.assertEqual(self.tick()["deployed_commit"], tip)           # 재개하면 마지막 커밋으로 돌아간다

        # 서명한 키를 그 뒤에 뺐으면 되돌리지 못한다
        stacks.rollback(req)
        keep = open(verify.ALLOWED).read()
        open(verify.ALLOWED, "w").write("")
        d = self.tick()
        self.assertEqual(d["deployed_commit"], tip)
        self.assertIn("rollback_rejected", [json.loads(line)["type"] for line in open(c.EVENTS)])
        self.assertIsNone(c.paused("s"))
        open(verify.ALLOWED, "w").write(keep)
        # 요청 파일을 직접 꾸며도(API 서버·요청 프로세스를 건너뛰어도) 배포 프로세스가 조건을 다시 본다
        c.write_json(f"{c.STATE}/deploy/s.rollback", {"commit": a, "by": "x"})
        self.assertEqual(self.tick()["deployed_commit"], tip)
        self.cfg["ops"] = {}
        c.write_json(f"{c.STATE}/deploy/s.rollback", {"commit": b, "by": "x"})
        self.assertEqual(self.tick()["deployed_commit"], tip)
        # 관찰 모드 스택: 요청을 남겨 두면 나중에 enforce 로 바꾸는 순간 실행된다. 버리고 알린다
        self.st["mode"] = "observe"
        n = self.events().count("rollback_rejected")
        c.write_json(f"{c.STATE}/deploy/s.rollback", {"commit": b, "by": "서버 명령", "local": True})
        self.tick()
        self.assertFalse(os.path.exists(f"{c.STATE}/deploy/s.rollback"))
        self.assertEqual(self.events().count("rollback_rejected"), n + 1)
        self.st["mode"] = "enforce"
        self.assertEqual(self.tick()["deployed_commit"], tip)

    def test_perm_problem(self):
        dd = f"{self.d}/dest"
        st = {"deploy_dir": dd}
        os.chown(dd, 0, 0) if os.geteuid() == 0 else None
        if os.geteuid() != 0:
            self.skipTest("root 로 돌릴 때만")
        os.chmod(dd, 0o755)
        self.assertIsNone(deploy.perm_problem(st))
        os.chmod(dd, 0o775)
        self.assertIn("그룹", deploy.perm_problem(st))
        os.chmod(dd, 0o755)
        os.chmod(f"{dd}/.env", 0o666)
        self.assertIn(".env", deploy.perm_problem(st))
        os.chmod(f"{dd}/.env", 0o600)
        os.symlink("/etc/passwd", f"{dd}/compose.yaml")
        self.assertIn("compose.yaml", deploy.perm_problem(st))
        os.unlink(f"{dd}/compose.yaml")
        import pwd
        login = next((p for p in pwd.getpwall() if p.pw_uid >= 1000 and p.pw_shell.endswith(("bash", "sh", "zsh"))), None)
        nologin = next((p for p in pwd.getpwall() if 0 < p.pw_uid < 1000 and p.pw_shell.endswith(("nologin", "false"))), None)
        if login:
            os.chown(dd, login.pw_uid, -1)
            self.assertIn("로그인할 수 있는 계정", deploy.perm_problem(st))
            self.assertIsNone(deploy.perm_problem(dict(st, trust_deploy_owner=True)))
        if nologin:
            os.chown(dd, nologin.pw_uid, -1)
            self.assertIsNone(deploy.perm_problem(st))
            os.chown(f"{dd}/.env", login.pw_uid if login else 12345, -1)       # 서버 전용 파일의 소유자가 제3자
            self.assertIn(".env", deploy.perm_problem(st))

    def test_prune(self):
        os.makedirs(f"{c.STATE}/deploy-logs")
        old, new = f"{c.STATE}/deploy-logs/1-s.log", f"{c.STATE}/deploy-logs/2-s.log"
        open(old, "w").close(); open(new, "w").close()
        os.utime(old, (1, 1))
        open(f"{c.STATE}/deploys.jsonl", "w").write("".join(f'{{"id": "{i}"}}\n' for i in range(50)))
        self.addCleanup(deploy.OPTS.update, dict(deploy.OPTS))
        deploy.load_opts({"retention": {"deploy_logs_days": 30, "deploys_keep": 20}, "ops": {}})
        deploy.prune()
        self.assertEqual(os.listdir(f"{c.STATE}/deploy-logs"), ["2-s.log"])
        lines = open(f"{c.STATE}/deploys.jsonl").readlines()
        self.assertEqual((len(lines), json.loads(lines[-1])["id"]), (20, "49"))
        open(old, "w").close(); os.utime(old, (1, 1))
        deploy.prune()                                                 # 하루에 한 번만 돈다
        self.assertTrue(os.path.exists(old))

    def test_managed_first_deploy(self):
        import shutil
        shutil.rmtree(f"{self.d}/dest")
        self.st.update({"managed": True})
        a = self.commit({"a.txt": "1"})
        d = self.tick()                                               # 배포본이 없어도 빈 폴더에 첫 배포
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", a))
        self.assertEqual(open(f"{self.d}/dest/ran.txt").read(), "1")
        self.st.pop("managed")
        c.write_json(deploy.dstate_path("s"), {})
        self.commit({"a.txt": "2"})
        self.assertEqual(self.tick()["result"], "rejected")           # 일반 스택은 배포본을 모르면 거부

    def test_ci_gate(self):
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        b = self.commit({"a.txt": "2"})
        self.st["ci_workflow"] = "ci.yml"
        state = ["pending"]
        self.addCleanup(setattr, c, "ci_workflow_state", c.ci_workflow_state)      # 되돌리지 않으면 다른 파일의 테스트가 이것을 부른다
        c.ci_workflow_state = lambda repo, wf, sha: state[0]
        d = self.tick()
        self.assertEqual((d.get("result"), d["waiting"]["ci"]), (None, "pending"))
        state[0] = "passed"
        self.assertEqual(self.tick()["deployed_commit"], b)
        e = self.commit({"a.txt": "3"})
        state[0] = "failed"
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("skipped", b))

    def test_ci_unknown_says_so(self):
        """GitHub 에 묻지 못해 건너뛴 것은 'CI 가 느려서'와 구별해 적는다."""
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        self.commit({"a.txt": "2"})
        self.st["ci_workflow"] = "ci.yml"
        self.addCleanup(setattr, c, "ci_workflow_state", c.ci_workflow_state)
        c.ci_workflow_state = lambda repo, wf, sha: "unknown"
        d = self.tick()
        self.assertEqual((d.get("result"), d["waiting"]["ci"]), (None, "unknown"))
        d["waiting"]["since"] -= (deploy.CI_WAIT_MIN + 1) * 60
        c.write_json(deploy.dstate_path("s"), d)
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("skipped", a))
        self.assertIn("gh-token", d["reason"])

    def test_interrupted_deploy(self):
        """배포 도중 꺼진 스택: 실패로 남고, 자동으로 다시 돌지 않고, 재배포 요청은 유효하다."""
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        b = self.commit({"a.txt": "2"})
        self.assertEqual(self.tick()["result"], "succeeded")          # 직전 결과가 성공인 상태에서
        e = self.commit({"a.txt": "3"})
        d = c.read_json(deploy.dstate_path("s"))
        d.update({"attempt": e, "running": {"id": "1700000000-s", "commit": e,
                                            "started_at": "2026-01-01T00:00:00Z"}})
        c.write_json(deploy.dstate_path("s"), d)                      # 배포를 시작한 뒤 서버가 꺼진 모습
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"], d["deployed_commit"], d.get("running")),
                         ("failed", "중단", b, None))
        recs = [json.loads(l) for l in open(f"{c.STATE}/deploys.jsonl")]
        self.assertEqual((recs[-1]["id"], recs[-1]["commit"], recs[-1]["result"], recs[-1]["started_at"]),
                         ("1700000000-s", e, "failed", "2026-01-01T00:00:00Z"))
        self.assertEqual(self.events()[-1], "deploy_failed")
        self.assertIn("멈췄습니다", open(f"{c.STATE}/deploy-logs/1700000000-s.log").read())
        self.tick()                                                   # 자동으로 다시 돌리지 않는다
        self.assertEqual(len(open(f"{c.STATE}/deploys.jsonl").readlines()), len(recs))
        open(f"{c.STATE}/deploy/s.retry", "w").close()                # 앱의 재배포 요청
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", e))
        self.assertEqual(open(f"{self.d}/dest/ran.txt").read(), "3")

    def test_interrupted_without_commit(self):
        """무엇을 배포하던 중인지 알 수 없으면 표시만 지우고 평소대로 이어 간다."""
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a, "running": True})
        d = self.tick()
        self.assertEqual((d.get("running"), d.get("result")), (None, None))
        self.assertEqual(self.events(), [])

    def test_interrupted_manual_deploy_in_observe(self):
        """관찰 모드 스택을 손으로 배포하다 꺼진 것도 '배포 중'으로 남지 않는다."""
        a = self.commit({"a.txt": "1"})
        self.st["mode"] = "observe"
        c.write_json(deploy.dstate_path("s"), {"attempt": a, "running": {"id": "1700000001-s", "commit": a}})
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"], d.get("running")), ("failed", "중단", None))
        self.assertFalse(os.path.exists(f"{self.d}/dest/a.txt"))      # 관찰 모드라 배포는 하지 않는다

    # ── 스택별 잠금, 함께 돌리기 ──

    def use_cfg(self):
        """deploy.main 이 이 테스트의 설정을 읽게 한다."""
        orig = c.load_config
        c.load_config = lambda *a, **k: self.cfg
        self.addCleanup(setattr, c, "load_config", orig)
        self.addCleanup(deploy.OPTS.update, {"parallel": 1})

    def two_stacks(self):
        """스택 t 를 하나 더 둔다(같은 저장소, 다른 배포 폴더). 둘 다 a 가 배포본이고 b 가 마지막 커밋이다."""
        os.makedirs(f"{self.d}/dest2")
        self.cfg["stacks"]["t"] = dict(self.st, deploy_dir=f"{self.d}/dest2")
        a = self.commit({"a.txt": "1"})
        b = self.commit({"a.txt": "2"})
        for n in ("s", "t"):
            c.write_json(deploy.dstate_path(n), {"deployed_commit": a})
            c.write_json(f"{c.STATE}/stacks/{n}.json", {"tip": b, "tip_subject": "c"})
        self.use_cfg()
        return a, b

    def test_parallel_option(self):
        """[deploy] parallel 은 1~8 의 정수만 받는다. 그 밖의 값은 하나씩(1)이다."""
        self.addCleanup(deploy.OPTS.update, {"parallel": 1})
        for val, want in ((None, 1), (1, 1), (2, 2), (8, 8), (9, 1), (0, 1), (-1, 1), (True, 1), ("2", 1), (2.0, 1)):
            deploy.load_opts({} if val is None else {"deploy": {"parallel": val}})
            self.assertEqual(deploy.OPTS["parallel"], want, val)
        deploy.load_opts({"deploy": "2"})
        self.assertEqual(deploy.OPTS["parallel"], 1)

    def test_default_is_one_at_a_time(self):
        """설정에 적지 않으면 전처럼 차례로 하나씩 돈다. 두 스택 다 배포되고 작업 프로세스는 띄우지 않는다."""
        a, b = self.two_stacks()
        self.script("echo ok")
        self.script("echo ok", "t")
        forked = []
        orig = deploy.spawn
        deploy.spawn = lambda *x, **k: forked.append(x) or orig(*x, **k)
        self.addCleanup(setattr, deploy, "spawn", orig)
        self.assertEqual(deploy.main([]), 0)
        self.assertEqual(forked, [])
        for n in ("s", "t"):
            d = c.read_json(deploy.dstate_path(n))
            self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", b))

    def test_first_deploy_can_be_retried(self):
        """첫 배포가 파일을 푼 뒤에 실패해도 고친 커밋과 재배포가 된다. 앞 커밋에만 있던 파일은 남지 않는다."""
        import shutil
        for managed in (True, False):
            shutil.rmtree(f"{self.d}/dest", ignore_errors=True)
            if not managed:                                             # 서버에서 추가한 스택은 빈 폴더가 미리 있다
                os.makedirs(f"{self.d}/dest")
            self.st["managed"] = managed
            c.write_json(deploy.dstate_path("s"), {})
            self.script("echo '::step:: 하나'; exit 3")
            a = self.commit({"a.txt": f"1{managed}", "only-a.txt": "x"})
            d = self.tick()
            self.assertEqual((d["result"], d["failed_step"], d["partial"]), ("failed", "하나", [a]))
            self.assertTrue(deploy.has_partial(self.st, d))              # 폴더를 바꾸면 그 폴더는 우리가 푼 것이 아니다
            self.assertFalse(deploy.has_partial(dict(self.st, deploy_dir=f"{self.d}/other"), d))
            open(f"{c.STATE}/deploy/s.retry", "w").close()              # 앱의 재배포: 같은 커밋을 다시
            d = self.tick()
            self.assertEqual((d["result"], d["failed_step"]), ("failed", "하나"))
            self.script("cat a.txt > ran.txt")
            b = self.commit({"a.txt": f"2{managed}"}, rm=("only-a.txt",))
            d = self.tick()
            self.assertEqual((d["result"], d.get("deployed_commit"), d.get("partial")), ("succeeded", b, None), d)
            self.assertFalse(os.path.exists(f"{self.d}/dest/only-a.txt"))

    def test_files_of_an_interrupted_deploy_are_removed(self):
        """파일을 푼 뒤에 서버가 꺼졌다. 그 커밋이 더한 파일은 다음 배포가 지운다(compose.yaml 이 남으면 그것이 올라간다)."""
        a = self.commit({"docker-compose.yml": "a"})
        self.tick(), c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        b = self.commit({"compose.yaml": "b"}, rm=("docker-compose.yml",))
        orig = deploy.run_script
        self.addCleanup(setattr, deploy, "run_script", orig)

        def off(*x, **k):
            raise KeyboardInterrupt                                     # execute 가 잡지 않는 것: 기록 없이 끝난다
        deploy.run_script = off
        with self.assertRaises(KeyboardInterrupt):
            self.tick()
        self.assertTrue(os.path.exists(f"{self.d}/dest/compose.yaml"))
        d = self.tick()
        self.assertEqual((d["failed_step"], d["partial"]), ("중단", [b]))
        deploy.run_script = orig
        e = self.commit({"docker-compose.yml": "a", "a.txt": "1"}, rm=("compose.yaml",))
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"], d.get("partial")), ("succeeded", e, None))
        self.assertFalse(os.path.exists(f"{self.d}/dest/compose.yaml"))
        self.assertTrue(os.path.exists(f"{self.d}/dest/docker-compose.yml"))

    def test_unfinished_link_is_not_followed(self):
        """끝나지 못한 배포가 폴더를 서버의 데이터 폴더로 가는 링크로 바꿔 두었다. 다음 배포는 그 너머를 지우지 않는다."""
        live = f"{self.d}/live"
        os.makedirs(f"{live}/sub")
        with open(f"{live}/app.db", "w") as f:
            f.write("live")
        a = self.commit({"data/app.db": "old", "data/sub/x": "x"})
        self.tick(), c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        sh("git", "rm", "-q", "-r", "data", cwd=self.w)
        os.symlink(live, f"{self.w}/data")
        b = self.commit({})
        orig = deploy.run_script
        self.addCleanup(setattr, deploy, "run_script", orig)

        def off(*x, **k):
            raise KeyboardInterrupt
        deploy.run_script = off
        with self.assertRaises(KeyboardInterrupt):
            self.tick()
        self.assertTrue(os.path.islink(f"{self.d}/dest/data"))
        self.assertEqual(self.tick()["partial"], [b])
        deploy.run_script = orig
        e = self.commit({"a.txt": "1"})
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", e))
        self.assertEqual(open(f"{live}/app.db").read(), "live")
        self.assertTrue(os.path.isdir(f"{live}/sub"))

    def test_leftovers_of_several_commits_in_one_folder(self):
        """끝나지 못한 커밋 여럿이 같은 폴더에 파일을 남겼고, 새 커밋에서 그 폴더가 파일이 됐다."""
        import shutil
        shutil.rmtree(f"{self.d}/dest")
        os.makedirs(f"{self.d}/dest")
        c.write_json(deploy.dstate_path("s"), {})
        self.script("echo '::step:: 하나'; exit 3")
        a = self.commit({"d/x": "x"})
        self.tick()
        b = self.commit({"d/z": "z"}, rm=("d/x",))
        open(f"{self.d}/dest/d/x", "w").close()                         # 앞 정리가 끝나지 않은 채 남은 것
        d = self.tick()
        c.write_json(deploy.dstate_path("s"), dict(d, partial=[a, b]))
        open(f"{self.d}/dest/d/x", "w").close()
        sh("git", "rm", "-q", "-r", "d", cwd=self.w)
        self.script("true")
        e = self.commit({"d": "file"})
        d = self.tick()
        self.assertEqual((d["result"], d.get("deployed_commit")), ("succeeded", e), d)
        self.assertEqual(open(f"{self.d}/dest/d").read(), "file")

    def test_log_masks_values_with_comments(self):
        with open(f"{self.d}/dest/.env", "w") as f:
            f.write("A=supersecret123  # prod\nB=\"another secret\" # x\nC='it#s-a-secret'\nD=pass#word-9\n")
        got = deploy.env_secrets(f"{self.d}/dest")
        for v in ("supersecret123", "another secret", "it#s-a-secret", "pass#word-9"):
            self.assertIn(v, got)

    def test_parallel_stacks_run_together(self):
        """[deploy] parallel = 2: 두 스택의 배포가 함께 돈다. 서로 상대가 시작한 것을 봐야 끝나는 절차로 확인한다."""
        a, b = self.two_stacks()
        m = f"{self.d}/marks"
        os.makedirs(m)
        wait = "for i in $(seq 150); do [ -e {m}/{other}.started ] && exit 0; sleep 0.1; done; exit 1"
        self.script(f"touch {m}/s.started; " + wait.format(m=m, other="t"))
        self.script(f"touch {m}/t.started; " + wait.format(m=m, other="s"), "t")
        self.cfg["deploy"] = {"parallel": 2}
        self.assertEqual(deploy.main([]), 0)
        for n in ("s", "t"):
            d = c.read_json(deploy.dstate_path(n))
            self.assertEqual((d["result"], d["deployed_commit"], d.get("running")), ("succeeded", b, None), n)
        recs = [json.loads(l) for l in open(f"{c.STATE}/deploys.jsonl")]
        self.assertEqual(sorted(r["stack"] for r in recs), ["s", "t"])     # 기록이 섞이거나 빠지지 않는다
        self.assertEqual(sorted(self.events()), ["deploy_started"] * 2 + ["deploy_succeeded"] * 2)
        self.assertEqual(open(f"{self.d}/dest2/a.txt").read(), "2")

    def test_parallel_failure_is_reported(self):
        """함께 돌릴 때도 한 스택의 실패는 그 스택의 것으로 남고, 다른 스택은 그대로 배포된다."""
        a, b = self.two_stacks()
        self.script("exit 3")
        self.script("echo ok", "t")
        self.cfg["deploy"] = {"parallel": 2}
        self.assertEqual(deploy.main([]), 0)               # 배포 실패는 기록에 남는다. 프로그램의 오류가 아니다
        s, t = (c.read_json(deploy.dstate_path(n)) for n in ("s", "t"))
        self.assertEqual((s["result"], s["deployed_commit"]), ("failed", a))
        self.assertEqual((t["result"], t["deployed_commit"]), ("succeeded", b))

    def test_long_deploy_does_not_hold_other_stacks(self):
        """함께 돌리는 서버: 한 스택의 배포가 도는 동안 올라온 다른 스택의 커밋도 그 사이에 배포된다."""
        a, b = self.two_stacks()
        m = f"{self.d}/marks"
        os.makedirs(m)
        c.write_json(f"{c.STATE}/stacks/t.json", {"tip": a, "tip_subject": "c"})     # t 는 아직 할 일이 없다
        c.write_json(f"{m}/t.next", {"tip": b, "tip_subject": "c"})
        # s 의 절차: 도는 중에 t 의 새 마지막 커밋이 올라온다. 그 커밋이 배포될 때까지 끝나지 않는다.
        self.script(f"mv {m}/t.next {c.STATE}/stacks/t.json; "
                    f"for i in $(seq 150); do [ -e {m}/t.done ] && exit 0; sleep 0.1; done; exit 1")
        self.script(f"touch {m}/t.done", "t")
        self.cfg["deploy"] = {"parallel": 2}
        orig = deploy.ROUND_SEC
        deploy.ROUND_SEC = 0.3
        self.addCleanup(setattr, deploy, "ROUND_SEC", orig)
        self.assertEqual(deploy.main([]), 0)
        for n in ("s", "t"):
            d = c.read_json(deploy.dstate_path(n))
            self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", b), n)

    def test_busy_stack_is_left_alone(self):
        """남이 잡고 있는 스택(손으로 돌리는 배포)은 주기가 건드리지 않는다. '배포 중' 표시를 중단으로 적지도 않는다."""
        a = self.commit({"a.txt": "1"})
        b = self.commit({"a.txt": "2"})
        running = {"id": "1700000002-s", "commit": b, "started_at": "2026-01-01T00:00:00Z"}
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a, "attempt": b, "running": running})
        self.use_cfg()
        for par in (1, 2):
            self.cfg["deploy"] = {"parallel": par}
            with deploy.stack_lock("s"):
                self.assertEqual(deploy.main([]), 0)
                self.assertEqual(c.read_json(deploy.dstate_path("s")).get("running"), running, par)
                self.assertEqual(self.events(), [], par)
        self.assertEqual(deploy.main([]), 0)               # 잠금이 풀린 뒤에 남아 있는 표시는 도중에 꺼진 것이다
        d = c.read_json(deploy.dstate_path("s"))
        self.assertEqual((d["result"], d["failed_step"], d.get("running")), ("failed", "중단", None))

    def docker_calls(self):
        """`docker image prune` 를 부르지 않고 적어 둔다. 그 밖의 명령은 그대로 돈다(작업 프로세스에도 물려준다)."""
        calls = []
        orig = c.run

        def run(cmd, **k):
            if cmd[:3] == ["docker", "image", "prune"]:
                calls.append(cmd)
                return 0, "", ""
            return orig(cmd, **k)
        c.run = run
        self.addCleanup(setattr, c, "run", orig)
        return calls

    def test_prune_images_waits_for_deploys(self):
        """함께 배포하는 서버의 이미지 정리: 표시가 있을 때만, 도는 배포가 없을 때만 한 번 한다."""
        os.makedirs(deploy.STAGE, exist_ok=True)
        calls = self.docker_calls()
        self.assertFalse(deploy.prune_images(self.cfg))                     # 표시가 없으면 하지 않는다
        deploy.want_prune()
        with deploy.stack_lock("s"):                                        # 손으로 돌리는 배포가 있다
            self.assertFalse(deploy.prune_images(self.cfg))
        self.assertTrue(os.path.exists(deploy.prune_flag()))               # 다음 주기로 미룬다
        self.assertEqual(calls, [])
        self.assertTrue(deploy.prune_images(self.cfg))
        self.assertEqual(calls, [["docker", "image", "prune", "-f", "--filter", "label=com.docker.compose.project"]])
        self.assertFalse(os.path.exists(deploy.prune_flag()))
        self.assertFalse(deploy.prune_images(self.cfg))

    def test_parallel_cycle_prunes_once_at_the_end(self):
        """함께 배포한 주기는 작업 프로세스가 모두 끝난 뒤에 정리한다. 하나씩 도는 서버는 표시를 보지 않는다(정리는 절차가 한다)."""
        a, b = self.two_stacks()
        calls = self.docker_calls()
        self.script("true")
        self.script("true", "t")
        os.makedirs(deploy.STAGE, exist_ok=True)
        deploy.want_prune()                       # 정해진 절차(compose)를 돌린 작업 프로세스가 남기는 표시
        self.assertEqual(deploy.main([]), 0)
        self.assertEqual(calls, [])               # parallel = 1
        self.cfg["deploy"] = {"parallel": 2}
        self.assertEqual(deploy.main([]), 0)
        self.assertEqual(calls, [["docker", "image", "prune", "-f", "--filter", "label=com.docker.compose.project"]])
        self.assertFalse(os.path.exists(deploy.prune_flag()))

    def test_template_leaves_pruning_for_later(self):
        """정해진 절차는 SIGNET_PRUNE_LATER 가 있으면 끝날 때 이미지를 정리하지 않는다. 없으면 전처럼 정리한다."""
        tpl = os.path.join(os.path.dirname(__file__), "..", "templates", "compose.sh")
        work = f"{self.d}/tpl"
        os.makedirs(f"{work}/bin")
        with open(f"{work}/compose.yaml", "w") as f:
            f.write("services:\n  web:\n    image: x\n")
        open(f"{work}/checked.env", "w").close()
        with open(f"{work}/bin/docker", "w") as f:    # 부른 인자를 적고, 빌드에서 실패한다
            f.write('#!/bin/sh\necho "$*" >> "$HOME/docker.log"\ncase "$*" in *build*) exit 1;; esac\nexit 0\n')
        os.chmod(f"{work}/bin/docker", 0o755)

        def run(later):
            try:
                os.unlink(f"{work}/docker.log")
            except FileNotFoundError:
                pass
            env = dict(deploy.compose_env(), PATH=f"{work}/bin:{deploy.compose_env()['PATH']}", HOME=work, DEPLOY_DIR=work,
                       SIGNET_COMPOSE_FILE=f"{work}/compose.yaml", SIGNET_ENV_FILE=f"{work}/checked.env", SIGNET_PROJECT="tpl",
                       SIGNET_PRUNE_FILTER="label=com.docker.compose.project=tpl")
            if later:
                env["SIGNET_PRUNE_LATER"] = "1"
            p = subprocess.run(["/bin/bash", tpl], env=env, cwd=work, capture_output=True, text=True, timeout=60)
            self.assertNotEqual(p.returncode, 0)          # 빌드에서 멈췄다
            return open(f"{work}/docker.log").read().splitlines()
        self.assertIn("image prune -f --filter label=com.docker.compose.project=tpl", run(False))    # 이 프로젝트의 것만
        calls = run(True)
        self.assertTrue(any("build" in x for x in calls))
        self.assertFalse(any("image prune" in x for x in calls))

    def test_template_uses_only_the_checked_config(self):
        """정해진 절차는 정책 검사를 통과한 설정(SIGNET_COMPOSE_FILE)으로만 compose 를 부른다.
        배포 폴더의 compose 파일과 .env 는 검사 뒤에 바뀌었을 수 있다. 검사한 설정이 없으면 시작하지 않는다."""
        tpl = os.path.join(os.path.dirname(__file__), "..", "templates", "compose.sh")
        work = f"{self.d}/tpl2"
        os.makedirs(f"{work}/bin")
        with open(f"{work}/compose.yaml", "w") as f:
            f.write("services:\n  web:\n    image: x\n    privileged: true\n")      # 검사 뒤에 바뀐 파일
        with open(f"{work}/bin/docker", "w") as f:    # 부른 인자와 COMPOSE_FILE, 프로젝트 이름을 적는다
            f.write('#!/bin/sh\necho "${COMPOSE_FILE:-없음} ${COMPOSE_PROJECT_NAME:-없음} $*" >> "$HOME/docker.log"\n'
                    'case "$*" in *"config --services"*) echo web;; esac\nexit 0\n')
        os.chmod(f"{work}/bin/docker", 0o755)
        checked, dotenv = f"{self.d}/checked.json", f"{self.d}/checked.env"
        base = dict(deploy.compose_env(), PATH=f"{work}/bin:{deploy.compose_env()['PATH']}", HOME=work, DEPLOY_DIR=work,
                    SIGNET_WAIT_TIMEOUT="30")
        p = subprocess.run(["/bin/bash", tpl], env=base, cwd=work, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("검사한 compose 설정이 없음", p.stdout + p.stderr)
        self.assertFalse(os.path.exists(f"{work}/docker.log"))
        p = subprocess.run(["/bin/bash", tpl], env=dict(base, SIGNET_COMPOSE_FILE=checked), cwd=work,
                           capture_output=True, text=True, timeout=60)
        self.assertNotEqual(p.returncode, 0)                  # 파일이 없다
        base.update(SIGNET_PROJECT="tpl2", SIGNET_ENV_FILE=dotenv)
        open(checked, "w").write('{"name": "tpl2", "services": {"web": {"image": "x"}}}')
        p = subprocess.run(["/bin/bash", tpl], env=dict(base, SIGNET_COMPOSE_FILE=checked), cwd=work,
                           capture_output=True, text=True, timeout=60)
        self.assertNotEqual(p.returncode, 0)                  # 검사할 때의 .env 사본이 없다
        self.assertFalse(os.path.exists(f"{work}/docker.log"))
        open(dotenv, "w").close()
        p = subprocess.run(["/bin/bash", tpl], env=dict(base, SIGNET_COMPOSE_FILE=checked), cwd=work,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls = [x.split(" ", 2) for x in open(f"{work}/docker.log").read().splitlines()]
        compose = [x[2] for x in calls if x[2].startswith("compose ")]
        self.assertGreaterEqual(len(compose), 4)
        self.assertTrue(all(x.startswith(f"compose --env-file {dotenv} ") for x in compose), compose)
        # 모든 docker 호출이 검사한 설정과 이름을 본다
        self.assertEqual({(x[0], x[1]) for x in calls}, {(checked, "tpl2")})
        # 배포 폴더에 기본 이름의 compose 파일이 없어도 된다(.env 의 COMPOSE_FILE 로 다른 파일을 쓰는 스택)
        os.unlink(f"{work}/compose.yaml")
        p = subprocess.run(["/bin/bash", tpl], env=dict(base, SIGNET_COMPOSE_FILE=checked), cwd=work,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_step_marks_are_capped(self):
        """단계 표시 줄은 정해 둔 수까지만 단계로 받는다. 컨테이너 안에서 나온 텍스트가 이 줄을 쏟아 내도 기록이 그만큼 커지지 않는다."""
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        self.commit({"a.txt": "2"})
        self.script("for i in $(seq 1 300); do echo \"::step:: 단계 $i\"; done")
        self.assertEqual(self.tick()["result"], "succeeded")
        rec = [json.loads(l) for l in open(f"{c.STATE}/deploys.jsonl")][-1]
        self.assertIn(len(rec["steps"]), (deploy.MAX_STEPS, deploy.MAX_STEPS + 1))
        self.assertTrue(all(s["ok"] for s in rec["steps"]))

    def test_files_named_in_dotenv(self):
        """.env 의 COMPOSE_FILE 이 가리키는 파일도 compose 가 읽는다. 기본 이름이 아니어도 권한을 같이 본다."""
        dd = f"{self.d}/dest"
        self.assertEqual(deploy.named_files(dd), [])
        open(f"{dd}/.env", "w").write("SECRET=1\nCOMPOSE_FILE=stack.yml:sub/extra.yml\n")
        self.assertEqual(deploy.named_files(dd), [f"{dd}/stack.yml", f"{dd}/sub/extra.yml"])
        self.assertEqual(deploy.compose_files(dd, b"A=1\n", named=True), [])
        if os.geteuid() != 0:
            self.skipTest("root 로 돌릴 때만")
        st = {"deploy_dir": dd}
        os.chown(dd, 0, 0), os.chmod(dd, 0o755), os.makedirs(f"{dd}/sub")
        for fn in ("stack.yml", "sub/extra.yml"):
            open(f"{dd}/{fn}", "w").write("services: {}\n")
        self.assertIsNone(deploy.perm_problem(st))
        os.chmod(f"{dd}/sub/extra.yml", 0o666)
        self.assertIn("sub/extra.yml", deploy.perm_problem(st))
        os.chmod(f"{dd}/sub/extra.yml", 0o644)
        os.unlink(f"{dd}/stack.yml"), os.symlink("/etc/passwd", f"{dd}/stack.yml")
        self.assertIn("stack.yml", deploy.perm_problem(st))

    def fake_docker(self, rows, nets=("n1",)):
        """docker 를 흉내 낸다. rows: [(id, 프로젝트, 설정 파일, 작업 폴더)]. 부른 명령은 self.ran 에 모인다."""
        self.ran, left = [], {"rows": list(rows)}
        for obj, name in ((c, "run"), (c, "load_config"), (c, "VAR")):
            self.addCleanup(setattr, obj, name, getattr(obj, name))
        c.VAR = f"{self.d}/var"                 # 테스트의 배포 폴더가 signet 의 폴더 안이 되지 않게
        c.load_config = lambda include_removed=False: self.cfg

        def run(cmd, **kw):
            self.ran.append(cmd)
            if cmd[:3] == ["docker", "ps", "-a"]:
                return 0, "".join("\t".join(r) + "\n" for r in left["rows"]), ""
            if cmd[:3] == ["docker", "rm", "-f"]:
                left["rows"] = [r for r in left["rows"] if r[0] not in cmd[3:]]
            if cmd[:3] == ["docker", "network", "ls"]:
                return 0, "\n".join(nets) + "\n", ""
            if cmd[:2] == ["docker", "images"]:
                return 0, "signet-rollback/s:0\n", ""
            return 0, "", ""
        c.run = run

    def test_teardown_takes_down_only_this_stack(self):
        """제외하면서 맡긴 정리: 이 스택이 올린 컨테이너만 내린다. 이름이 같은 남의 프로젝트는 건드리지 않는다."""
        dd = f"{self.d}/dest"
        self.fake_docker([("c1", "s", deploy.checked_path("s"), f"{self.d}/home"),          # 검사한 설정으로 올린 것
                          ("c2", "s", "/x/compose.yaml", os.path.realpath(dd)),             # 배포 폴더에서 올린 것(서버 스크립트)
                          ("c3", "s", "/elsewhere/compose.yaml", "/elsewhere"),             # 프로젝트 이름만 같은 남의 것
                          ("c4", "other", deploy.checked_path("other"), f"{self.d}/home")])
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": "1" * 40, "attempt": "1" * 40})
        text = deploy.teardown("s", {"cleanup": "containers", "deploy_dir": dd}, {"stacks": {}})
        self.assertIn("컨테이너 2개", text)
        self.assertIn(["docker", "rm", "-f", "c1", "c2"], self.ran)
        self.assertIn(["docker", "network", "rm", "n1"], self.ran)
        self.assertFalse(any("volume" in cmd for cmd in self.ran))                           # 볼륨은 지우지 않는다
        self.assertTrue(os.path.isdir(dd))
        d = c.read_json(deploy.dstate_path("s"))
        self.assertEqual((d["down"], d.get("attempt"), d["deployed_commit"]), (True, None, "1" * 40))
        with self.assertRaises(RuntimeError):
            deploy.teardown("s", {"cleanup": "everything", "deploy_dir": dd}, {"stacks": {}})
        # 요청 파일에 적힌 폴더가 설정의 것과 다르면 아무것도 하지 않는다
        self.ran.clear()
        with self.assertRaises(RuntimeError):
            deploy.teardown("s", {"cleanup": "all", "deploy_dir": f"{self.d}/work"}, {"stacks": {"s": self.st}})
        self.assertEqual((self.ran, os.path.isdir(f"{self.d}/work")), ([], True))

    def test_teardown_can_wipe_the_folder(self):
        """폴더까지 지우기로 했으면 배포 폴더와 그 스택에 대해 남겨 둔 것을 정리하고, 다 지웠다는 표시를 남긴다."""
        dd = f"{self.d}/dest"
        self.fake_docker([("c1", "s", deploy.checked_path("s"), "/x")])
        kept = (deploy.dstate_path("s"), f"{c.STATE}/stacks/s.json", deploy.checked_path("s"), deploy.checked_env_path("s"),
                f"{c.STATE}/deploy/s.paused", f"{c.STATE}/deploy/s.retry")
        for p in kept:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            c.write_json(p, {"name": "s"})
        text = deploy.teardown("s", {"cleanup": "all", "deploy_dir": dd},
                               {"stacks": {"s": self.st, "t": {"deploy_dir": f"{self.d}/dest2"}}})
        self.assertIn("지웠습니다", text)
        self.assertFalse(os.path.exists(dd))
        self.assertEqual([p for p in kept if os.path.exists(p)], [])
        self.assertTrue(os.path.exists(f"{c.STATE}/deploy/s.gone"))
        self.assertIn(["docker", "rmi", "signet-rollback/s:0"], self.ran)
        # 겹치는 폴더는 지우지 않는다. 컨테이너는 이미 내렸다고 알린다
        os.makedirs(f"{self.d}/dest2/inner")
        with self.assertRaises(RuntimeError) as e:
            deploy.teardown("t", {"cleanup": "all", "deploy_dir": f"{self.d}/dest2"}, {"stacks": {"u": {"deploy_dir": f"{self.d}/dest2/inner"}}})
        self.assertIn("지우지 않았습니다", str(e.exception))
        self.assertTrue(os.path.isdir(f"{self.d}/dest2/inner"))

    def test_folders_that_are_never_wiped(self):
        d = self.d
        self.fake_docker([])
        os.makedirs(f"{d}/dest/sub"), os.symlink(f"{d}/dest", f"{d}/link")
        no = lambda dd, others=None: deploy.wipe_problem("s", dd, others or {})    # noqa: E731
        self.assertIsNone(no(f"{d}/dest"))
        self.assertIsNone(no(f"{d}/none"))                              # 이미 없다
        for bad in (None, "", "dest", "/", "/srv", "/etc", "/home", "/opt/", f"{d}/dest/../x", f"{d}/link"):
            self.assertIsNotNone(no(bad), bad)
        self.assertIn("겹침", no(f"{d}/dest", {"t": f"{d}/dest/sub"}))       # 다른 스택이 그 안에 있다
        self.assertIn("겹침", no(f"{d}/dest/sub", {"t": f"{d}/dest"}))       # 다른 스택의 안이다
        self.assertIsNone(no(f"{d}/dest", {"s": f"{d}/dest", "t": f"{d}/dest2", "u": None}))
        os.makedirs(f"{c.VAR}/x")
        self.assertIn("signet", no(f"{c.VAR}/x"))
        self.assertIn("signet", no(d))                                  # signet 의 폴더를 품은 폴더

    def test_teardown_requests_run_once(self):
        """정리 요청은 한 번만 한다. 실패해도 정리하고 이벤트로 알린다. 그 사이에 되살린 스택은 건드리지 않는다."""
        dd = f"{self.d}/dest"
        self.fake_docker([("c1", "s", deploy.checked_path("s"), "/x")])
        c.write_json(f"{c.STATE}/deploy/s.teardown", {"cleanup": "all", "deploy_dir": dd})              # 그 사이에 되살렸다(설정에 있다)
        c.write_json(f"{c.STATE}/deploy/old.teardown", {"cleanup": "all", "deploy_dir": "/etc", "account": "boss", "repo": "o/x"})
        c.write_json(f"{c.STATE}/deploy/gone.teardown", {"cleanup": "containers", "deploy_dir": f"{self.d}/gone", "account": "boss"})
        deploy.teardowns(self.cfg)
        self.assertEqual([fn for fn in os.listdir(f"{c.STATE}/deploy") if fn.endswith(".teardown")], [])
        self.assertTrue(os.path.isdir(dd))
        self.assertNotIn(["docker", "rm", "-f", "c1"], self.ran)
        with open(c.EVENTS) as f:
            evs = [json.loads(l) for l in f]
        self.assertEqual([(e["type"], e["severity"], e["stack"], e.get("account")) for e in evs],
                         [("stack_cleaned", "warning", "gone", "boss"), ("stack_cleanup_failed", "critical", "old", "boss")])
        self.assertIn("지우지 않", evs[1]["detail"])
        deploy.teardowns(self.cfg)                                      # 다시 하지 않는다
        self.assertEqual(len(open(c.EVENTS).readlines()), 2)

    def test_stack_taken_down_comes_back_up(self):
        """제외하면서 컨테이너를 내린 스택을 되살리면, 배포본이 그대로여도 한 번 더 배포해 컨테이너를 올린다."""
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        open(f"{self.d}/dest/a.txt", "w").write("1")
        self.assertIsNone(self.tick().get("last_id"))                   # 평소에는 같은 배포본을 다시 배포하지 않는다
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a, "down": True})
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"], d.get("down")), ("succeeded", a, None))
        self.assertEqual(open(f"{self.d}/dest/ran.txt").read(), "1")
        self.assertEqual(self.tick()["last_id"], d["last_id"])         # 한 번만이다

    def test_policy_keeps_what_it_checked(self):
        """정책 검사를 통과하면 검사한 설정의 원문을 root 600 으로 남기고, 통과하지 못하면 예전 것도 지운다.
        되돌리기의 compose 호출도 그 파일만 본다."""
        self.st["template"] = "compose"
        log = types.SimpleNamespace(w=lambda *_: None)
        self.addCleanup(setattr, c, "run", c.run)
        text = '{"name": "s", "services": {"web": {"image": "x"}}}'
        runs = []

        def fake(cmd, **kw):
            runs.append((cmd, dict(kw.get("env") or {})))
            if "--no-env-resolution" in cmd:
                return 0, text, ""
            if "config" in cmd:
                return 0, text, ""
            return 0, "", ""
        c.run = fake
        self.assertIsNone(deploy.policy_check("s", self.st, log))
        path = deploy.checked_path("s")
        self.assertEqual((open(path).read(), os.stat(path).st_mode & 0o777), (text, 0o600))
        self.assertTrue(all("COMPOSE_FILE" not in env for _, env in runs))     # 검사는 배포 폴더의 파일을 읽는다
        dotenv = deploy.checked_env_path("s")
        self.assertEqual(os.stat(dotenv).st_mode & 0o777, 0o600)
        runs.clear()
        deploy.docker("s", self.st, "compose", "up", "-d")
        deploy.docker("s", self.st, "image", "inspect", "x")
        self.assertEqual([env.get("COMPOSE_FILE") for _, env in runs], [path, None])
        # 배포 폴더의 .env 를 다시 읽지 않고, 거기 적힌 이름이 검사한 이름을 이기지도 못한다
        self.assertEqual(runs[0][0], ["docker", "compose", "--env-file", dotenv, "up", "-d"])
        self.assertEqual((runs[0][1]["COMPOSE_PROJECT_NAME"], runs[0][1]["COMPOSE_PATH_SEPARATOR"]), ("s", ":"))
        text = '{"name": "s", "services": {"web": {"image": "x", "privileged": true}}}'
        self.assertIsNotNone(deploy.policy_check("s", self.st, log))
        self.assertFalse(os.path.exists(path) or os.path.exists(dotenv))
        self.assertEqual(deploy.docker("s", self.st, "compose", "up", "-d")[0], 1)    # 검사한 설정이 없으면 올리지 않는다

    def test_names_missing_from_dotenv(self):
        """compose 파일이 기본값 없이 쓰는 이름이 서버의 .env 에 없으면 빈 값으로 올리지 않는다."""
        self.st["template"] = "compose"
        logged = []
        log = types.SimpleNamespace(w=logged.append)
        self.addCleanup(setattr, c, "run", c.run)
        warn = lambda n: f'time="2026-12-31T00:00:00Z" level=warning msg="The \\"{n}\\" variable is not set. Defaulting to a blank string."\n'   # noqa: E731
        err, tag = warn("DB_PASSWORD") * 2 + warn("API_KEY"), ":1"
        c.run = lambda cmd, **kw: (0, '{"name": "s", "services": {"web": {"image": "x%s"}}}' % tag, err) if "config" in cmd else (0, "", "")
        why = deploy.policy_check("s", self.st, log)
        self.assertEqual(why, "서버의 .env 에 없는 이름: API_KEY, DB_PASSWORD")
        self.assertFalse(os.path.exists(deploy.checked_path("s")))              # 검사를 통과하지 못했으니 올릴 설정도 없다
        self.assertIsNone(deploy.policy_check("s", self.st, log, back=True))    # 되돌리기는 막지 않고 기록에만 남긴다
        # .env 의 값에 든 $이름 은 없는 이름이 아니다. 막지 않고 고치는 법을 적는다
        with open(f"{self.st['deploy_dir']}/.env", "w") as f:
            f.write("DB_PASSWORD=ab$cde\nAPI_KEY=x${fgh}\n")
        err, logged[:] = warn("cde") + warn("fgh"), []
        self.assertIsNone(deploy.policy_check("s", self.st, log))
        self.assertTrue(any("$cde, $fgh" in ln and "작은따옴표" in ln for ln in logged), logged)
        err, logged[:] = "", []
        self.assertIsNone(deploy.policy_check("s", self.st, log))
        self.assertEqual(logged, ["통과"])
        tag, logged[:] = ":latest", []          # 서버에 있는 옛 이미지로 뜰 수 있는 것은 막지 않고 기록에 적는다
        self.assertIsNone(deploy.policy_check("s", self.st, log))
        self.assertIn("pull_policy", logged[0])
        self.assertEqual(logged[1:], ["통과"])

    def test_missing_name_stops_deploy_until_filled(self):
        """이름이 없으면 절차를 돌리기 전에 실패하고, .env 를 채워 재배포하면 된다."""
        self.st["template"] = "compose"
        ran = []
        for o, k in ((deploy, "compose_config"), (deploy, "run_script")):
            self.addCleanup(setattr, o, k, getattr(o, k))
        conf = {"name": "s", "services": {"web": {"image": "x"}}}
        deploy.compose_config = lambda name, st: ({**conf, deploy.UNSET: ["DB_PASSWORD"]}, None)
        deploy.run_script = lambda *a, **k: (ran.append(1), (True, None))[1]
        self.addCleanup(setattr, c, "run", c.run)
        real = c.run
        c.run = lambda cmd, **kw: (0, "", "") if cmd[0] == "docker" else real(cmd, **kw)
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        with open(f"{self.d}/dest/a.txt", "w") as f:
            f.write("1")
        self.commit({"a.txt": "2"})
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"], d["deployed_commit"], ran), ("failed", "정책 검사", a, []))
        self.assertIn("DB_PASSWORD", d["reason"])
        deploy.compose_config = lambda name, st: (dict(conf), None)
        open(f"{c.STATE}/deploy/s.retry", "w").close()
        self.assertEqual((self.tick()["result"], ran), ("succeeded", [1]))

    def test_empty_submodule_and_lfs_pointer_stop_deploy(self):
        """서브모듈과 LFS 파일은 내용 없이 풀린다. 배포 폴더를 건드리기 전에 멈추고, export-ignore 로 뺀 것은 막지 않는다."""
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        with open(f"{self.d}/dest/a.txt", "w") as f:
            f.write("1")
        lfs = "version https://git-lfs.github.com/spec/v1\noid sha256:" + "0" * 64 + "\nsize 5\n"
        sh("git", "update-index", "--add", "--cacheinfo", f"160000,{a},libs/x", cwd=self.w)
        os.makedirs(f"{self.w}/libs/x")
        # commit() 의 `git add -A` 가 빈 폴더의 서브모듈을 지우지 않게 색인을 그대로 커밋한다
        def commit(files):
            for n, body in files.items():
                with open(f"{self.w}/{n}", "w", newline="\n") as f:
                    f.write(body)
                sh("git", "add", n, cwd=self.w)
            sh("git", "-c", "gpg.format=ssh", "-c", f"user.signingkey={self.d}/k", "commit", "-S", "-q", "-m", "c", cwd=self.w)
            tip = sh("git", "rev-parse", "HEAD", cwd=self.w)
            sh("git", "-C", self.repo, "fetch", "-q", self.w, "+refs/heads/main:refs/signet/s")
            c.write_json(f"{c.STATE}/stacks/s.json", {"tip": tip, "tip_subject": "c"})
            return tip
        commit({"a.txt": "2", "big.bin": lfs})
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"], d["deployed_commit"]), ("failed", "체크아웃", a))
        self.assertIn("libs/x", d["reason"])
        self.assertIn("big.bin", d["reason"])
        with open(f"{self.d}/dest/a.txt") as f:
            self.assertEqual(f.read(), "1")
        # 한쪽만 빼면 나머지로 막힌다
        commit({".gitattributes": "libs/x export-ignore\n"})
        d = self.tick()
        self.assertEqual((d["result"], "libs/x" in d["reason"], "big.bin" in d["reason"]), ("failed", False, True))
        tip = commit({".gitattributes": "libs/x export-ignore\nbig.bin export-ignore\n"})
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", tip))
        self.assertFalse(os.path.exists(f"{self.d}/dest/big.bin"))

    def test_text_about_lfs_is_not_a_pointer(self):
        """LFS 를 설명하는 글이나 큰 파일은 포인터로 보지 않는다."""
        head = "version https://git-lfs.github.com/spec/v1\n"
        tip = self.commit({"a": head, "b": "x " + head + "oid sha256:1\n", "c": head + "oid sha256:1\n" + "x" * 2000})
        stage = deploy.stage_commit(self.repo, "s", tip, None, types.SimpleNamespace(w=lambda *_: None))
        self.assertEqual(deploy.unfetched(self.repo, tip, stage), ([], []))
        self.assertIsNone(deploy.unfetched(self.repo, "0" * 40, stage))

    def test_stale_images(self):
        """빌드하지 않는 latest 만. 태그, 다이제스트, pull_policy 가 있으면 아니다."""
        img = {"a": {"image": "ghcr.io/o/a:latest"}, "b": {"image": "localhost:5000/b"}, "c": {"image": "postgres:17"},
               "d": {"image": "o/d:latest", "pull_policy": "always"}, "e": {"image": "e:latest", "build": {"context": "."}},
               "f": {"image": "o/f@sha256:" + "0" * 64}, "g": {"build": {"context": "."}}}
        self.assertEqual(deploy.stale_images({"services": img}), [("a", "ghcr.io/o/a:latest"), ("b", "localhost:5000/b")])

    def test_held_writes(self):
        """이 스택의 컨테이너가 쓰기로 마운트한 호스트 폴더만 모은다. 모르면 통과시키지 않는다."""
        self.addCleanup(setattr, c, "run", c.run)
        dd, mine = self.st["deploy_dir"], deploy.checked_path("s")
        mounts = [{"Type": "bind", "RW": True, "Source": f"{dd}/data"}, {"Type": "bind", "RW": False, "Source": f"{dd}/ro"},
                  {"Type": "volume", "RW": True, "Name": "v"}, {"Type": "volume", "RW": True, "Name": "plain"}]

        def fake(cmd, **kw):
            if "ps" in cmd:
                return 0, f"one\t{mine}\t/x\ntwo\t/a.yml\t{dd}\nother\t/b.yml\t/srv/other\n", ""
            if "volume" in cmd:
                return 0, json.dumps([{"Options": {"type": "none", "o": "bind", "device": "/srv/v"} if cmd[-1] == "v" else None}]), ""
            if "inspect" in cmd:
                self.assertNotEqual(cmd[-1], "other")
                return (0, json.dumps([{"Name": "/s-a-1", "Mounts": mounts}]), "") if cmd[-1] == "one" else (1, "", "No such container")
            return 0, '{"name": "s", "services": {"web": {"image": "x"}}}', ""
        c.run = fake
        self.assertEqual(deploy.held_writes("s", self.st), [("지금 있는 컨테이너 s-a-1", f"{dd}/data"), ("지금 있는 컨테이너 s-a-1", "/srv/v")])
        c.run = lambda cmd, **kw: (1, "", "down")
        self.assertIsNone(deploy.held_writes("s", self.st))
        c.run = lambda cmd, **kw: (1, "", "down") if "--no-trunc" in cmd else fake(cmd) if "ps" not in cmd else (0, "", "")
        self.st["template"] = "compose"
        self.assertIn("확인하지 못함", deploy.policy_check("s", self.st, types.SimpleNamespace(w=lambda *_: None)))

    def test_prune_only_this_project(self):
        """정해진 절차는 검사한 설정의 프로젝트가 빌드한 이미지만 정리한다. [deploy] prune_images = false 면 정리하지 않는다."""
        self.addCleanup(deploy.OPTS.update, dict(deploy.OPTS))
        os.makedirs(deploy.HOME, exist_ok=True)
        deploy.keep_checked("s", '{"name": "shop", "services": {}}')
        self.assertEqual(deploy.checked_project("s"), "shop")
        deploy.keep_checked("s", '{"name": "a b", "services": {}}')
        self.assertIsNone(deploy.checked_project("s"))                 # 모양이 다르면 정리하지 않는다
        deploy.load_opts({"deploy": {"prune_images": False}})
        self.assertFalse(deploy.OPTS["prune_images"])
        deploy.load_opts({})
        self.assertTrue(deploy.OPTS["prune_images"])

    def test_lock_without_waiting(self):
        with c.Lock("x"):
            with self.assertRaises(BlockingIOError):
                with c.Lock("x", wait=False):
                    pass
        with c.Lock("x", wait=False):                      # 풀린 뒤에는 잡힌다
            pass


if __name__ == "__main__":
    unittest.main()


class HistoryAndMergeTest(unittest.TestCase):
    """0.14: 이력 이어 받기(.history)와 GitHub 병합 받기(accept_merges)."""
    setUp, tearDown, script, commit = DeployTest.setUp, DeployTest.tearDown, DeployTest.script, DeployTest.commit
    tick, events = DeployTest.tick, DeployTest.events

    def rewrite(self):
        """a 를 배포한 뒤 x 를 올렸다가, 강제 푸시로 x 를 버리고 b 를 올린 이력. 반환: (x, b)"""
        a = self.commit({"a.txt": "1"})
        x = self.commit({"a.txt": "2"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": x})
        sh("git", "reset", "-q", "--hard", a, cwd=self.w)
        b = self.commit({"a.txt": "3"})
        return x, b

    def accept(self, commit, hours=24, by="me"):
        exp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + hours * 3600))
        c.write_json(deploy.history_path("s"), {"commit": commit, "by": by, "account": "dan", "at": c.now(), "expires": exp})

    def row(self):
        from signet import collect
        return collect.stacks({"mode": "enforce", "stacks": {"s": self.st}}, {})[0]

    def test_accept_history(self):
        x, b = self.rewrite()
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"]), ("rejected", "이력"))
        self.assertEqual(self.row()["history_blocked"], {"commit": b, "deployed": x})
        self.accept(b)
        self.assertEqual(self.row()["history_blocked"]["accepted_by"], "me")
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", b))
        self.assertFalse(os.path.exists(deploy.history_path("s")))
        self.assertNotIn("history_blocked", self.row())
        self.assertEqual(self.events(), ["deploy_rejected", "history_accepted", "deploy_started", "deploy_succeeded"])
        rec = [json.loads(line) for line in open(f"{c.STATE}/deploys.jsonl")][-1]
        self.assertEqual(rec["history_accepted_by"], "me")

    def test_accept_history_refused(self):
        x, b = self.rewrite()
        self.tick()
        for bad in ((x, 24), (b, -1)):                                    # 다른 커밋, 기한 지남
            self.accept(*bad)
            d = self.tick()
            self.assertEqual((d["result"], d["deployed_commit"]), ("rejected", x))
            self.assertFalse(os.path.exists(deploy.history_path("s")))
        u = self.commit({"a.txt": "4"}, key=None)                         # 서명 없는 마지막 커밋은 승인이 있어도 거부
        self.accept(u)
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"]), ("rejected", "서명"))
        self.assertNotIn("history_blocked", self.row())

    def test_accept_history_waits_for_approval(self):
        """배포 승인을 기다리는 동안에도 이어 받기 승인은 남는다."""
        x, b = self.rewrite()
        self.st["approval"] = "required"
        self.tick()
        self.accept(b)
        self.assertEqual(self.tick()["waiting"]["approval"], "pending")
        self.tick()
        self.assertTrue(os.path.exists(deploy.history_path("s")))
        c.write_json(c.approval_path("s"), {"commit": b, "decision": "approve", "by": "boss", "via": "session", "at": c.now()})
        self.assertEqual(self.tick()["deployed_commit"], b)

    def test_merge(self):
        self.st["accept_merges"] = True
        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        sh("git", "switch", "-q", "-c", "feat", cwd=self.w)
        u = self.commit({"f.txt": "draft"}, key=None)                     # PR 안의 서명 없는 커밋
        f = self.commit({"f.txt": "done"})
        sh("git", "switch", "-q", "main", cwd=self.w)
        sh("git", "merge", "-q", "--no-ff", "--no-edit", "feat", cwd=self.w)
        sh("git", "-C", self.repo, "fetch", "-q", self.w, "+refs/heads/main:refs/signet/s")
        m = sh("git", "rev-parse", "HEAD", cwd=self.w)
        c.write_json(f"{c.STATE}/stacks/s.json", {"tip": m, "tip_subject": "merge"})
        self.st["require_signed"] = "all"                                 # PR 안의 커밋도 보면 거부
        d = self.tick()
        self.assertEqual((d["result"], d["failed_step"]), ("rejected", "서명"))
        self.assertIn(u[:7], d["reason"])
        self.st.pop("require_signed")
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", m))
        rec = [json.loads(line) for line in open(f"{c.STATE}/deploys.jsonl")][-1]
        self.assertEqual(rec["signer"], "me")
        self.assertEqual(f, verify.stack_signature(self.repo, m, self.st, a)["merge"]["head"])
        self.st["accept_merges"] = False                                  # 꺼 두면 지금처럼 거부
        self.assertEqual(verify.stack_signature(self.repo, m, self.st, a)["status"], "none")

    def test_approval_for_merges_only(self):
        """approval = "merges": GitHub 병합으로 받은 커밋만 승인을 기다리고, 직접 서명한 커밋은 바로 배포한다."""
        from signet import collect
        self.st["approval"] = "merges"
        cfg = {"mode": "enforce", "stacks": {"s": self.st}}

        def seen(tip, subject):                                           # 검증 프로세스가 남기는 판정을 그대로 둔다
            base = (c.read_json(deploy.dstate_path("s"), {}) or {}).get("deployed_commit")
            sig = verify.stack_signature(self.repo, tip, self.st, base)
            c.write_json(f"{c.STATE}/stacks/s.json", {"tip": tip, "tip_subject": subject, "signature": sig})

        a = self.commit({"a.txt": "1"})
        c.write_json(deploy.dstate_path("s"), {"deployed_commit": a})
        b = self.commit({"a.txt": "2"})
        seen(b, "c")
        ap = collect.stacks(cfg, {})[0]["approval"]
        self.assertEqual((ap["required"], ap["scope"]), (False, "merges"))
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", b))

        sh("git", "switch", "-q", "-c", "feat", cwd=self.w)
        self.commit({"f.txt": "x"})
        sh("git", "switch", "-q", "main", cwd=self.w)
        sh("git", "merge", "-q", "--no-ff", "--no-edit", "feat", cwd=self.w)
        sh("git", "-C", self.repo, "fetch", "-q", self.w, "+refs/heads/main:refs/signet/s")
        m = sh("git", "rev-parse", "HEAD", cwd=self.w)
        seen(m, "Merge pull request #7 from o/feat")
        d = self.tick()
        self.assertEqual((d["deployed_commit"], d["waiting"]["approval"]), (b, "pending"))
        row = collect.stacks(cfg, {})[0]
        self.assertEqual((row["state"], row["approval"]["required"], row["approval"]["scope"], row["approval"]["commit"]),
                         ("waiting_approval", True, "merges", m))
        c.write_json(c.approval_path("s"), {"commit": m, "decision": "approve", "by": "boss", "via": "session", "at": c.now()})
        d = self.tick()
        self.assertEqual((d["result"], d["deployed_commit"]), ("succeeded", m))
        rec = [json.loads(line) for line in open(f"{c.STATE}/deploys.jsonl")][-1]
        self.assertEqual(rec["approved_by"], "boss")

    def test_approval_setting(self):
        for value in ("required", "merges"):
            self.assertTrue(c.approval_on({"approval": value}))
        self.assertFalse(c.approval_on({}))
        merged = {"status": "valid", "via": "merge"}
        self.assertTrue(c.approval_needed({"approval": "required"}, {"status": "valid"}))
        self.assertTrue(c.approval_needed({"approval": "merges"}, merged))
        self.assertFalse(c.approval_needed({"approval": "merges"}, {"status": "valid"}))
        self.assertFalse(c.approval_needed({"approval": "merges"}, None))
        self.assertFalse(c.approval_needed({}, merged))
