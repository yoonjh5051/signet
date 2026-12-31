"""수집 테스트: 다른 프로세스와 같은 파일을 쓸 때, docker 가 답하지 못할 때."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import collect, common as c  # noqa: E402

A, B = "a" * 40, "b" * 40


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.d = self.tmp.name
        os.makedirs(f"{d}/state/stacks")
        c.STATE, c.EVENTS = f"{d}/state", f"{d}/state/events.jsonl"

    def events(self):
        try:
            with open(c.EVENTS, encoding="utf-8") as f:
                return [(e["type"], e.get("container")) for e in map(json.loads, f)]
        except OSError:
            return []

    def test_expired_cert_is_not_negative_days(self):
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        for at, want in (("2027-01-20T00:00:00Z", None),
                         ("2026-12-30T12:00:00Z", ("인증서 만료 임박", "6일 남았습니다.")),
                         ("2026-12-24T20:00:00Z", ("인증서 만료 임박", "하루 안에 만료됩니다.")),
                         ("2026-12-21T12:00:00Z", ("인증서 만료", "2026-12-21T12:00:00Z에 만료됐습니다."))):
            self.assertEqual(collect.cert_warning(at, now), want)

    def test_backup_limit_is_reported(self):
        """앱이 경고에 적을 기한은 서버 설정의 값이다."""
        with open(f"{self.d}/a.dump", "w"):
            pass
        os.utime(f"{self.d}/a.dump", (time.time() - 30 * 3600,) * 2)
        got = collect.backups({"backups": {"day": {"dir": self.d, "pattern": "*.dump"},
                                           "slow": {"dir": self.d, "pattern": "*.dump", "max_age_hours": 50}}})
        self.assertEqual({k: (b["last_result"], b["max_age_hours"]) for k, b in got.items()},
                         {"day": ("stale", 26), "slow": ("ok", 50)})

    def test_ci_answer_does_not_overwrite_a_new_commit(self):
        """GitHub 에 묻는 동안 검증 프로세스가 새 커밋을 적으면 그것을 남긴다. 되돌리면 새 커밋이 배포되지 않는다."""
        p = f"{c.STATE}/stacks/web.json"
        cfg = {"mode": "enforce", "stacks": {"web": {"repo": "o/r", "branch": "main", "deploy_dir": f"{self.d}/web",
                                                     "ci_workflow": "ci.yml"}}}

        def ask(new):
            c.write_json(p, {"tip": A, "ci": {"state": "pending"}})

            def slow(st, tip):
                self.assertEqual(tip, A)
                if new:
                    c.write_json(p, {"tip": B, "ci": {"state": "unknown"}})
                return {"state": "passed", "total": 1}
            with mock.patch.object(c, "ci_state", slow):
                collect.stacks(cfg, {})
            s = c.read_json(p)
            return s["tip"], s["ci"]["state"]
        self.assertEqual(ask(new=False), (A, "passed"))
        self.assertEqual(ask(new=True), (B, "unknown"))

    def test_stalled_watch_is_reported(self):
        """저장소를 읽지 못하는 일이 이어지면 상태와 이벤트로 알린다. 한두 번의 끊김은 알리지 않는다."""
        self.addCleanup(setattr, c, "MIRROR", c.MIRROR)
        c.MIRROR = self.d
        ago = lambda s: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - s))    # noqa: E731
        cfg = {"mode": "enforce", "stacks": {n: {"repo": f"o/{n}", "branch": "main", "deploy_dir": f"{self.d}/{n}"} for n in ("web", "api")}}
        cfg["stacks"]["new"] = {"repo": "o/new", "branch": "main", "deploy_dir": f"{self.d}/new", "managed": True}
        for n in ("web", "api"):
            c.write_json(f"{c.STATE}/stacks/{n}.json", {"tip": A, "ci": {"state": "none"}})
        prev = {}

        def look(watch=None, verify=None):
            nonlocal prev
            c.write_json(c.watch_failures(), watch or {})
            c.write_json(c.verify_failures(), verify or {})
            prev = {"stacks": collect.stacks(cfg, prev)}
            return {x["name"]: x["watch_error"]["reason"] for x in prev["stacks"] if x.get("watch_error")}
        bad = lambda since, at=0, error="조회 실패: 배포 키가 거부됨": {"error": error, "since": ago(since), "at": ago(at)}   # noqa: E731
        self.assertEqual(look({"web": bad(120)}), {})
        self.assertEqual(self.events(), [])
        # 배포 키를 아직 등록하지 않은 새 스택은 "저장소 대기"로 따로 보인다
        self.assertEqual(look({"web": bad(900), "new": bad(900)}), {"web": "조회 실패: 배포 키가 거부됨"})
        look({"web": bad(960)})
        self.assertEqual([k for k, _ in self.events()], ["watch_failed"])               # 이어지는 동안 한 번만
        self.assertEqual(look({}, {"api": bad(900, error="묶음 확인 실패: x")}), {"api": "묶음 확인 실패: x"})
        self.assertEqual([k for k, _ in self.events()], ["watch_failed", "watch_recovered", "watch_failed"])
        self.assertEqual(look({}, {"api": bad(9000, at=7200)}), {})                    # 지나간 실패
        self.assertEqual(set(look({"*": bad(900, error="설정")})), {"web", "api"})     # 감시가 설정을 읽지 못하면 모두
        # 감시의 파일은 권한 없는 계정이 쓴다: 모양이 틀린 것은 버리고 글자는 다듬는다
        self.assertEqual(look({"web": bad(900, error="a\x1b[31m\nb" + "x" * 500), "api": {"since": "어제"}, "x": 3}),
                         {"web": ("a[31mb" + "x" * 500)[:200]})
        with open(c.watch_failures(), "w") as f:
            f.write("[1]")
        self.assertEqual(collect.receive_errors(), {})

    def test_watch_that_never_finishes_is_reported(self):
        """감시가 도중에 죽으면 실패를 적지 못한다. 끝까지 돈 때가 오래됐으면 모든 스택의 실패로 본다."""
        self.addCleanup(setattr, c, "MIRROR", c.MIRROR)
        c.MIRROR = self.d
        ago = lambda s: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - s))    # noqa: E731
        with mock.patch.object(collect.time, "clock_gettime", lambda _: 10 ** 6):
            self.assertEqual(collect.receive_errors(), {})              # 표시가 아직 없다(막 올린 서버)
            c.write_json(c.watch_done(), {"at": ago(60)})
            self.assertEqual(collect.receive_errors(), {})
            c.write_json(c.watch_done(), {"at": ago(3600)})
            self.assertEqual(list(collect.receive_errors()), ["*"])
            c.write_json(c.watch_done(), {"at": [1]})
            self.assertEqual(collect.receive_errors(), {})
        c.write_json(c.watch_done(), {"at": ago(3600)})
        with mock.patch.object(collect.time, "clock_gettime", lambda _: 100):
            self.assertEqual(collect.receive_errors(), {})              # 막 켠 서버

    def test_docker_silence_is_not_recovery(self):
        """docker 가 한 번 답하지 못했다고 "정상화"로 알리지 않는다. 그사이 정말 나아졌으면 그때 알린다."""
        bad = {"running": 1, "total": 2, "unhealthy": ["web-api-1"]}
        good = dict(bad, unhealthy=[])
        collect.container_changes(bad, bad, ["web"])           # 올린 직후: 지난 상태(status.json)와 견준다
        self.assertEqual(self.events(), [])
        collect.container_changes(None, bad, ["web"])
        collect.container_changes(bad, None, ["web"])
        self.assertEqual(self.events(), [])
        collect.container_changes(None, bad, ["web"])
        collect.container_changes(good, None, ["web"])
        self.assertEqual(self.events(), [("container_recovered", "web-api-1")])
        collect.container_changes(bad, good, ["web"])
        self.assertEqual(self.events()[1:], [("container_unhealthy", "web-api-1")])

    def test_commands_that_hang_do_not_stop_the_round(self):
        """docker·upsc·fail2ban 이 제때 답하지 않아도 수집은 끝난다. 막은 주소는 모르게 된 것이지 없어진 것이 아니다."""
        out = {"sshd": (0, "`- Banned IP list:\t2.2.2.2 1.1.1.1\n", "")}

        def run(cmd, **k):
            got = out.get(cmd[-1])
            if got is None:
                raise subprocess.TimeoutExpired(cmd, k["timeout"])
            return got
        with mock.patch.object(c, "run", run):
            self.assertIsNone(collect.containers())
            self.assertEqual(collect.ups({"host": {"ups": "apc"}})["status"], "unknown")
            self.assertEqual(collect.banned(), ["1.1.1.1", "2.2.2.2"])
            for bad in (None, (255, "", "Failed to access socket")):
                out["sshd"] = bad
                self.assertEqual(collect.banned(["1.1.1.1"]), ["1.1.1.1"])
            # 오래 묻지 못하면(fail2ban 을 껐다) 이미 풀렸을 주소를 계속 보여 주지 않는다. 마지막으로 안 목록은 남는다
            with mock.patch.object(c.time, "time", lambda at=c.time.time(): at + collect.BAN_KEEP + 1):
                self.assertEqual(collect.banned(["1.1.1.1"]), [])
            self.assertEqual(c.cache_get("banned", 0), (["1.1.1.1", "2.2.2.2"], False))
            out["sshd"] = (0, "Banned IP list:\t\n", "")
            self.assertEqual(collect.banned(["1.1.1.1"]), [])
            out["sshd"] = (127, "", "not found")                         # fail2ban 을 쓰지 않는 서버
            self.assertEqual(collect.banned(["1.1.1.1"]), [])

    def test_unknown_charge(self):
        self.assertIn("80%", collect.charge({"charge_pct": 80}))
        self.assertNotIn("None", collect.charge({"charge_pct": None}))


if __name__ == "__main__":
    unittest.main()
