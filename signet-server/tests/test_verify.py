"""검증 테스트(실제 git 으로): 감시가 넘긴 묶음을 받는 부분. 넘겨받은 파일은 믿지 않는다."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import common as c, verify  # noqa: E402

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


class VerifyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = self.d = tmp.name
        for p in ("pending", "pub", "intake", "state"):
            os.makedirs(f"{d}/{p}")
        self.cfg = {"stacks": {"web": {"repo": "me/app", "branch": "main", "deploy_dir": f"{d}/web"}}}
        for name, value in (("PENDING", f"{d}/pending"), ("PUB", f"{d}/pub"), ("INTAKE", f"{d}/intake"), ("STATE", f"{d}/state"),
                            ("EVENTS", f"{d}/state/events.jsonl"), ("load_config", lambda: self.cfg)):
            self.addCleanup(setattr, c, name, getattr(c, name))
            setattr(c, name, value)
        self.src = f"{d}/src"
        subprocess.run(GIT + ["init", "-q", "-b", "main", self.src], check=True)

    def git(self, *args):
        return subprocess.run(GIT + ["-C", self.src, *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self):
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def hand(self, spec="main"):
        """감시가 하는 것처럼 묶음을 넘긴다."""
        if spec:
            self.git("bundle", "create", "-q", f"{c.PENDING}/web.bundle", spec)
        c.write_json(f"{c.PENDING}/web.json", {"stack": "web", "tip": "f" * 40})

    def run_verify(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = verify.main()
        self.assertEqual(os.listdir(c.PENDING), [])                   # 성공이든 실패든 넘겨받은 것은 정리한다
        self.assertFalse(os.path.exists(f"{c.INTAKE}/.incoming-web.bundle"))
        return rc, err.getvalue()

    def tip(self):
        return (c.read_json(f"{c.STATE}/stacks/web.json", {}) or {}).get("tip")

    def test_leftovers_do_not_wake_the_part_forever(self):
        """받는 사이에 제외한 스택의 표시도 정리한다. 남으면 systemd 가 이 프로세스를 끝없이 깨우다 모든 스택의 검증을 멈춘다."""
        a = self.commit()
        self.hand()
        c.write_json(f"{c.PENDING}/gone.json", {"stack": "gone", "tip": a})
        open(f"{c.PENDING}/gone.bundle", "w").close()
        os.makedirs(f"{c.PENDING}/odd.json/x")
        self.assertEqual(self.run_verify(), (0, ""))                  # 남은 것이 없는지는 run_verify 가 본다
        self.assertEqual(self.tip(), a)

    def test_killed_run_does_not_block_the_others(self):
        """검증이 도중에 죽으면 다음 실행은 그 스택을 미루고 나머지를 본다. 그대로 두면 같은 것에서 또 죽는다."""
        self.commit()
        self.cfg["stacks"] = {"bad": dict(self.cfg["stacks"]["web"]), **self.cfg["stacks"]}
        self.hand()
        c.write_json(f"{c.PENDING}/bad.json", {"stack": "bad"})
        open(f"{c.PENDING}/bad.bundle", "w").close()
        orig = verify.process
        self.addCleanup(setattr, verify, "process", orig)

        def die(name, st, cfg):
            raise SystemExit("시간 초과")                             # except Exception 에 걸리지 않는다(systemd 가 죽인 것처럼)
        verify.process = die
        with self.assertRaises(SystemExit):
            verify.main()
        self.assertTrue(os.path.exists(f"{c.PENDING}/bad.json"))
        seen = []
        verify.process = lambda name, st, cfg: seen.append(name)
        _, err = self.run_verify()
        self.assertEqual(seen, ["web"])
        self.assertIn("[bad] 앞선 검증이 끝나지 못해", err)
        self.assertIn("bad", c.read_json(c.verify_failures()))
        self.assertFalse(os.path.exists(verify.running_path()))

    def test_full_disk_does_not_leave_the_marker(self):
        """보는 스택을 적지 못해도 검증하고 표시를 정리한다. 남으면 systemd 가 쉬지 않고 다시 깨운다."""
        a = self.commit()
        self.hand()
        orig = c.write_json
        self.addCleanup(setattr, c, "write_json", orig)

        def full(path, *x, **k):
            if path == verify.running_path():
                raise OSError(28, "No space left on device")
            return orig(path, *x, **k)
        c.write_json = full
        self.assertIn("적지 못함", self.run_verify()[1])
        self.assertEqual(self.tip(), a)

    def test_unreadable_config_waits_before_the_next_round(self):
        """표시가 남아 있어 끝나자마자 다시 깨어난다. 설정을 고칠 때까지 쉬어 가며 돈다."""
        def broken():
            raise ValueError("projects.toml")
        c.load_config, slept, orig = broken, [], verify.time.sleep
        self.addCleanup(setattr, verify.time, "sleep", orig)
        verify.time.sleep = slept.append
        with self.assertRaises(ValueError):
            verify.main()
        self.assertEqual(slept, [10])

    def test_tip_comes_from_git(self):
        """마지막 커밋은 넘겨받은 json 이 아니라 묶음에서 git 이 읽은 값이다."""
        a = self.commit()
        self.hand()
        self.assertEqual(self.run_verify(), (0, ""))
        self.assertEqual(self.tip(), a)
        with open(f"{c.PUB}/web.tip") as f:
            self.assertEqual(f.read().strip(), a)
        self.assertEqual(c.read_json(c.verify_failures(), {}), {})

    def test_broken_bundle_is_noted_and_asked_again(self):
        """앞선 커밋이 보관소에 없는 묶음: 실패를 적고, 다음에 전체를 받도록 받은 표시를 지운다."""
        a = self.commit()
        b = self.commit()
        with open(f"{c.PUB}/web.tip", "w") as f:
            f.write(a + "\n")
        self.hand(f"{a}..main")
        rc, err = self.run_verify()
        self.assertEqual(rc, 1)
        self.assertIn("[web] 묶음 확인 실패", err)
        self.assertFalse(os.path.exists(f"{c.PUB}/web.tip"))
        self.assertIsNone(self.tip())
        self.assertIn("묶음 확인 실패", c.read_json(c.verify_failures())["web"]["error"])
        self.hand()
        self.assertEqual(self.run_verify()[0], 0)
        self.assertEqual(self.tip(), b)
        self.assertEqual(c.read_json(c.verify_failures()), {})

    def test_only_plain_files_are_taken(self):
        """root 로 읽으므로 링크를 따라가지 않고, FIFO 에서 멈추지 않는다."""
        if os.name == "nt":
            self.skipTest("Linux 에서만")
        self.commit()
        self.git("bundle", "create", "-q", f"{self.d}/real.bundle", "main")
        os.symlink(f"{self.d}/real.bundle", f"{c.PENDING}/web.bundle")
        self.hand(spec=None)
        self.assertIn("묶음을 읽지 못함", self.run_verify()[1])
        os.mkfifo(f"{c.PENDING}/web.bundle")
        self.hand(spec=None)
        self.assertIn("묶음을 읽지 못함", self.run_verify()[1])
        self.assertIsNone(self.tip())


if __name__ == "__main__":
    unittest.main()
