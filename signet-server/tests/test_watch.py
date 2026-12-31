"""감시 테스트(실제 git 으로)과 조회 토큰 명령(token.sh) 테스트."""
import contextlib
import hashlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import common as c, watch  # noqa: E402

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


class WatchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = self.d = tmp.name
        for p in ("mirror", "pending", "pub"):
            os.makedirs(f"{d}/{p}")
        self.cfg = {"stacks": {n: {"repo": "me/app", "branch": b} for n, b in (("dev", "dev"), ("prod", "main"))}}
        self.run = c.run
        for obj, name, value in ((c, "MIRROR", f"{d}/mirror"), (c, "PENDING", f"{d}/pending"), (c, "PUB", f"{d}/pub"),
                                 (c, "load_config", lambda: self.cfg), (c, "git_url", lambda st: f"{d}/{st['repo']}"),
                                 (c, "run", c.run)):
            self.addCleanup(setattr, obj, name, getattr(obj, name))
            setattr(obj, name, value)
        self.src = self.repo("me/app")
        self.git("branch", "dev")

    def repo(self, name):
        path = f"{self.d}/{name}"
        os.makedirs(path)
        subprocess.run(GIT + ["init", "-q", "-b", "main", path], check=True)
        subprocess.run(GIT + ["-C", path, "commit", "-q", "--allow-empty", "-m", "1"], check=True)
        return path

    def git(self, *args):
        return subprocess.run(GIT + ["-C", self.src, *args], check=True, capture_output=True, text=True).stdout.strip()

    def watch(self):
        """한 번 돈다. 반환: (종료 코드, 오류 출력)"""
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = watch.main()
        return rc, err.getvalue()

    def taken(self):
        """넘긴 것을 검증 프로세스가 받아 간 것처럼 정리한다. 반환: {스택: 넘긴 마지막 커밋}"""
        out = {}
        for fn in sorted(os.listdir(c.PENDING)):
            if fn.endswith(".json"):
                got = c.read_json(f"{c.PENDING}/{fn}")
                out[got["stack"]] = got["tip"]
                self.assertTrue(os.path.getsize(f"{c.PENDING}/{got['stack']}.bundle"))
                with open(f"{c.PUB}/{got['stack']}.tip", "w") as f:
                    f.write(got["tip"] + "\n")
        for fn in os.listdir(c.PENDING):
            os.unlink(f"{c.PENDING}/{fn}")
        return out

    def test_big_files_are_packed_lean(self):
        """비슷한 큰 파일이 여럿이어도 메모리를 정한 만큼만 쓰게 한다. 끝까지 돌면 그때를 적는다."""
        calls = []
        c.run = lambda cmd, **k: (calls.append(cmd), self.run(cmd, **k))[1]
        self.assertEqual(self.watch(), (0, ""))
        for what in ("fetch", "bundle"):
            got = [x for x in calls if what in x]
            self.assertTrue(got and all("core.bigFileThreshold=8m" in x and "pack.windowMemory=64m" in x for x in got), what)
        self.assertTrue(c.TS_RE.match(c.read_json(c.watch_done())["at"]))

        def killed(cmd, **k):
            return (-9, "", "") if "bundle" in cmd else self.run(cmd, **k)
        c.run = killed
        self.taken()
        self.git("commit", "-q", "--allow-empty", "-m", "2")
        self.assertIn("강제로 끝남", self.watch()[1])

    def test_killed_run_leaves_nothing_in_the_way(self):
        """도중에 죽은 git 이 남긴 잠금과 조각은 오래되면 정리한다. 두면 그 스택은 다시 받지 못한다."""
        self.assertEqual(self.watch(), (0, ""))
        self.taken()
        mirror = next(p for p, _, files in os.walk(c.MIRROR) if "HEAD" in files)
        left = [f"{mirror}/refs/heads/main.lock", f"{mirror}/packed-refs.lock", f"{mirror}/objects/pack/tmp_pack_x"]
        for p in left:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w").close()
        c.clear_stale_git(mirror)
        self.assertTrue(all(os.path.exists(p) for p in left))           # 방금 만든 것은 지금 도는 git 의 것일 수 있다
        for p in left:
            os.utime(p, (1, 1))
        for p in (f"{c.PENDING}/prod.bundle.tmp", f"{c.PENDING}/prod.bundle.tmp.lock"):
            open(p, "w").close()
        self.git("commit", "-q", "--allow-empty", "-m", "2")
        self.assertEqual(self.watch(), (0, ""))
        self.assertEqual(self.taken(), {"prod": self.git("rev-parse", "main")})
        self.assertFalse(any(os.path.exists(p) for p in left))

    def test_next_run_starts_after_the_one_that_was_cut(self):
        """한 저장소가 매번 시간을 다 써도 뒤의 스택까지 차례가 온다."""
        orig, seen = watch.check, []
        self.addCleanup(setattr, watch, "check", orig)

        def cut(name, *a):
            seen.append(name)
            if name == "dev":
                raise SystemExit("시간 초과")                    # systemd 가 죽인 것처럼
        watch.check = cut
        for _ in range(2):
            with self.assertRaises(SystemExit):
                self.watch()
        self.assertEqual(seen, ["dev", "prod", "dev"])
        watch.check = lambda name, *a: seen.append(name)
        seen.clear()
        self.watch()
        self.watch()
        # 같은 스택에서 두 번 잇달아 끊겼으면 다음에는 그 스택을 맨 먼저 본다. 끝까지 돌면 처음부터 본다
        self.assertEqual(seen, ["dev", "prod", "dev", "prod"])

    def test_stack_that_is_always_cut_gets_a_turn(self):
        """앞의 스택들이 시간을 다 써서 끊기는 맨 뒤의 스택도 차례가 온다. 멈춘 스택 하나가 다른 스택을 내내 막지도 못한다."""
        names = ["a", "b", "c"]
        self.assertEqual(watch.in_turn(names, (None, 0)), ["a", "b", "c"])
        self.assertEqual(watch.in_turn(names, ("c", 1)), ["a", "b", "c"])       # 처음 끊기면 그 스택이 맨 뒤
        self.assertEqual(watch.in_turn(names, ("c", 2)), ["c", "a", "b"])       # 또 끊기면 이번에는 맨 먼저
        self.assertEqual(watch.in_turn(names, ("c", 3)), ["a", "b", "c"])       # 맨 먼저 보고도 끊기면 다시 맨 뒤(멈춘 스택)
        self.assertEqual(watch.in_turn(names, ("b", 1)), ["c", "a", "b"])
        self.assertEqual(watch.in_turn(names, ("b", 2)), ["b", "c", "a"])
        self.assertEqual(watch.in_turn(names, ("gone", 2)), ["a", "b", "c"])
        # 끊긴 횟수는 감시가 스택을 보기 시작할 때 적는다
        self.cfg["stacks"]["last"] = {"repo": "me/app", "branch": "main"}
        orig, seen = watch.check, []
        self.addCleanup(setattr, watch, "check", orig)

        def cut(name, *a):
            seen.append(name)
            if name == "last" and len(seen) < 8:
                raise SystemExit("시간 초과")
        watch.check = cut
        for _ in range(2):
            with self.assertRaises(SystemExit):
                self.watch()
        self.assertEqual((seen, c.read_json(c.watch_at(), {})), (["dev", "prod", "last"] * 2, {"stack": "last", "times": 2}))
        with self.assertRaises(SystemExit):
            self.watch()
        self.assertEqual(seen[6:], ["last"])
        self.assertEqual(c.read_json(c.watch_at(), {}), {"stack": "last", "times": 3})
        self.watch()
        self.assertEqual(seen[7:], ["dev", "prod", "last"])
        for junk in ([], {"stack": 3}, {"stack": "dev", "times": True}, {"stack": "dev", "times": -1}):
            c.write_json(c.watch_at(), junk)
            self.assertEqual(watch.last_cut(), (None, 0) if not isinstance(junk, dict) or junk.get("stack") != "dev" else ("dev", 1))

    def test_failed_write_leaves_no_piece(self):
        with self.assertRaises(TypeError):
            c.write_json(f"{self.d}/x.json", {"a": object()})
        self.assertEqual([fn for fn in os.listdir(self.d) if fn.startswith("x.json")], [])

    def test_unreadable_config_is_noted(self):
        """감시가 설정을 읽지 못하면 어느 스택도 받지 못한다. 수집이 모든 스택의 실패로 알리게 적어 둔다."""
        def denied():
            raise PermissionError(13, "Permission denied", "/etc/signet/stacks.d/web.toml")
        ok, c.load_config = c.load_config, denied
        c.write_json(c.watch_failures(), {"dev": {"error": "x", "since": c.now(), "at": c.now()}})
        with self.assertRaises(PermissionError):
            self.watch()
        got = c.read_json(c.watch_failures())
        self.assertEqual(set(got), {"dev", "*"})
        self.assertIn("web.toml: Permission denied", got["*"]["error"])
        self.assertNotIn("/etc", got["*"]["error"])
        c.load_config = ok
        self.assertEqual(self.watch(), (0, ""))
        self.assertEqual(c.read_json(c.watch_failures()), {})

    def test_deleted_branch_does_not_stop_the_others(self):
        """한 저장소의 브랜치 하나가 지워져도 다른 브랜치를 보는 스택은 계속 받는다."""
        self.assertEqual(self.watch(), (0, ""))
        self.assertEqual(set(self.taken()), {"dev", "prod"})
        self.assertEqual(self.watch(), (0, ""))
        self.assertEqual(self.taken(), {})                               # 새 커밋이 없으면 넘기지 않는다

        self.git("branch", "-D", "dev")
        self.git("commit", "-q", "--allow-empty", "-m", "2")
        rc, err = self.watch()
        self.assertEqual(self.taken(), {"prod": self.git("rev-parse", "main")})
        self.assertEqual(rc, 1)
        self.assertIn("[dev] 조회 실패: dev 브랜치가 저장소에 없음", err)
        self.assertNotIn("[prod]", err)

    def test_branch_with_the_same_ending_is_not_the_branch(self):
        """git ls-remote 는 a/refs/heads/main 도 함께 준다. 그 브랜치로 새 커밋을 가리거나 대신할 수 없다."""
        self.git("branch", "a/refs/heads/main")
        self.watch()
        self.taken()
        self.git("commit", "-q", "--allow-empty", "-m", "2")
        self.assertEqual(self.watch(), (0, ""))
        self.assertEqual(self.taken(), {"prod": self.git("rev-parse", "main")})
        self.cfg["stacks"] = {"prod": {"repo": "me/app", "branch": "gone"}}
        self.git("branch", "a/refs/heads/gone")
        self.assertIn("gone 브랜치가 저장소에 없음", self.watch()[1])

    def test_one_stack_failing_does_not_stop_the_rest(self):
        """한 저장소가 답하지 않거나 뜻밖의 오류가 나도 그 뒤의 스택은 확인한다."""
        self.cfg["stacks"] = {"slow": {"repo": "me/slow", "branch": "main"}, "prod": {"repo": "me/app", "branch": "main"}}
        for exc, text in ((subprocess.TimeoutExpired("git", 40), "[slow] 시간 초과: 40초"), (OSError("x"), "[slow] OSError: x")):
            def run(cmd, exc=exc, **kw):
                if any(str(a).endswith("me/slow") for a in cmd):
                    raise exc
                return self.run(cmd, **kw)
            c.run = run
            rc, err = self.watch()
            self.assertEqual(rc, 1)
            self.assertIn(text, err)
            self.assertEqual(set(self.taken()), {"prod"})
            os.unlink(f"{c.PUB}/prod.tip")


    def test_failures_are_noted(self):
        """실패를 스택마다 적어 둔다(수집 프로세스가 읽어 알린다). 이어지는 동안 처음 시각을 지키고, 풀리면 지운다."""
        def noted():
            return c.read_json(c.watch_failures(), {})
        self.git("branch", "-D", "dev")
        self.watch()
        got = noted()
        self.assertEqual((list(got), got["dev"]["error"]), (["dev"], "조회 실패: dev 브랜치가 저장소에 없음"))
        c.write_json(c.watch_failures(), {"dev": dict(got["dev"], since="2026-12-24T00:00:00Z"), "gone": got["dev"]})
        self.watch()
        got = noted()
        self.assertEqual((list(got), got["dev"]["since"]), (["dev"], "2026-12-24T00:00:00Z"))     # 설정에 없는 스택은 지운다
        self.git("branch", "dev")
        self.watch()
        self.assertEqual(noted(), {})
        # 넘긴 커밋을 검증 프로세스가 가져가지 않는다
        self.watch()
        self.assertEqual(noted(), {})
        old = os.stat(f"{c.PENDING}/dev.json").st_mtime - watch.STUCK - 60
        os.utime(f"{c.PENDING}/dev.json", (old, old))
        self.assertEqual(self.watch()[0], 1)
        self.assertEqual(list(noted()), ["dev"])

    def test_reason_is_readable(self):
        self.assertTrue(watch.why("git@github.com: Permission denied (publickey).\nfatal: x").startswith("배포 키가 거부됨 (git@github.com"))
        changed = "@" * 59 + "\n@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n" + "@" * 59 + "\nHost key verification failed."
        self.assertTrue(watch.why(changed).startswith("저장소 서버의 호스트 키가 바뀜 (WARNING"))
        self.assertEqual(watch.why("fatal: something\n else"), "fatal: something else")


class TokenCommandTest(unittest.TestCase):
    """token.sh 는 '<sha256> <기기> [계정]' 줄에서 기기 이름만 본다."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        with open(os.path.join(os.path.dirname(__file__), "..", "token.sh"), encoding="utf-8") as f:
            text, n = re.subn(r"(?m)^F=.*$", "F=ops-tokens", f.read())
        self.assertEqual(n, 1)
        with open(f"{self.dir}/token.sh", "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        h = lambda s: hashlib.sha256(s.encode()).hexdigest()    # noqa: E731
        with open(f"{self.dir}/ops-tokens", "w", newline="\n") as f:
            f.write(f"# my-pc\n{h('a')} my-pc\n{h('b')} laptop yoon\n{h('c')} desk.1 yoon\n{h('d')} deskx1 yoon\n")

    def sh(self, *args):
        return subprocess.run(["bash", "token.sh", *args], cwd=self.dir, capture_output=True).returncode

    def devices(self):
        with open(f"{self.dir}/ops-tokens") as f:
            return [ln.split()[1] for ln in f if not ln.startswith("#")]

    def test_revoke(self):
        self.assertEqual(self.sh("revoke", "laptop"), 0)                 # 앱으로 등록한 기기(셋째 칸에 계정)
        self.assertEqual(self.devices(), ["my-pc", "desk.1", "deskx1"])
        self.assertEqual(self.sh("revoke", "my-pc"), 0)                  # token.sh 로 낸 토큰
        self.assertEqual(self.sh("revoke", "desk.1"), 0)                 # 점은 아무 글자가 아니다
        self.assertEqual(self.devices(), ["deskx1"])
        for name in ("yoon", "laptop", "desk", ".*", "", "x/d;s/a"):     # 계정 이름, 없는 기기, 이름이 아닌 것
            self.assertEqual(self.sh("revoke", name), 1, name)
        self.assertEqual(self.devices(), ["deskx1"])

    def test_add(self):
        self.assertEqual(self.sh("add", "laptop"), 1)                    # 앱으로 등록한 기기와 같은 이름
        self.assertEqual(self.sh("add", "yoon"), 0)                      # 계정 이름과 같은 것은 괜찮다
        self.assertEqual(self.devices(), ["my-pc", "laptop", "desk.1", "deskx1", "yoon"])


if __name__ == "__main__":
    unittest.main()
