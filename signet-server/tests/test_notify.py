"""앱 밖 알림 시험: 형식별 본문, 커서, 실패했을 때 다시 보내기. 받는 쪽은 이 PC 안의 가짜 서버다."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import common as c, notify  # noqa: E402


class NotifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        os.makedirs(f"{d}/state")
        c.ETC, c.STATE, c.EVENTS, c.VAR = d, f"{d}/state", f"{d}/state/events.jsonl", d
        notify.DIR = f"{d}/notify"
        self.got, self.fail = [], False
        test = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if test.fail:
                    self.send_response(500)
                else:
                    test.got.append((dict(self.headers), body))
                    self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        os.environ["SIGNET_NOTIFY_ALLOW_HTTP"] = "1"
        self.conf("discord")

    def tearDown(self):
        os.environ.pop("SIGNET_NOTIFY_ALLOW_HTTP", None)
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def conf(self, fmt, sev="critical", url=None):
        open(f"{self.d}/projects.toml", "w").write(f'[notify]\nformat = "{fmt}"\nmin_severity = "{sev}"\n[host]\nname = "home"\n')
        open(f"{self.d}/notify-url", "w").write((url or f"http://127.0.0.1:{self.srv.server_address[1]}/hook") + "\n")

    def test_formats_cursor_and_retry(self):
        c.emit("deploy_failed", "critical", "옛 사건", "처음 돌기 전의 것")
        self.assertEqual(notify.main(), 0)                               # 처음: 과거는 보내지 않고 위치만 잡는다
        self.assertEqual(self.got, [])
        c.emit("commit_seen", "info", "shop 서명 확인", "")
        c.emit("deploy_failed", "critical", "shop 배포 실패", "컨테이너 교체·확인", ip="1.2.3.4")
        c.emit("notify_failed", "critical", "알림 자신의 상태", "")       # 밖으로 보내지 않는다
        self.assertEqual(notify.main(), 0)
        self.assertEqual(len(self.got), 1)
        body = json.loads(self.got[0][1])
        self.assertIn("[home] shop 배포 실패\n컨테이너 교체·확인", body["content"])
        self.assertEqual(body["allowed_mentions"], {"parse": []})
        self.assertNotIn("1.2.3.4", body["content"])                     # 주소는 json 형식에만 싣는다
        self.assertEqual(notify.main(), 0)                               # 같은 것을 다시 보내지 않는다
        self.assertEqual(len(self.got), 1)
        h = json.load(open(f"{notify.DIR}/health.json"))
        self.assertTrue(h["ok"] and h["last_sent_at"])

        # 실패하면 커서를 넘기지 않고, 풀리면 그 사건부터 다시 보낸다
        self.fail = True
        c.emit("deploy_rejected", "critical", "docs 배포 거부", "서명 없음")
        self.assertEqual(notify.main(), 1)
        self.assertFalse(json.load(open(f"{notify.DIR}/health.json"))["ok"])
        self.fail = False
        self.assertEqual(notify.main(), 0)
        self.assertIn("docs 배포 거부", json.loads(self.got[-1][1])["content"])

        for fmt, check in (("slack", lambda b, h: self.assertIn("shop", json.loads(b)["text"])),
                           ("json", lambda b, h: self.assertEqual((json.loads(b)["server"], json.loads(b)["event"]["ip"]), ("home", "9.9.9.9"))),
                           ("ntfy", lambda b, h: self.assertEqual((h["Priority"], b.decode()), ("high", "[home] shop 경고\n설명")))):
            self.conf(fmt, "warning")
            c.emit("x", "warning", "shop 경고", "설명", ip="9.9.9.9")
            self.assertEqual(notify.main(), 0)
            check(self.got[-1][1], self.got[-1][0])

    def test_event_numbers_past_six_digits(self):
        with open(c.EVENTS, "w") as f:
            f.write(json.dumps({"id": "999999", "at": c.now(), "severity": "critical", "type": "x", "title": "앞"}) + "\n")
        notify.main()                                                     # 커서를 999999 에 둔다
        c.emit("x", "critical", "일곱 자리 사건", "")                     # 1000000
        self.assertEqual(notify.main(), 0)
        self.assertEqual(len(self.got), 1)                                # 문자열로 비교하면 "1000000" < "999999" 라 못 보낸다
        self.assertEqual(open(f"{notify.DIR}/cursor").read().strip(), "1000000")
        self.assertEqual(notify.main(), 0)
        self.assertEqual(len(self.got), 1)
        open(f"{notify.DIR}/cursor", "w").write("abc\n")                  # 번호가 아닌 커서는 지금 위치로 다시 잡는다
        self.assertEqual(notify.main(), 0)
        self.assertEqual((len(self.got), open(f"{notify.DIR}/cursor").read().strip()), (1, "1000000"))

    def test_batch_age_and_address(self):
        notify.main()
        for i in range(25):
            c.emit("x", "critical", f"사건 {i}", "")
        notify.main()
        self.assertEqual(len(self.got), notify.BATCH)                    # 한 번에 20건까지, 나머지는 다음에
        notify.main()
        self.assertEqual(len(self.got), 25)
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2 * 86400))
        with open(c.EVENTS, "a") as f:
            f.write(json.dumps({"id": "000999", "at": old, "severity": "critical", "type": "x", "title": "하루가 지난 사건"}) + "\n")
        notify.main()
        self.assertEqual(len(self.got), 25)
        for bad in ("http://example.com/hook", "ftp://x", "https://a b"):   # https 만 받는다
            self.conf("discord", url=bad)
            self.assertIsNone(notify.settings())
        os.unlink(f"{self.d}/notify-url")
        self.assertEqual(notify.main(), 0)                                # 주소가 없으면 아무것도 하지 않는다
        with self.assertRaises(ValueError):
            notify.test()


if __name__ == "__main__":
    unittest.main()
