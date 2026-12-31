"""수집: 서버 상태를 모아 status.json 을 만들고, 달라진 것을 이벤트로 남긴다. root, 1분마다."""
import calendar
import glob
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta

from . import common as c

KST = timezone(timedelta(hours=9))


def ask(cmd, timeout):
    """외부 명령의 (종료 코드, 출력). 제때 답하지 않으면 실패로 친다. 하나가 멈췄다고 수집 전체가 죽으면 안 된다."""
    try:
        rc, out, _ = c.run(cmd, env={"PATH": c.GIT_ENV["PATH"]}, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, ""
    return rc, out


def containers():
    rc, out = ask(["docker", "ps", "-a", "--format", "{{json .}}"], 30)
    if rc != 0:
        return None
    total = running = 0
    bad = []
    for line in out.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        total += 1
        state, status = d.get("State", ""), d.get("Status", "")
        if state == "running":
            running += 1
        if "(unhealthy)" in status or state in ("restarting", "dead"):
            bad.append(d.get("Names", "?"))
    return {"running": running, "total": total, "unhealthy": sorted(bad)}


def disks(cfg):
    res = []
    for m in cfg.get("host", {}).get("disks", ["/"]):
        try:
            u = shutil.disk_usage(m)
            res.append({"mount": m, "used_pct": round(u.used * 100 / u.total),
                        "free_gb": round(u.free / 1024 ** 3)})
        except OSError:
            res.append({"mount": m, "used_pct": None, "free_gb": None})
    return res


def ups(cfg):
    name = cfg.get("host", {}).get("ups")
    if not name:
        return None
    rc, out = ask(["upsc", name], 10)
    if rc != 0:
        return {"status": "unknown", "charge_pct": None, "runtime_s": None}
    kv = dict(l.split(": ", 1) for l in out.splitlines() if ": " in l)
    flags = kv.get("ups.status", "").split()
    status = "on_battery" if "OB" in flags else "online" if "OL" in flags else "unknown"
    num = lambda k: int(float(kv[k])) if kv.get(k, "").replace(".", "").isdigit() else None
    return {"status": status, "low_battery": "LB" in flags,
            "charge_pct": num("battery.charge"), "runtime_s": num("battery.runtime")}


def cert_expiry(cfg):
    host = cfg.get("host", {}).get("cert_host")
    if not host:
        return None
    v, fresh = c.cache_get("cert", 3600)
    if fresh:
        return v
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection(("127.0.0.1", 443), timeout=8) as s:
            with ctx.wrap_socket(s, server_hostname=host) as t:
                na = t.getpeercert()["notAfter"]
        v = datetime.fromtimestamp(ssl.cert_time_to_seconds(na), timezone.utc)\
            .strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OSError, ssl.SSLError, KeyError, ValueError):
        pass
    c.cache_put("cert", v)
    return v


def cert_warning(expires_at, now=None):
    """만료가 14일 안이거나 이미 지났으면 알림의 (제목, 내용). 만료된 뒤에도 마지막으로 본 만료 시각이 남아 있다."""
    left = datetime.strptime(expires_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) \
        - (now or datetime.now(timezone.utc))
    if left.total_seconds() <= 0:
        return "인증서 만료", f"{expires_at}에 만료됐습니다."
    if left.days < 1:
        return "인증서 만료 임박", "하루 안에 만료됩니다."
    if left.days < 14:
        return "인증서 만료 임박", f"{left.days}일 남았습니다."
    return None


def updates():
    v, fresh = c.cache_get("updates", 3600)
    if fresh:
        return v
    v = {"pending": None, "security": None}
    try:
        rc, out, err = c.run(["/usr/lib/update-notifier/apt-check"],
                             env={"PATH": c.GIT_ENV["PATH"]}, timeout=120)
        m = re.match(r"^(\d+);(\d+)$", (err or out).strip())
        if m:
            v = {"pending": int(m.group(1)), "security": int(m.group(2))}
    except Exception:
        pass
    c.cache_put("updates", v)
    return v


BAN_KEEP = 900          # 초


def banned(last=()):
    """막은 주소들. 묻지 못했으면(fail2ban 이 다시 시작하는 중 등) BAN_KEEP 동안은 last 를 그대로 둔다.

    더 오래 묻지 못하면 비운다(fail2ban 을 껐거나 sshd 감옥을 없앤 서버). 이미 풀린 주소를 계속 보여 주지 않는다.
    """
    rc, out = ask(["fail2ban-client", "status", "sshd"], 10)
    if rc == 127:                       # 쓰지 않는 서버
        return []
    m = re.search(r"Banned IP list:[ \t]*(.*)", out) if rc == 0 else None
    if m:
        now = sorted(m.group(1).split())
        c.cache_put("banned", now)
        return now
    return sorted(last) if c.cache_get("banned", BAN_KEEP)[1] else []


def backups(cfg):
    res = {}
    for name, b in cfg.get("backups", {}).items():
        newest = None
        try:
            files = glob.glob(os.path.join(b["dir"], b.get("pattern", "*")))
            if files:
                newest = max(os.path.getmtime(f) for f in files)
        except OSError:
            pass
        hours = b.get("max_age_hours", 26)
        ok = newest is not None and time.time() - newest < hours * 3600
        res[name] = {
            "last_ok_at": datetime.fromtimestamp(newest, timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ") if newest else None,
            "last_result": "ok" if ok else "stale",
            "max_age_hours": hours,
        }
    return res


def signers():
    """허용 키 목록을 지문으로 바꿔 내보낸다(공개 키는 비밀이 아니다)."""
    res = []
    try:
        with open(f"{c.ETC}/allowed_signers", encoding="utf-8") as f:
            lines = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    except OSError:
        lines = []
    for line in lines:
        parts = line.split()
        i = next((n for n, p in enumerate(parts) if p.startswith(("ssh-", "sk-", "ecdsa-"))), None)
        if i is None or i + 1 >= len(parts):
            continue
        rc, out, _ = c.run(["ssh-keygen", "-lf", "-"], env={"PATH": c.GIT_ENV["PATH"]},
                           input=" ".join(parts[i:i + 2]) + "\n", timeout=10)
        fp = out.split()[1] if rc == 0 and len(out.split()) > 1 else None
        res.append({"principal": parts[0], "key_type": parts[i], "fingerprint": fp,
                    "comment": " ".join(parts[i + 2:]) or None})
    return {"signers": res}


def watch_pub(repo):
    """저장소의 읽기 전용 배포 키(공개 키). 아직 GitHub 에 등록하지 않은 새 스택에 보여 준다."""
    try:
        with open(f"{c.ETC}/watch/{c.repo_key(repo)}_ed25519.pub", encoding="ascii") as f:
            return " ".join(f.read().split()[:2]) or None
    except OSError:
        return None


URL_RE = re.compile(r"^https://[A-Za-z0-9.-]{1,253}(:\d{1,5})?(/[\x21-\x7e]{0,200})?\Z")


def approval(name, st, dep, tip, sig=None):
    """승인을 받는 스택이면 {"required", "scope", "state", "commit", "since", "by", "approvers"}, 아니면 None.

    scope: "all"(approval = "required") 또는 "merges"(GitHub 병합으로 받은 배포만).
    required: 지금 마지막 커밋(판정 sig)을 올리려면 승인이 필요한가. "merges" 스택에서 직접 서명한 커밋이면 false 다.
    """
    if not c.approval_on(st):
        return None
    w, a = dep.get("waiting") or {}, c.read_json(c.approval_path(name))
    out = {"required": c.approval_needed(st, sig), "scope": "merges" if st["approval"] == "merges" else "all",
           "state": None, "commit": None, "since": None, "by": None, "approvers": st.get("approvers")}
    if isinstance(a, dict) and a.get("commit") == tip and a.get("decision") in ("approve", "reject"):
        out.update(state="approved" if a["decision"] == "approve" else "rejected", commit=tip, by=a.get("by"))
    elif w.get("approval") == "pending" and w.get("commit") == tip:
        since = w.get("approval_since")
        out.update(state="pending", commit=tip,
                   since=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since)) if isinstance(since, int) else None)
    return out


def history_blocked(name, dep, tip):
    """마지막 커밋이 배포본에서 이어지지 않아 거부된 상태면 {"commit", "deployed"(, "accepted_by")}, 아니면 None.

    앱은 이 값이 있을 때만 "이력 이어 받기" 버튼을 보인다. 서명한 승인을 이미 받았으면 accepted_by 가 붙는다.
    """
    deployed = dep.get("deployed_commit")
    if not (tip and dep.get("attempt") == tip and dep.get("result") == "rejected" and dep.get("failed_step") == "이력"
            and isinstance(deployed, str) and c.SHA_RE.match(deployed)):
        return None
    out = {"commit": tip, "deployed": deployed}
    h = c.read_json(f"{c.STATE}/deploy/{name}.history")
    if (isinstance(h, dict) and h.get("commit") == tip and isinstance(h.get("by"), str) and h["by"]
            and isinstance(h.get("expires"), str) and h["expires"] >= c.now()):
        out["accepted_by"] = h["by"]
    return out


WATCH_SILENT = 1800                     # 감시가 이만큼 한 번도 끝까지 돌지 못하면 알린다(유닛의 시간 한도 900초의 두 배)
RECEIVE_GRACE = 600                     # 이만큼 이어진 실패만 알린다(한두 번의 끊김은 흔하다)


def receive_errors():
    """새 커밋을 받지 못하고 있는 스택. {이름: {"since", "reason"}}. 이름이 "*" 면 모든 스택(감시가 설정을 읽지 못함)

    감시가 저장소를 조회하지 못하거나 검증이 넘겨받은 커밋을 꺼내지 못하면 화면에는 마지막 상태가 그대로 남아
    "최신"처럼 보인다. 그 프로세스들이 적어 둔 실패(common.note_failure)를 읽어, 이어지고 있는 것만 돌려준다.
    """
    def read(path):
        try:                            # 감시의 파일은 권한 없는 계정이 쓴다: 링크·FIFO 를 따라가지 않는다
            got = json.loads(c.read_untrusted(path, 1 << 20))
        except (OSError, ValueError, RecursionError):
            return {}
        return got if isinstance(got, dict) else {}

    def secs(ts):
        try:
            return calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))
        except (TypeError, ValueError):
            return None
    out, now = {}, time.time()
    # 감시가 도중에 죽으면(메모리 부족, 시간 초과) 실패를 적지 못한다. 끝까지 돈 때가 오래됐는지로 안다.
    # 막 켠 서버에서는 꺼져 있던 동안이 오래된 것처럼 보이므로 그만큼 기다린다. 표시가 없으면(막 올린 서버) 보지 않는다.
    last = read(c.watch_done()).get("at")
    if secs(last) is not None and now - secs(last) > WATCH_SILENT and time.clock_gettime(time.CLOCK_BOOTTIME) > WATCH_SILENT:
        out["*"] = {"since": last, "reason": "감시 프로세스가 끝까지 돌지 못하고 있음. 서버에서 journalctl -u signet-watch 를 확인하세요"}
    # 검증의 실패는 감시가 다시 넘길 때(1분마다) 새로 적힌다. 오래된 것은 지나간 일이다(브랜치를 앞의 커밋으로 되돌린 경우)
    for path, live in ((c.watch_failures(), None), (c.verify_failures(), 1800)):
        for name, e in read(path).items():
            if not isinstance(e, dict) or name in out:
                continue
            since, at = secs(e.get("since")), secs(e.get("at"))
            if since is None or now - since < RECEIVE_GRACE or (live and (at is None or now - at > live)):
                continue
            text = e.get("error") if isinstance(e.get("error"), str) else "?"
            out[name] = {"since": e["since"], "reason": "".join(ch for ch in text if ch.isprintable())[:200]}
    return out


def stacks(cfg, prev):
    res = []
    stuck = receive_errors()
    for name, st in cfg["stacks"].items():
        s = c.read_json(f"{c.STATE}/stacks/{name}.json", {}) or {}
        tip = s.get("tip")
        # CI 가 아직 도는 중이면 다시 물어본다
        if tip and (s.get("ci") or {}).get("state") in ("pending", "unknown"):
            ci = c.ci_state(st, tip)                  # GitHub 에 묻는 동안 검증 프로세스가 새 커밋을 적을 수 있다
            with c.Lock("stacks"):
                s = c.read_json(f"{c.STATE}/stacks/{name}.json", {}) or {}
                if s.get("tip") == tip:
                    s["ci"] = ci
                    c.write_json(f"{c.STATE}/stacks/{name}.json", s)
            tip = s.get("tip")
        # 배포 프로세스(enforce)가 남긴 기록이 있으면 그것이 기준이다
        dep = c.read_json(f"{c.STATE}/deploy/{name}.json", {}) or {}
        mode = c.stack_mode(cfg, st)
        deployed = dep.get("deployed_commit") if mode == "enforce" else None
        by_signet = bool(deployed)
        if deployed:
            pass
        elif st.get("deployed_commit_file"):
            deployed = c.read_commit_file(st["deployed_commit_file"])
        elif st.get("deployed_git_dir"):
            deployed = c.read_git_head(st["deployed_git_dir"])
        old = next((x for x in prev.get("stacks", []) if x["name"] == name), {})
        deployed_at = old.get("deployed_at")
        if by_signet:
            deployed_at = dep.get("deployed_at") or deployed_at
        elif deployed and old.get("deployed_commit") and deployed != old["deployed_commit"]:
            deployed_at = c.now()
            rec = {"id": f"{int(time.time())}-{name}", "stack": name, "branch": st["branch"],
                   "commit": deployed, "subject": s.get("tip_subject") if deployed == tip else None,
                   "signer_fingerprint": (s.get("signature") or {}).get("fingerprint")
                   if deployed == tip else None,
                   "started_at": None, "finished_at": deployed_at,
                   "result": "observed", "failed_step": None}
            with c.Lock("deploys"):
                with open(f"{c.STATE}/deploys.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                os.chmod(f"{c.STATE}/deploys.jsonl", 0o640)
            c.emit("deploy_observed", "info", f"{name} 배포 감지",
                   f"배포본이 바뀌었습니다({old['deployed_commit'][:7]} → {deployed[:7]}).", stack=name, commit=deployed)
        in_sync = bool(tip and deployed and tip == deployed)
        # 아직 한 번도 읽지 못한 원격 추가 스택은 "저장소 대기"(배포 키 등록 전)로 따로 보인다
        we = (stuck.get("*") or stuck.get(name)) if tip or not st.get("managed") else None
        if we and not old.get("watch_error"):
            c.emit("watch_failed", "warning", f"{name} 새 커밋을 받지 못함",
                   f"{we['reason']}. 고칠 때까지 새로 올린 커밋은 배포되지 않습니다.", stack=name)
        elif old.get("watch_error") and not we:
            c.emit("watch_recovered", "info", f"{name} 새 커밋을 다시 받음", "", stack=name)
        hb = history_blocked(name, dep, tip) if mode == "enforce" else None
        res.append({
            "name": name, "repo": st["repo"], "branch": st["branch"],
            "host": st.get("host"),                 # 저장소가 GitHub 밖에 있으면 그 호스트, 아니면 null
            "managed": bool(st.get("managed")),
            "group": st.get("group"),               # 표시용 묶음 이름
            "signers": st.get("signers"),           # 이 스택에 허용된 서명자. 제한이 없으면 null
            # 서버 설정에 적은 주소(표시용). signet 은 이 주소를 열지도 확인하지도 않는다
            "url": st["url"] if isinstance(st.get("url"), str) and URL_RE.match(st["url"]) else None,
            "hosts": [],
            "deploy_key": watch_pub(st["repo"]) if st.get("managed") and not tip else None,
            "mode": mode,
            "last_deploy": ({"id": dep.get("last_id"), "commit": dep.get("attempt"),
                             "result": dep.get("result"), "failed_step": dep.get("failed_step"),
                             "reason": dep.get("reason"), "finished_at": dep.get("finished_at")}
                            if dep.get("result") else None),
            "paused": c.paused(name),               # {"by", "at", "reason"} 또는 null
            "approval": approval(name, st, dep, tip, s.get("signature")),
            # 되돌릴 수 있는 배포본(원격 되돌리기를 켠 서버만). [{"commit", "subject", "finished_at"}]
            "rollback_to": c.rollback_candidates(name, c.rollback_opts(cfg)[1], deployed) if c.rollback_opts(cfg)[0] else None,
            "deploying": bool(dep.get("running")),
            "waiting_ci": (dep.get("waiting") or {}).get("ci"),
            "deployed_commit": deployed, "deployed_at": deployed_at,
            "github_tip": tip, "github_tip_subject": s.get("tip_subject"),
            "github_tip_seen_at": s.get("processed_at"),
            "signature": s.get("signature"), "ci": s.get("ci"),
            "in_sync": in_sync,
            # 이력이 바뀌어 거부된 마지막 커밋(서명한 승인으로 이어 받을 수 있다). 그런 상태가 아니면 키를 넣지 않는다
            **({"history_blocked": hb} if hb else {}),
            # 새 커밋을 받지 못하고 있으면 {"since", "reason"}. 그동안 마지막 커밋과 상태는 마지막으로 받은 때의 것이다
            **({"watch_error": we} if we else {}),
            "state": ("deploying" if dep.get("running") else
                      "paused" if c.paused(name) and mode == "enforce" else
                      "waiting_approval" if (dep.get("waiting") or {}).get("approval") == "pending"
                      and (dep.get("waiting") or {}).get("commit") == tip else
                      "waiting_repo" if not tip and st.get("managed") else
                      "idle" if in_sync or not tip else
                      (dep.get("result") if dep.get("attempt") == tip and dep.get("result")
                       in ("failed", "rejected", "skipped") else "pending")),
        })
    return res


def gh_probe():
    """토큰이 아직 유효한지 몇 시간에 한 번 물어본다. 만료를 다음 push 전에 알리려는 것이다."""
    if not os.path.exists(c.GH_TOKEN_FILE):
        return
    _, fresh = c.cache_get("gh_probe", 6 * 3600)
    if not fresh:
        c.gh_get("user")                  # 결과는 gh_get 이 적어 둔다
        c.cache_put("gh_probe", True)


def notify_note():
    """알림 프로세스가 남긴 결과를 보고, 상태가 바뀌었을 때만 이벤트를 낸다(그 프로세스는 이벤트를 쓸 권한이 없다)."""
    try:                     # signet-notify 가 쓰는 파일: 링크·FIFO 를 따라가지 않는다
        h = json.loads(c.read_untrusted(f"{c.VAR}/notify/health.json", 65536))
    except (OSError, ValueError):
        h = None
    if not isinstance(h, dict) or not isinstance(h.get("ok"), bool):
        return None
    # signet-notify 가 쓴 값이다. 모양을 맞추고 길이를 자른다(그 프로세스가 뚫려도 이벤트와 상태에 아무 글이나 넣지 못하게)
    ts = lambda v: v if isinstance(v, str) and c.TS_RE.match(v) else None      # noqa: E731
    err = h.get("error")
    h = {"ok": h["ok"], "error": "".join(ch for ch in err if ch.isprintable())[:160] if isinstance(err, str) else None,
         "last_sent_at": ts(h.get("last_sent_at")), "since": ts(h.get("since"))}
    was = c.cache_get("notify_ok", 10 ** 9)[0]
    if was is not None and was != h["ok"]:
        if h["ok"]:
            c.emit("notify_ok", "info", "외부 알림 복구", "알림이 다시 나갑니다.")
        else:
            c.emit("notify_failed", "warning", "외부 알림 실패",
                   f"알림을 보내지 못했습니다({h.get('error') or '?'}).")
    elif was is None and not h["ok"]:
        c.emit("notify_failed", "warning", "외부 알림 실패", f"알림을 보내지 못했습니다({h.get('error') or '?'}).")
    c.cache_put("notify_ok", h["ok"])
    return {"ok": h["ok"], "last_sent_at": h.get("last_sent_at"), "since": h.get("since")}


def container_changes(now, prev, names):
    """건강하지 않은 컨테이너가 달라졌으면 이벤트를 낸다. now: containers() 의 결과. prev: 지난 status.json 의 것.

    docker 가 한 번 답하지 못했으면(None) 아무것도 판단하지 않고, 마지막으로 본 목록과 다음에 견준다.
    비어 있다고 보면 모두 "정상화"됐다고 알리고 다음 분에 다시 "비정상"이라고 알리게 된다.
    """
    if now is None:
        return
    seen = c.cache_get("unhealthy", 0)[0]
    was = seen if isinstance(seen, list) else (prev or {}).get("unhealthy") or []     # 이 기록을 남기기 전의 서버

    def owner(n):
        """컨테이너가 속한 스택(compose 가 붙인 이름 `<스택>-<서비스>-<번호>`). 저장소 범위를 정한 계정에도 알림이 가게 한다."""
        return next((s for s in names if n.startswith(s + "-") or n.startswith(s + "_")), None)
    for n in sorted(set(now["unhealthy"]) - set(was)):
        c.emit("container_unhealthy", "warning", f"컨테이너 비정상: {n}", "", container=n, stack=owner(n))
    for n in sorted(set(was) - set(now["unhealthy"])):
        c.emit("container_recovered", "info", f"컨테이너 정상화: {n}", "", container=n, stack=owner(n))
    if seen != now["unhealthy"]:
        c.cache_put("unhealthy", now["unhealthy"])


def charge(u):
    """UPS 이벤트에 적는 배터리 잔량. 장치가 알려 주지 않으면 모른다고 적는다."""
    return f"배터리 잔량은 {u['charge_pct']}%입니다." if u.get("charge_pct") is not None else "배터리 잔량은 알 수 없습니다."


def main():
    cfg = c.load_config()
    os.makedirs(c.STATE, mode=0o750, exist_ok=True)
    prev = c.read_json(f"{c.STATE}/status.json", {}) or {}
    first = not prev
    ban_seen = c.cache_get("banned", BAN_KEEP)[0]           # 마지막으로 물어서 안 목록. 새로 막은 것을 이것과 견준다
    if not isinstance(ban_seen, list):
        ban_seen = (prev.get("host") or {}).get("ssh_banned") or []
    gh_probe()

    st = {
        "generated_at": c.now(),
        "server_version": c.read_json("/usr/local/lib/signet/VERSION.json", {}),
        "server_id": c.server_id(),
        "server_name": (cfg.get("host") or {}).get("name"),
        "mode": cfg.get("mode", "observe"),
        "remote_rollback": c.rollback_opts(cfg)[0],
        "remote_stacks": {
            "enabled": bool((cfg.get("remote_stacks") or {}).get("deploy_root")),
            "owner": c.gh_owner(refresh=True),      # 추가할 수 있는 저장소의 소유자
            "owners": c.owners(cfg),                # 토큰 소유자와 [remote_stacks] owners 전체
            "owners_added": c.added_owners(),       # 그중 웹 화면에서 더한 것(거기서 지울 수 있다)
            "templates": ["compose"],
        },
        "stacks": stacks(cfg, prev),
        "github": c.gh_status(),                    # 토큰을 두지 않았으면 None
        "notify": notify_note(),                    # 앱 밖 알림을 쓰지 않으면 None
        "containers": containers(),
        "host": {
            "disk": disks(cfg),
            "reboot_required": os.path.exists("/var/run/reboot-required"),
            "updates": updates(),
            "cert_expires_at": cert_expiry(cfg),
            "ups": ups(cfg),
            "ssh_banned": banned(ban_seen),
        },
        "backups": backups(cfg),
    }

    if not first:
        # ── 달라진 것만 이벤트로 ──
        names = sorted((x.get("name") for x in st.get("stacks", []) if x.get("name")), key=len, reverse=True)
        container_changes(st["containers"], prev.get("containers"), names)

        pu, nu = (prev.get("host") or {}).get("ups") or {}, st["host"]["ups"] or {}
        if nu.get("status") == "on_battery" and pu.get("status") != "on_battery":
            c.emit("ups_on_battery", "critical", "UPS 배터리 전환",
                   charge(nu)
                   + (f" 약 {nu['runtime_s'] // 60}분 버틸 수 있습니다." if isinstance(nu.get("runtime_s"), int) else ""))
        if nu.get("status") == "online" and pu.get("status") == "on_battery":
            c.emit("ups_restored", "info", "전원 복구", charge(nu))

        for ip in sorted(set(st["host"]["ssh_banned"]) - set(ban_seen)):
            c.emit("ssh_ban", "warning", "SSH 접근 차단", f"{ip}에서 온 접속을 차단했습니다.", ip=ip)

        if st["host"]["reboot_required"] and not (prev.get("host") or {}).get("reboot_required"):
            c.emit("reboot_required", "info", "재부팅 필요", "")

        for name, b in st["backups"].items():
            ob = (prev.get("backups") or {}).get(name) or {}
            if b["last_result"] != "ok" and ob.get("last_result") == "ok":
                c.emit("backup_failed", "warning", f"백업 지연: {name}",
                       f"마지막으로 성공한 백업은 {b['last_ok_at']}입니다." if b["last_ok_at"] else "백업 파일이 없습니다.", backup=name)
            if b["last_ok_at"] and b["last_ok_at"] != ob.get("last_ok_at") and ob:
                c.emit("backup_ok", "info", f"백업 완료: {name}", f"{b['last_ok_at']}에 끝났습니다.", backup=name)

        ce = st["host"]["cert_expires_at"]
        if ce:
            v, fresh = c.cache_get("cert_warned", 86400)
            warn = cert_warning(ce)
            if warn and not fresh:
                c.emit("cert_expiring", "warning", *warn)
                c.cache_put("cert_warned", True)

        # ── 하루 한 번 요약 (07:00 KST 이후 첫 실행) ──
        today = datetime.now(KST).strftime("%Y-%m-%d")
        v, _ = c.cache_get("daily", 10 ** 9)
        if datetime.now(KST).hour >= 7 and v != today:
            n = st["containers"]
            parts = [f"컨테이너 {n['total']}개 중 {n['running']}개가 실행 중입니다." if n else "컨테이너 상태를 확인하지 못했습니다."]
            parts += [f"{k} 백업은 {'정상입니다' if b['last_result'] == 'ok' else '확인이 필요합니다'}." for k, b in st["backups"].items()]
            u = st["host"]["updates"] or {}
            parts.append(f"보안 업데이트가 {u.get('security')}건 있습니다." if u.get("security") else "보안 업데이트는 없습니다.")
            if st["host"]["reboot_required"]:
                parts.append("재부팅이 필요합니다.")
            c.emit("daily_summary", "info", f"일일 요약 {today}", " ".join(parts))
            c.cache_put("daily", today)

    sg = signers()
    # 대기 중인 키는 등록 프로세스가 써 둔 것을 그대로 둔다(이 프로세스는 대기 목록을 읽지 않는다)
    sg["pending"] = (c.read_json(f"{c.STATE}/signers.json", {}) or {}).get("pending") or []
    c.write_json(f"{c.STATE}/signers.json", sg)
    c.write_json(f"{c.STATE}/status.json", st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
