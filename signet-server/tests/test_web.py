"""웹 화면(web/app.js) 테스트. node 가 있을 때만 돈다(CI 의 러너에는 있다). 화면 자체에는 node 가 필요 없다."""
import json
import os
import shutil
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


@unittest.skipUnless(shutil.which("node"), "node 없음")
class WebPageTest(unittest.TestCase):
    def test_events(self):
        """알림 탭은 새 알림을 바로 그린다. 로그인이 바뀌면 앞 계정의 조회는 답이 오든 끊기든 버린다."""
        for how in ("late", "drop"):
            r = subprocess.run(["node", os.path.join(HERE, "web_page.js"), os.path.join(HERE, "..", "web", "app.js"), how],
                               capture_output=True, text=True, encoding="utf-8", timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout), {"drawn": 1, "watch": 1, "badge": [1, 1], "still": True,
                                                    "polls": ["bob"], "old": 0, "same": 1, "after": ["bob"]}, how)

    def test_failed_requests_do_not_stick(self):
        """한 번 실패한 조회는 그렇게 알리고 다시 받는다. 첫 알림 조회가 실패하면 지난 알림부터 다시 받는다."""
        r = subprocess.run(["node", os.path.join(HERE, "web_page.js"), os.path.join(HERE, "..", "web", "app.js"), "flaky"],
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), {"err": 0, "early": 0, "first": ["/events?tail=1", "/events?tail=1"]})


if __name__ == "__main__":
    unittest.main()
