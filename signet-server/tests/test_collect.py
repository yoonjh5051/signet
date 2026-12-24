"""수집 시험: 다른 부품과 같은 파일을 쓸 때, docker 가 답하지 못할 때."""
import json
import os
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
        """GitHub 에 묻는 동안 검증 부품이 새 커밋을 적으면 그것을 남긴다. 되돌리면 새 커밋이 배포되지 않는다."""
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

    def test_unknown_charge(self):
        self.assertIn("80%", collect.charge({"charge_pct": 80}))
        self.assertNotIn("None", collect.charge({"charge_pct": None}))


if __name__ == "__main__":
    unittest.main()
