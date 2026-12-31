"""앱 밖 알림 테스트: 형식별 본문, 커서, 실패했을 때 다시 보내기. 받는 쪽은 이 PC 안의 가짜 서버다."""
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
        c.emit("deploy_failed", "critical", "옛 이벤트", "처음 돌기 전의 것")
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

        # 실패하면 커서를 넘기지 않고, 풀리면 그 이벤트부터 다시 보낸다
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

    def test_redirect_and_broken_answer_are_failures(self):
        """다른 주소로 넘기는 답과 HTTP 가 아닌 답은 실패다. 보낸 것으로 알고 커서를 넘기면 그 알림은 사라진다."""
        import socket
        notify.main()
        c.emit("x", "critical", "이벤트", "")
        at = open(f"{notify.DIR}/cursor").read()
        hook = f"http://127.0.0.1:{self.srv.server_address[1]}/hook"
        s = socket.socket()
        self.addCleanup(s.close)
        s.bind(("127.0.0.1", 0))
        s.listen(8)
        answer = [b""]

        def serve():
            while True:
                try:
                    conn = s.accept()[0]
                except OSError:
                    return
                with conn:
                    conn.recv(65536)
                    conn.sendall(answer[0])
        threading.Thread(target=serve, daemon=True).start()
        self.conf("discord", url=f"http://127.0.0.1:{s.getsockname()[1]}/")
        for text in (f"HTTP/1.1 302 Found\r\nLocation: {hook}\r\nContent-Length: 0\r\n\r\n", "garbage\r\n\r\n"):
            answer[0] = text.encode()
            self.assertEqual(notify.main(), 1, text)
            self.assertFalse(json.load(open(f"{notify.DIR}/health.json"))["ok"])
            self.assertEqual(open(f"{notify.DIR}/cursor").read(), at)
            with self.assertRaises(ValueError):
                notify.test()
        self.assertEqual(self.got, [])

    def test_event_numbers_past_six_digits(self):
        with open(c.EVENTS, "w") as f:
            f.write(json.dumps({"id": "999999", "at": c.now(), "severity": "critical", "type": "x", "title": "앞"}) + "\n")
        notify.main()                                                     # 커서를 999999 에 둔다
        c.emit("x", "critical", "일곱 자리 이벤트", "")                     # 1000000
        self.assertEqual(notify.main(), 0)
        self.assertEqual(len(self.got), 1)                                # 문자열로 비교하면 "1000000" < "999999" 라 못 보낸다
        self.assertEqual(open(f"{notify.DIR}/cursor").read().strip(), "1000000")
        self.assertEqual(notify.main(), 0)
        self.assertEqual(len(self.got), 1)
        open(f"{notify.DIR}/cursor", "w").write("abc\n")                  # 번호가 아닌 커서는 지금 위치로 다시 잡는다
        self.assertEqual(notify.main(), 0)
        self.assertEqual((len(self.got), open(f"{notify.DIR}/cursor").read().strip()), (1, "1000000"))

    def test_readable_formats_leave_out_address_and_key(self):
        """사람이 읽는 알림에는 요청한 주소와 키 지문을 싣지 않는다. json 에는 그대로 둔다. Slack 표기는 글자로 보낸다."""
        ev = {"id": "000001", "severity": "critical", "type": "signer_pending", "title": "키 <!channel> 등록 요청",
              "ip": "203.0.113.9", "fingerprint": "SHA256:" + "Q" * 43,
              "detail": "203.0.113.9에서 pc1 키를 요청했습니다. 지문은 SHA256:" + "Q" * 43 + "입니다."}
        for fmt in ("discord", "slack", "ntfy"):
            body = notify.build(ev, {"name": "home", "format": fmt})[0].decode()
            self.assertNotIn("203.0.113.9", body, fmt)
            self.assertNotIn("Q" * 43, body, fmt)
            self.assertIn("어떤 주소에서", body, fmt)
        slack = json.loads(notify.build(ev, {"name": "home", "format": "slack"})[0])["text"]
        self.assertIn("&lt;!channel&gt;", slack)
        self.assertNotIn("<!channel>", slack)
        raw = json.loads(notify.build(ev, {"name": "home", "format": "json"})[0])
        self.assertEqual(raw["event"]["ip"], "203.0.113.9")
        # 서버에서 한 일은 ip 가 "local" 이다. 주소가 아니므로 저장소 이름 속의 같은 글자를 지우지 않는다
        ev = {"id": "000002", "severity": "critical", "type": "stack_added", "title": "local-api 스택 추가", "ip": "local",
              "detail": "서버에서 octocat/local-api의 main 브랜치를 추가했습니다."}
        for fmt in ("discord", "slack", "ntfy"):
            self.assertIn("octocat/local-api", notify.build(ev, {"name": "home", "format": fmt})[0].decode(), fmt)

    def test_critical_events_outlive_the_trim(self):
        """이벤트 기록을 자를 때도 긴급 이벤트는 따로 남긴다."""
        self.addCleanup(setattr, c, "EVENTS_KEEP", c.EVENTS_KEEP)
        self.addCleanup(setattr, c, "EVENTS_CRITICAL_KEEP", c.EVENTS_CRITICAL_KEEP)
        c.EVENTS_KEEP, c.EVENTS_CRITICAL_KEEP = 10, 2
        for i in range(3):
            c.emit("x", "critical", f"긴급 {i}", "")
        for i in range(30):
            c.emit("x", "info", f"보통 {i}", "")
        titles = [json.loads(l)["title"] for l in open(c.EVENTS)]
        self.assertEqual(titles[:2], ["긴급 1", "긴급 2"])
        self.assertEqual(len(titles), 12)
        self.assertEqual(titles[-1], "보통 29")

    def test_lost_events_behind_a_kept_critical(self):
        """따로 남긴 긴급 이벤트 뒤에서 밀려난 이벤트도 센다. 나눠 보낼 때 같은 것을 두 번 세지 않는다."""
        c.emit("x", "info", "처음", "")
        notify.main()                                                    # 커서는 1
        rows = [2, 5] + list(range(10, 10 + notify.BATCH)) + [40]        # 빠진 것: 3·4, 6~9, 30~39
        with open(c.EVENTS, "a", encoding="utf-8") as f:
            for n in rows:
                f.write(json.dumps({"id": f"{n:06d}", "at": c.now(), "severity": "critical", "type": "x",
                                    "title": f"긴급 {n}"}) + "\n")
        notify.main()
        self.assertEqual(len(self.got), 1 + notify.BATCH)
        self.assertIn("이벤트 6건", json.loads(self.got[0][1])["content"])
        self.got.clear()
        notify.main()
        self.assertEqual(len(self.got), 1 + 3)                           # 28, 29, 40
        self.assertIn("이벤트 10건", json.loads(self.got[0][1])["content"])
        self.got.clear()
        notify.main()
        self.assertEqual(self.got, [])

    def test_health_values_are_cleaned(self):
        """알림 프로세스가 남긴 상태 값은 모양을 맞춰 쓴다(그 프로세스가 뚫려도 이벤트에 아무 글이나 넣지 못하게)."""
        from signet import collect
        os.makedirs(notify.DIR, exist_ok=True)
        with open(f"{notify.DIR}/health.json", "w") as f:
            json.dump({"ok": False, "error": "x\n\u202e<b>" + "y" * 500, "last_sent_at": "어제", "since": "2026-01-02T03:04:05Z"}, f)
        got = collect.notify_note()
        self.assertEqual(got, {"ok": False, "last_sent_at": None, "since": "2026-01-02T03:04:05Z"})
        ev = json.loads(open(c.EVENTS).readlines()[-1])
        self.assertEqual(ev["type"], "notify_failed")
        self.assertNotIn("\n", ev["detail"])
        self.assertNotIn("\u202e", ev["detail"])
        self.assertLess(len(ev["detail"]), 220)

    def test_batch_age_and_address(self):
        notify.main()
        for i in range(25):
            c.emit("x", "critical", f"이벤트 {i}", "")
        notify.main()
        self.assertEqual(len(self.got), notify.BATCH)                    # 한 번에 20건까지, 나머지는 다음에
        notify.main()
        self.assertEqual(len(self.got), 25)
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2 * 86400))
        nxt = f"{int(json.loads(open(c.EVENTS).readlines()[-1])['id']) + 1:06d}"
        with open(c.EVENTS, "a") as f:
            f.write(json.dumps({"id": nxt, "at": old, "severity": "critical", "type": "x", "title": "하루가 지난 이벤트"}) + "\n")
        notify.main()
        self.assertEqual(len(self.got), 25)
        # 보내기 전에 기록에서 밀려난 이벤트가 있으면(번호가 건너뛰면) 그 사실을 먼저 알린다
        with open(c.EVENTS, "a") as f:
            f.write(json.dumps({"id": f"{int(nxt) + 5:06d}", "at": c.now(), "severity": "critical", "type": "x",
                                "title": "뒤의 이벤트"}) + "\n")
        notify.main()
        self.assertEqual(len(self.got), 27)
        self.assertIn("4건", self.got[-2][1].decode())
        for bad in ("http://example.com/hook", "ftp://x", "https://a b"):   # https 만 받는다
            self.conf("discord", url=bad)
            self.assertIsNone(notify.settings())
        os.unlink(f"{self.d}/notify-url")
        self.assertEqual(notify.main(), 0)                                # 주소가 없으면 아무것도 하지 않는다
        with self.assertRaises(ValueError):
            notify.test()


if __name__ == "__main__":
    unittest.main()
