"""수집: 서버 상태를 모아 status.json 을 만들고, 달라진 것을 사건으로 남긴다. root, 1분마다."""
import glob
import json
import os
import re
import shutil
import socket
import ssl
import sys
import time
from datetime import datetime, timezone, timedelta

from . import common as c

KST = timezone(timedelta(hours=9))


def containers():
    rc, out, _ = c.run(["docker", "ps", "-a", "--format", "{{json .}}"],
                       env={"PATH": c.GIT_ENV["PATH"]}, timeout=30)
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
    rc, out, _ = c.run(["upsc", name], env={"PATH": c.GIT_ENV["PATH"]}, timeout=10)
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


def banned():
    rc, out, _ = c.run(["fail2ban-client", "status", "sshd"],
                       env={"PATH": c.GIT_ENV["PATH"]}, timeout=10)
    m = re.search(r"Banned IP list:\s*(.*)", out) if rc == 0 else None
    return sorted(m.group(1).split()) if m else []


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
        max_age = b.get("max_age_hours", 26) * 3600
        ok = newest is not None and time.time() - newest < max_age
        res[name] = {
            "last_ok_at": datetime.fromtimestamp(newest, timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ") if newest else None,
            "last_result": "ok" if ok else "stale",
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


URL_RE = re.compile(r"^https://[A-Za-z0-9.-]{1,253}(:\d{1,5})?(/[\x21-\x7e]{0,200})?$")


def stacks(cfg, prev):
    res = []
    for name, st in cfg["stacks"].items():
        s = c.read_json(f"{c.STATE}/stacks/{name}.json", {}) or {}
        tip = s.get("tip")
        # CI 가 아직 도는 중이면 다시 물어본다
        if tip and (s.get("ci") or {}).get("state") in ("pending", "unknown"):
            s["ci"] = c.ci_state(st, tip)
            c.write_json(f"{c.STATE}/stacks/{name}.json", s)
        # 배포 부품(enforce)이 남긴 기록이 있으면 그것이 기준이다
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
                   f"{old['deployed_commit'][:7]} → {deployed[:7]}", stack=name, commit=deployed)
        in_sync = bool(tip and deployed and tip == deployed)
        res.append({
            "name": name, "repo": st["repo"], "branch": st["branch"],
            "managed": bool(st.get("managed")),
            # 서버 설정에 적은 주소(표시용). signet 은 이 주소를 열지도 확인하지도 않는다
            "url": st["url"] if isinstance(st.get("url"), str) and URL_RE.match(st["url"]) else None,
            "hosts": [],
            "deploy_key": watch_pub(st["repo"]) if st.get("managed") and not tip else None,
            "mode": mode,
            "last_deploy": ({"id": dep.get("last_id"), "commit": dep.get("attempt"),
                             "result": dep.get("result"), "failed_step": dep.get("failed_step"),
                             "reason": dep.get("reason"), "finished_at": dep.get("finished_at")}
                            if dep.get("result") else None),
            "deploying": bool(dep.get("running")),
            "waiting_ci": (dep.get("waiting") or {}).get("ci"),
            "deployed_commit": deployed, "deployed_at": deployed_at,
            "github_tip": tip, "github_tip_subject": s.get("tip_subject"),
            "github_tip_seen_at": s.get("processed_at"),
            "signature": s.get("signature"), "ci": s.get("ci"),
            "in_sync": in_sync,
            "state": ("deploying" if dep.get("running") else
                      "waiting_repo" if not tip and st.get("managed") else
                      "idle" if in_sync or not tip else
                      (dep.get("result") if dep.get("attempt") == tip and dep.get("result")
                       in ("failed", "rejected", "skipped") else "pending")),
        })
    return res


def gh_probe():
    """토큰이 아직 통하는지 몇 시간에 한 번 물어본다. 만료를 다음 push 전에 알리려는 것이다."""
    if not os.path.exists(c.GH_TOKEN_FILE):
        return
    _, fresh = c.cache_get("gh_probe", 6 * 3600)
    if not fresh:
        c.gh_get("user")                  # 결과는 gh_get 이 적어 둔다
        c.cache_put("gh_probe", True)


def main():
    cfg = c.load_config()
    os.makedirs(c.STATE, mode=0o750, exist_ok=True)
    prev = c.read_json(f"{c.STATE}/status.json", {}) or {}
    first = not prev
    gh_probe()

    st = {
        "generated_at": c.now(),
        "server_version": c.read_json("/usr/local/lib/signet/VERSION.json", {}),
        "mode": cfg.get("mode", "observe"),
        "remote_stacks": {
            "enabled": bool((cfg.get("remote_stacks") or {}).get("deploy_root")),
            "owner": c.gh_owner(refresh=True),      # 추가할 수 있는 저장소의 소유자
            "templates": ["compose"],
        },
        "stacks": stacks(cfg, prev),
        "github": c.gh_status(),                    # 토큰을 두지 않았으면 None
        "containers": containers(),
        "host": {
            "disk": disks(cfg),
            "reboot_required": os.path.exists("/var/run/reboot-required"),
            "updates": updates(),
            "cert_expires_at": cert_expiry(cfg),
            "ups": ups(cfg),
            "ssh_banned": banned(),
        },
        "backups": backups(cfg),
    }

    if not first:
        # ── 달라진 것만 사건으로 ──
        pc, nc = prev.get("containers") or {}, st["containers"] or {}
        for n in sorted(set(nc.get("unhealthy", [])) - set(pc.get("unhealthy", []))):
            c.emit("container_unhealthy", "warning", f"컨테이너 비정상: {n}", "", container=n)
        for n in sorted(set(pc.get("unhealthy", [])) - set(nc.get("unhealthy", []))):
            c.emit("container_recovered", "info", f"컨테이너 정상화: {n}", "", container=n)

        pu, nu = (prev.get("host") or {}).get("ups") or {}, st["host"]["ups"] or {}
        if nu.get("status") == "on_battery" and pu.get("status") != "on_battery":
            c.emit("ups_on_battery", "critical", "UPS 배터리 전환",
                   f"잔량 {nu.get('charge_pct')}% · 예상 {nu.get('runtime_s')}초")
        if nu.get("status") == "online" and pu.get("status") == "on_battery":
            c.emit("ups_restored", "info", "전원 복구", f"잔량 {nu.get('charge_pct')}%")

        pb = set((prev.get("host") or {}).get("ssh_banned") or [])
        for ip in sorted(set(st["host"]["ssh_banned"]) - pb):
            c.emit("ssh_ban", "warning", "SSH 접근 차단", ip, ip=ip)

        if st["host"]["reboot_required"] and not (prev.get("host") or {}).get("reboot_required"):
            c.emit("reboot_required", "info", "재부팅 필요", "")

        for name, b in st["backups"].items():
            ob = (prev.get("backups") or {}).get(name) or {}
            if b["last_result"] != "ok" and ob.get("last_result") == "ok":
                c.emit("backup_failed", "warning", f"백업 지연: {name}",
                       f"마지막 성공 {b['last_ok_at']}", backup=name)
            if b["last_ok_at"] and b["last_ok_at"] != ob.get("last_ok_at") and ob:
                c.emit("backup_ok", "info", f"백업 완료: {name}", b["last_ok_at"], backup=name)

        ce = st["host"]["cert_expires_at"]
        if ce:
            days = (datetime.strptime(ce, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                    - datetime.now(timezone.utc)).days
            v, fresh = c.cache_get("cert_warned", 86400)
            if days < 14 and not fresh:
                c.emit("cert_expiring", "warning", "인증서 만료 임박", f"{days}일 남음")
                c.cache_put("cert_warned", True)

        # ── 하루 한 번 요약 (07:00 KST 이후 첫 실행) ──
        today = datetime.now(KST).strftime("%Y-%m-%d")
        v, _ = c.cache_get("daily", 10 ** 9)
        if datetime.now(KST).hour >= 7 and v != today:
            n = st["containers"] or {}
            parts = [f"컨테이너 {n.get('running')}/{n.get('total')}"]
            parts += [f"백업 {k}: {b['last_result']}" for k, b in st["backups"].items()]
            u = st["host"]["updates"] or {}
            parts.append(f"보안 업데이트 {u.get('security')}건")
            if st["host"]["reboot_required"]:
                parts.append("재부팅 필요")
            c.emit("daily_summary", "info", f"일일 요약 {today}", " · ".join(parts))
            c.cache_put("daily", today)

    c.write_json(f"{c.STATE}/signers.json", signers())
    c.write_json(f"{c.STATE}/status.json", st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
