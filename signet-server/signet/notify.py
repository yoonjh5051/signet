"""앱 밖 알림: 이벤트를 Discord·Slack·ntfy 나 임의의 주소로 내보낸다. PC 가 꺼져 있어도 긴급 이벤트를 받게 한다.

전용 계정(signet-notify)으로 1분마다 돈다. events.jsonl 을 읽기만 하고, 서버에서 밖으로 나가는 요청만 한다.
들어오는 길은 늘지 않는다. 알림이 막혀도 다른 프로세스는 영향받지 않는다.

    /etc/signet/projects.toml      [notify] format = "discord" | "slack" | "ntfy" | "json",  min_severity = "critical"
    /etc/signet/notify-url         보낼 주소 한 줄 (root:signet-notify 640). https 만 받는다. 없으면 아무것도 하지 않는다
    /var/lib/signet/notify/cursor  어디까지 보냈는지
    /var/lib/signet/notify/health.json   마지막 결과. 수집 프로세스가 읽어 notify_failed 이벤트를 낸다

이벤트의 내용(제목·설명·시각·서버 이름)이 그 서비스로 나간다. ip 와 지문은 json 형식에만 싣는다.
"""
import calendar
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request

from . import common as c

DIR = f"{c.VAR}/notify"
SEV = ("info", "warning", "critical")
FORMATS = ("discord", "slack", "ntfy", "json")
BATCH = 20                   # 한 번에 보내는 한도
MAX_AGE = 86400              # 이보다 오래된 이벤트는 버린다
SKIP = ("notify_failed", "notify_ok")     # 알림 자신의 상태는 밖으로 보내지 않는다
MARK = {"critical": "🔴", "warning": "🟠", "info": "🔵"}


def settings():
    """반환: {format, min_severity, name, url} 또는 None(주소가 없거나 쓸 수 없음)"""
    try:
        import tomllib
        with open(f"{c.ETC}/projects.toml", "rb") as f:
            cfg = tomllib.load(f)
    except (OSError, ValueError):
        cfg = {}
    n = cfg.get("notify") if isinstance(cfg.get("notify"), dict) else {}
    try:
        with open(f"{c.ETC}/notify-url", encoding="utf-8") as f:
            url = f.read().strip()
    except OSError:
        return None
    ok = url.startswith("https://") or (os.environ.get("SIGNET_NOTIFY_ALLOW_HTTP") == "1" and url.startswith("http://127.0.0.1"))
    if not ok or any(ch.isspace() for ch in url):
        return None
    name = (cfg.get("host") or {}).get("name") if isinstance(cfg.get("host"), dict) else None
    return {"format": n.get("format") if n.get("format") in FORMATS else "json",
            "min_severity": n.get("min_severity") if n.get("min_severity") in SEV else "critical",
            "name": name if isinstance(name, str) else None, "url": url}


def build(ev, s):
    """반환: (본문 bytes, 헤더 dict)"""
    head = f"[{s['name']}] " if s["name"] else ""
    title, detail = str(ev.get("title") or ""), str(ev.get("detail") or "")
    if s["format"] != "json":            # 사람이 읽는 형식에는 요청한 주소와 키 지문을 싣지 않는다(json 에만)
        for k, alt in (("ip", "어떤 주소"), ("fingerprint", "그 키")):
            v = ev.get(k)
            if isinstance(v, str) and len(v) >= 3 and (k != "ip" or c.is_address(v)):      # "local" 은 주소가 아니다
                detail = detail.replace(f"{v}에서", f"{alt}에서").replace(f"지문은 {v}입니다.", "").replace(v, alt)
    if s["format"] == "slack":           # <url|텍스트>, <!channel> 같은 표기를 글자로 보낸다
        title, detail = (x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") for x in (title, detail))
        head = head.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    sev = ev.get("severity") if ev.get("severity") in SEV else "info"
    if s["format"] == "ntfy":
        hd = {"Title": (head + title).encode("utf-8").decode("latin-1", "ignore") or "signet",
              "Priority": {"critical": "urgent", "warning": "high", "info": "default"}[sev],
              "Content-Type": "text/plain; charset=utf-8"}
        return (head + title + ("\n" + detail if detail else "")).encode("utf-8"), hd
    if s["format"] in ("discord", "slack"):
        text = f"{MARK[sev]} {head}{title}" + (f"\n{detail}" if detail else "")
        body = {"content": text[:1900], "allowed_mentions": {"parse": []}} if s["format"] == "discord" else {"text": text[:3000]}
    else:
        body = {"server": s["name"], "event": ev}
    return json.dumps(body, ensure_ascii=False).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"}


FAILED = (OSError, urllib.error.URLError, http.client.HTTPException, ValueError)     # 보내기의 실패


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """다른 주소로 넘기는 답을 따라가지 않는다. urllib 은 본문을 버리고 GET 으로 바꿔 따라가서, 로그인 화면의
    200 을 받고도 보낸 것으로 안다. 따라가지 않으면 HTTPError 가 난다."""
    def redirect_request(self, *a, **k):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def send(ev, s):
    body, hd = build(ev, s)
    req = urllib.request.Request(s["url"], data=body, method="POST", headers={"User-Agent": "signet-notify", **hd})
    with OPENER.open(req, timeout=15) as r:
        if not 200 <= r.status < 300:
            raise OSError(f"HTTP {r.status}")


def read_events():
    out = []
    try:
        with open(c.EVENTS, encoding="utf-8") as f:
            for ln in f:
                try:
                    ev = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(ev, dict) and isinstance(ev.get("id"), str):
                    out.append(ev)
    except OSError:
        pass
    return out


def _age(ev):
    try:
        return time.time() - calendar.timegm(time.strptime(ev["at"], "%Y-%m-%dT%H:%M:%SZ"))
    except (KeyError, ValueError, TypeError):
        return 0


def _write(name, text):
    tmp = f"{DIR}/{name}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, f"{DIR}/{name}")


def health(ok, error=None, sent=0):
    old = c.read_json(f"{DIR}/health.json", {}) or {}
    cur = {"ok": ok, "error": error, "checked_at": c.now(),
           "last_sent_at": c.now() if sent else old.get("last_sent_at"),
           "since": old.get("since") if old.get("ok") is ok else c.now()}
    _write("health.json", json.dumps(cur, ensure_ascii=False) + "\n")


def plan(todo, after, floor):
    """이번 주기에 처리할 이벤트와, 그 사이에서 빠진 이벤트 수. 반환: ([(이벤트, 보낼지)], 빠진 건수)

    번호는 1씩 늘어나므로 건너뛴 번호가 기록에서 밀려난 이벤트다. 기록을 자를 때 긴급 이벤트는 따로 남기므로
    (common.emit) 빈 곳은 맨 앞만이 아니라 남은 이벤트들 사이에도 생긴다. 이번에 지나갈 곳만 세고
    나머지는 다음 주기에 센다(같은 것을 두 번 알리지 않게).
    """
    out, wanted, lost, prev = [], 0, 0, after
    for ev in todo:
        want = (ev.get("type") not in SKIP and SEV.index(ev.get("severity") if ev.get("severity") in SEV else "info") >= floor
                and _age(ev) <= MAX_AGE)
        if want and wanted >= BATCH:
            break                                 # 나머지는 다음 주기에
        no = c.event_no(ev["id"])
        lost += max(0, no - prev - 1)
        prev = max(prev, no)
        wanted += want
        out.append((ev, want))
    return out, lost


def main():
    s = settings()
    if not s:
        return 0
    os.makedirs(DIR, mode=0o755, exist_ok=True)
    evs = read_events()
    try:
        with open(f"{DIR}/cursor", encoding="ascii") as f:
            cursor = f.read().strip()
    except OSError:
        cursor = None
    last = evs[-1]["id"] if evs else "000000"
    after = c.event_no(cursor)                   # 이벤트 번호는 숫자로 비교한다
    if after is None or after > (c.event_no(last) or 0):
        _write("cursor", last + "\n")            # 처음이거나 기록이 초기화됨: 과거는 보내지 않고 지금 위치부터
        return 0
    floor = SEV.index(s["min_severity"])
    todo = [e for e in evs if (c.event_no(e["id"]) or 0) > after]
    sent = 0
    # 보내기 전에 기록에서 밀려난 이벤트가 있다(이벤트가 쏟아졌다). 무엇이 빠졌는지 모르니 그 사실을 먼저 알린다.
    todo, lost = plan(todo, after, floor)
    if lost > 0:
        try:
            send({"id": todo[0][0]["id"], "at": c.now(), "severity": "critical", "type": "events_lost",
                  "title": "알림 일부를 보내지 못함",
                  "detail": f"이벤트 {lost}건이 알림으로 나가기 전에 기록에서 밀려났습니다. 앱에서 이벤트 기록을 확인해 주세요."}, s)
        except FAILED as e:
            health(False, f"{type(e).__name__}: {str(e)[:150]}", 0)
            return 1
        sent += 1
    for ev, want in todo:
        if want:
            try:
                send(ev, s)
            except FAILED as e:
                health(False, f"{type(e).__name__}: {str(e)[:150]}", sent)
                print(f"알림 실패: {type(e).__name__}: {e}", file=sys.stderr)
                return 1                          # 커서를 넘기지 않는다. 다음 주기에 이 이벤트부터 다시 보낸다
            sent += 1
        cursor = ev["id"]
        _write("cursor", cursor + "\n")
    health(True, None, sent)
    return 0


def test():
    """signet notify-test: 테스트 알림을 하나 보낸다(root 가 직접)."""
    s = settings()
    if not s:
        raise ValueError(f"보낼 주소가 없습니다. {c.ETC}/notify-url 에 https 주소 한 줄을 적어 주세요 "
                         "(sudo install -o root -g signet-notify -m 640 /dev/null /etc/signet/notify-url 로 만든 뒤 편집).")
    try:
        send({"id": "000000", "at": c.now(), "severity": "info", "type": "notify_test",
              "title": "signet 알림 테스트", "detail": "이 메시지가 보이면 알림이 정상으로 가고 있습니다."}, s)
    except FAILED as e:
        raise ValueError(f"보내지 못했습니다: {type(e).__name__}: {e}") from None
    return f"테스트 알림을 보냈습니다 (형식 {s['format']}, {s['min_severity']} 이상을 보냅니다)."


if __name__ == "__main__":
    sys.exit(main())
