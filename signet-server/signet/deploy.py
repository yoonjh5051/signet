"""배포: 서명이 확인된 끝 커밋을 배포 폴더에 반영하고 스택의 배포 절차를 돌린다.

root 로 돈다(30초마다). 스택의 mode 가 "enforce" 일 때만 움직인다.

배포 조건(모두 만족해야 한다):
  1. 끝 커밋의 서명이 /etc/signet/allowed_signers 의 키로 확인된다 (지금 다시 확인한다)
  2. 끝 커밋이 지금 배포본의 후손이다 (과거로 되돌리거나 갈라진 이력은 거절)
  3. ci_workflow 를 적은 스택은 그 워크플로가 이 커밋에서 통과했다

파일 반영:
  - root 소유 보관소(intake)에서 커밋을 꺼내 임시 폴더에 풀고, 배포 폴더에는
    그 폴더 주인의 권한으로 덮어쓴다(root 로 쓰지 않는다). 배포 폴더에서 git 을 실행하지 않는다.
  - 지우는 것은 "이전 배포본에는 있었고 새 커밋에는 없는 파일"뿐이다.
    배포 폴더에만 있는 자료(.env, 미디어, 백업)는 건드리지 않는다.

배포 절차는 /etc/signet/deploy/<스택>.sh (root 소유). `::step:: 이름` 줄로 단계를 알린다.

손으로 돌릴 때(되돌리기 포함, root):
  run.py deploy --stack <이름> --force [--commit <40자>]
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

from . import common as c
from . import edge
from . import verify as v

STAGE = f"{c.VAR}/stage"
SCRIPTS = f"{c.ETC}/deploy"
TEMPLATES = "/usr/local/lib/signet/templates"   # 원격으로 추가한 스택이 고르는 정해진 절차
HOME = f"{c.VAR}/deploy-home"
STEP_MARK = "::step:: "
PROTECT = (".env",) + edge.OVERRIDES     # 서버에만 있는 파일. 저장소가 덮어쓰지 못한다
CI_WAIT_MIN = 60        # CI 가 끝나기를 기다리는 한도
CI_NONE_MIN = 15        # CI 가 아예 돌지 않는 커밋(예: 모바일만 바뀜)으로 보는 시점
SCRIPT_TIMEOUT = 40 * 60
DID_RE = re.compile(r"^[0-9]{1,12}-[A-Za-z0-9._-]{1,64}$")     # 배포 id. 기록 파일 이름으로 쓴다


def dstate_path(name):
    return f"{c.STATE}/deploy/{name}.json"


def current_deployed(st, d):
    if d.get("deployed_commit"):
        return d["deployed_commit"]
    if st.get("deployed_commit_file"):
        return c.read_commit_file(st["deployed_commit_file"])
    if st.get("deployed_git_dir"):
        return c.read_git_head(st["deployed_git_dir"])
    return None


def dir_owner(st):
    """파일을 쓸 계정: deploy_user 를 적었으면 그것, 아니면 배포 폴더의 주인."""
    if st.get("deploy_user"):
        return st["deploy_user"]
    import pwd
    return pwd.getpwuid(os.stat(st["deploy_dir"]).st_uid).pw_name


def as_user(user):
    """배포 폴더에 쓰는 일은 폴더 주인 권한으로만 한다(docker 그룹도 떼고)."""
    if not user or user == "root":
        return []
    return ["setpriv", f"--reuid={user}", f"--regid={user}", "--clear-groups", "--"]


def safe_rel(path):
    parts = path.split("/")
    return bool(path) and not path.startswith("/") and ".." not in parts \
        and parts[0] not in (".git",) and path not in PROTECT


def record(rec):
    with c.Lock("deploys"):
        p = f"{c.STATE}/deploys.jsonl"
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        os.chmod(p, 0o640)


def finish(name, st, d, s, tip, result, step, why, *, did=None, started=None, steps=None,
           manual=False, severity=None, title=None):
    """한 커밋에 대한 결론을 기록한다. 같은 커밋으로 다시 시도하지 않는다."""
    at = c.now()
    if result == "failed" and not why:
        why = f"{step} 단계 실패"
    did = did or f"{int(time.time())}-{name}"
    sig = (s.get("signature") or {}) if s.get("tip") == tip else {}
    rec = {"id": did, "stack": name, "branch": st["branch"], "commit": tip,
           "subject": s.get("tip_subject") if s.get("tip") == tip else None,
           "signer_fingerprint": sig.get("fingerprint"), "signer": sig.get("principal"),
           "started_at": started, "finished_at": at, "result": result,
           "failed_step": step if result != "succeeded" else None,
           "reason": why or None, "steps": steps or [], "manual": manual}
    record(rec)
    d.update({"attempt": tip, "result": result, "failed_step": rec["failed_step"],
              "reason": why or None, "finished_at": at, "last_id": did})
    d.pop("waiting", None)
    if result == "succeeded":
        d.update({"deployed_commit": tip, "deployed_at": at})
    c.write_json(dstate_path(name), d)
    short = f"{tip[:7]} {(rec['subject'] or '')[:80]}".strip()
    kind, sev, label = {
        "succeeded": ("deploy_succeeded", "info", "배포 완료"),
        "failed": ("deploy_failed", "critical", "배포 실패"),
        "rejected": ("deploy_rejected", "critical", "배포 거부"),
        "skipped": ("deploy_skipped", "warning", "배포 건너뜀"),
    }[result]
    c.emit(kind, severity or sev, f"{name} {title or label}", f"{why + ' · ' if why else ''}{short}",
           stack=name, commit=tip, deploy_id=did)
    return rec


def interrupted(name, st, d, s, run):
    """배포 도중 꺼졌다(재부팅 등). 그 배포를 실패로 적는다.

    같은 커밋을 저절로 다시 돌리지는 않는다. 실패로 남아 있어야 앱의 재배포 요청이 통하고,
    상태도 '대기'가 아니라 '실패'로 보인다.
    """
    run = run if isinstance(run, dict) else {}
    tip = run.get("commit") or d.get("attempt")
    if not (isinstance(tip, str) and c.SHA_RE.match(tip)):
        c.write_json(dstate_path(name), d)       # 무엇을 배포하던 중인지 알 수 없다. 표시만 지운다
        return
    did = run.get("id")
    if not (isinstance(did, str) and DID_RE.match(did)):
        did = None
    if did:
        log = Log(did)
        log.w("배포가 끝나기 전에 멈췄습니다. 실패로 기록합니다.")
        log.close()
    finish(name, st, d, s, tip, "failed", "중단", "배포 도중 멈춤 (서버 재시작 등)",
           did=did, started=run.get("started_at"), title="배포 중단")


def ci_gate(name, st, tip, d):
    """반환: 'go' | 'wait' | ('skip', 이유)"""
    wf = st.get("ci_workflow")
    if not wf:
        return "go"
    state = c.ci_workflow_state(st["repo"], wf, tip)
    if state == "passed":
        return "go"
    if state == "failed":
        return ("skip", f"CI 실패 ({wf})")
    w = d.get("waiting") or {}
    if w.get("commit") != tip:
        w = {"commit": tip, "since": int(time.time())}
    w["ci"] = state
    d["waiting"] = w
    c.write_json(dstate_path(name), d)
    waited = (time.time() - w["since"]) / 60
    if state == "none" and waited > CI_NONE_MIN:
        return ("skip", f"CI 실행 없음 ({wf})", "info")
    if waited > CI_WAIT_MIN:
        if state == "unknown":          # CI 가 느린 것이 아니라 GitHub 에 묻지 못한 것이다
            return ("skip", f"CI 상태 확인 불가 ({CI_WAIT_MIN}분) · gh-token 확인")
        return ("skip", f"CI 대기 시간 초과 ({CI_WAIT_MIN}분)")
    return "wait"


class Log:
    def __init__(self, did):
        os.makedirs(f"{c.STATE}/deploy-logs", mode=0o2750, exist_ok=True)
        self.path = f"{c.STATE}/deploy-logs/{did}.log"
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
        self.f = os.fdopen(fd, "a", encoding="utf-8", errors="replace")
        os.chmod(self.path, 0o640)

    def w(self, line):
        self.f.write(f"{time.strftime('%H:%M:%S')} {line.rstrip()}\n")
        self.f.flush()

    def close(self):
        self.f.close()


def stage_commit(repo_dir, name, tip, group, log):
    """커밋의 파일을 root 소유 임시 폴더에 푼다."""
    dst = f"{STAGE}/{name}"
    shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(dst, mode=0o750)
    ga = subprocess.Popen(["git", "-C", repo_dir, "-c", "tar.umask=0022", "archive",
                           "--format=tar", tip], env=c.GIT_ENV, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE)
    tx = subprocess.run(["tar", "-x", "--no-same-owner", "-C", dst], stdin=ga.stdout,
                        stderr=subprocess.PIPE, timeout=900)
    ga.stdout.close()
    err = ga.stderr.read().decode("utf-8", "replace")
    ga.stderr.close()
    if ga.wait() != 0 or tx.returncode != 0:
        log.w(err + tx.stderr.decode("utf-8", "replace"))
        return None
    if group and group != "root":
        shutil.chown(dst, "root", group)
    os.chmod(dst, 0o750)
    return dst


def sync_files(repo_dir, st, stage, old, tip, log):
    user = dir_owner(st)
    dest = st["deploy_dir"].rstrip("/")
    cmd = as_user(user) + ["rsync", "-rlE", "--checksum", "--itemize-changes",
                           "--exclude=/.git", "--exclude=/.github"]
    cmd += [f"--exclude=/{p}" for p in PROTECT]
    cmd += [f"{stage}/", f"{dest}/"]
    rc, out, err = c.run(cmd, env={"PATH": c.GIT_ENV["PATH"], "LC_ALL": "C"}, timeout=1800)
    changed = [ln for ln in out.splitlines() if ln.strip()]
    log.w(f"변경 {len(changed)}개")
    for ln in changed[:200]:
        log.w("  " + ln)
    if rc != 0:
        log.w(err[-2000:])
        return False
    if not old or old == tip:
        return True
    rc, out, err = v.git(repo_dir, "diff", "--name-only", "-z", "--diff-filter=D", old, tip)
    if rc != 0:
        log.w("삭제 목록 생성 실패: " + err.strip()[:300])
        return False
    gone = [p for p in out.split("\0") if safe_rel(p) and not p.startswith(".github/")]
    if gone:
        log.w(f"삭제 {len(gone)}개")
        rc, _, err = c.run(as_user(user) + ["xargs", "-0", "rm", "-f", "--"],
                           env={"PATH": c.GIT_ENV["PATH"], "LC_ALL": "C"}, cwd=dest,
                           input="\0".join(gone), timeout=300)
        if rc != 0:
            log.w(err[-2000:])
            return False
    return True


def run_script(name, st, tip, log, steps, dp=None):
    """배포 절차를 돌린다. 반환: (성공 여부, 실패한 단계)

    dp: 저장소의 [deploy] 설정. 정해진 절차(template)를 쓰는 스택에서만 쓴다.
    """
    script = script_path(name, st)
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    extra = {}
    if st.get("template") and dp is not None:
        body = edge.compose_script(script, dp)
        script = f"{HOME}/{name}.run.sh"          # root 만 쓰는 폴더에 만든다
        fd = os.open(script, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o700)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        extra = {"SIGNET_OPTIONAL": " ".join(dp["optional"]),
                 "SIGNET_WAIT_TIMEOUT": str(dp["wait_timeout"])}
    elif dp and (dp["before"] or dp["after"] or dp["optional"]):
        log.w(f"{edge.FILE} 의 [deploy] 는 쓰지 않음 (서버의 배포 스크립트 사용)")
    env = {"PATH": c.GIT_ENV["PATH"], "HOME": HOME, "LANG": "C.UTF-8",
           "DEPLOY_DIR": st["deploy_dir"], "SIGNET_STACK": name, "SIGNET_COMMIT": tip,
           "DOCKER_CLI_HINTS": "false", "BUILDKIT_PROGRESS": "plain", "COMPOSE_ANSI": "never"}
    env.update(extra)
    p = subprocess.Popen(["/bin/bash", script], cwd=st["deploy_dir"], env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, start_new_session=True,
                         text=True, errors="replace")
    deadline = time.time() + SCRIPT_TIMEOUT

    def kill(*_):
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
    signal.signal(signal.SIGALRM, kill)
    signal.alarm(SCRIPT_TIMEOUT)
    cur = {"name": "시작", "t": time.time()}
    try:
        for line in p.stdout:
            if line.startswith(STEP_MARK):
                if cur["name"] != "시작":
                    steps.append({"name": cur["name"],
                                  "seconds": round(time.time() - cur["t"]), "ok": True})
                cur = {"name": line[len(STEP_MARK):].strip()[:80], "t": time.time()}
                log.w(f"── {cur['name']}")
            else:
                log.w(line)
        rc = p.wait()
    finally:
        signal.alarm(0)
    timed_out = time.time() >= deadline
    steps.append({"name": cur["name"], "seconds": round(time.time() - cur["t"]),
                  "ok": rc == 0})
    if rc != 0:
        log.w(f"실패 (exit {rc}{', 시간 초과' if timed_out else ''})")
        return False, cur["name"] + (" (시간 초과)" if timed_out else "")
    return True, None


def execute(name, st, d, s, tip, old, *, manual=False):
    repo_dir = f"{c.INTAKE}/{c.repo_key(st['repo'])}.git"
    did = f"{int(time.time())}-{name}"
    started = c.now()
    log = Log(did)
    steps = []
    c.emit("deploy_started", "info", f"{name} 배포 시작",
           f"{tip[:7]} {(s.get('tip_subject') or '')[:80]}" + (" (수동)" if manual else ""),
           stack=name, commit=tip, deploy_id=did)
    d.update({"running": {"id": did, "commit": tip, "started_at": started}})
    c.write_json(dstate_path(name), d)

    def done(result, step, why=""):
        d.pop("running", None)
        log.close()
        return finish(name, st, d, s, tip, result, step, why, did=did, started=started,
                      steps=steps, manual=manual)
    try:
        t = time.time()
        log.w("── 체크아웃")
        stage = stage_commit(repo_dir, name, tip, dir_owner(st), log)
        steps.append({"name": "체크아웃", "seconds": round(time.time() - t), "ok": bool(stage)})
        if not stage:
            return done("failed", "체크아웃")
        pl, ecfg, dp = None, edge.settings(), None
        try:                            # 저장소의 signet.config.toml: 배포 단계와 엣지 연결
            dp = edge.read_project(stage, st["branch"])["deploy"]
            if ecfg:
                pl = edge.plan(name, stage, ecfg, st["branch"])
        except edge.ConfigError as e:
            shutil.rmtree(stage, ignore_errors=True)
            steps.append({"name": "프로젝트 설정", "seconds": 0, "ok": False})
            log.w(f"{edge.FILE}: {e}")
            return done("failed", "프로젝트 설정", str(e))
        t = time.time()
        log.w("── 파일 동기화")
        ok = sync_files(repo_dir, st, stage, old, tip, log)
        steps.append({"name": "파일 동기화", "seconds": round(time.time() - t), "ok": ok})
        shutil.rmtree(stage, ignore_errors=True)
        if not ok:
            return done("failed", "파일 동기화")
        if pl:
            err = edge.write_override(st, pl, as_user(dir_owner(st)), log)
            if err:
                steps.append({"name": "프로젝트 설정", "seconds": 0, "ok": False})
                return done("failed", "프로젝트 설정", err)
        try:
            ok, step = run_script(name, st, tip, log, steps, dp)
        except edge.ConfigError as e:
            return done("failed", "프로젝트 설정", str(e))
        if not ok:
            return done("failed", step)
        if pl:
            t = time.time()
            log.w("── 도메인 연결")
            ok, changed, why = edge.apply_stack(name, pl, ecfg, log)
            if changed or not ok:
                steps.append({"name": "도메인 연결", "seconds": round(time.time() - t), "ok": ok})
            if not ok:
                return done("failed", "도메인 연결", why)
            if pl["content"] is not None:
                d["url"] = "https://" + next(iter(pl["hosts"].values()))
                if changed:
                    nodns = edge.missing_dns(pl["hosts"].values())
                    if nodns:
                        log.w("DNS 레코드 없음: " + ", ".join(nodns))
                        c.emit("dns_missing", "warning", f"{name} DNS 레코드 없음",
                               ", ".join(nodns), stack=name)
            elif "url" in d:
                d["url"] = None
            if pl["check"]:
                t = time.time()
                log.w("── 접속 확인")
                ok, why = True, None
                for i, url in enumerate(pl["check"]):       # 첫 주소만 길게 기다린다(인증서 발급)
                    ok, why = edge.check(ecfg, url, log, seconds=90 if i == 0 else 20)
                    if not ok:
                        why = f"{url.split('/', 3)[-1] and '/' + url.split('/', 3)[-1] or '/'} {why}"
                        break
                steps.append({"name": "접속 확인", "seconds": round(time.time() - t), "ok": ok})
                if not ok:
                    return done("failed", "접속 확인", why)
        log.w("완료")
        return done("succeeded", None)
    except Exception as e:  # 기록을 남기지 못한 채 죽지 않게
        log.w(f"예외: {type(e).__name__}: {e}")
        return done("failed", "내부 오류", f"{type(e).__name__}: {e}"[:200])


def script_path(name, st):
    t = st.get("template")
    if t:
        return f"{TEMPLATES}/{t}.sh" if t in ("compose",) else "/nonexistent"
    return f"{SCRIPTS}/{name}.sh"


def prepare_new_dir(st):
    """원격으로 추가한 스택의 첫 배포: 빈 새 폴더에만 푼다. 반환: 오류 문구 또는 None"""
    dd = st["deploy_dir"].rstrip("/")
    parent = os.path.dirname(dd)
    if os.path.lexists(dd):
        if os.path.islink(dd) or not os.path.isdir(dd) or os.listdir(dd):
            return "배포 폴더가 이미 있음 (빈 폴더에만 배포 가능)"
        return None
    ps = os.stat(parent)
    os.mkdir(dd, 0o755)
    os.chown(dd, ps.st_uid, ps.st_gid)
    return None


def precheck(name, st, first=False):
    dd = st.get("deploy_dir", "")
    if not dd.startswith("/") or ".." in dd.split("/") or dd.rstrip("/") in ("", "/etc", "/usr", "/var"):
        return "deploy_dir 미설정"
    if first and st.get("managed"):
        if not os.path.isdir(os.path.dirname(dd.rstrip("/"))):
            return "배포 폴더의 상위 폴더 없음"
    elif os.path.islink(dd.rstrip("/")) or not os.path.isdir(dd):
        return "배포 폴더 없음"
    for rq in st.get("require") or []:          # 이 서버에서 배포 전에 있어야 하는 것(.env, 볼륨 등)
        if not isinstance(rq, str) or ".." in rq.split("/"):
            return "require 형식 오류"
        path = rq if rq.startswith("/") else f"{dd.rstrip('/')}/{rq}"
        if not (first and st.get("managed")) and not os.path.exists(path):
            return f"필요한 파일·폴더 없음: {rq}"
    script = script_path(name, st)
    try:
        stt = os.lstat(script)
    except OSError:
        return f"배포 스크립트 없음: {script}"
    import stat as _s
    if not _s.S_ISREG(stt.st_mode) or stt.st_uid != 0 or stt.st_mode & 0o022:
        return f"배포 스크립트 권한 오류(root 소유, 쓰기 제한 필요): {script}"
    return None


def tick(name, st, cfg):
    s = c.read_json(f"{c.STATE}/stacks/{name}.json", {}) or {}
    d = c.read_json(dstate_path(name), {}) or {}
    run = d.pop("running", None)
    if run:                 # 관찰 모드 스택도 손으로 배포하다 꺼졌을 수 있으니 mode 보다 먼저 본다
        interrupted(name, st, d, s, run)
    if c.stack_mode(cfg, st) != "enforce":
        return
    tip = s.get("tip")
    if not tip or not c.SHA_RE.match(tip):
        return
    old = current_deployed(st, d)
    retry = f"{c.STATE}/deploy/{name}.retry"
    if os.path.exists(retry):
        # 재배포 요청(계정+OTP 확인을 거친 것). 실패하거나 건너뛴 끝 커밋을 한 번 더 시도한다.
        # 서명·이력·CI 확인은 아래에서 똑같이 다시 한다.
        os.unlink(retry)
        if d.get("attempt") == tip and d.get("result") in ("failed", "skipped"):
            d.pop("attempt", None)
            d.pop("waiting", None)
    if tip == old or d.get("attempt") == tip:
        return
    first = not old and bool(st.get("managed"))
    err = precheck(name, st, first)
    if err:
        return finish(name, st, d, s, tip, "failed", "설정", err)
    repo_dir = f"{c.INTAKE}/{c.repo_key(st['repo'])}.git"

    sig = v.check_signature(repo_dir, tip)
    if sig["status"] != "valid":
        why = "서명 없음" if sig["status"] == "none" else "등록되지 않은 서명 키"
        return finish(name, st, d, s, tip, "rejected", "서명", why)
    s["signature"] = sig
    if first:
        err = prepare_new_dir(st)
        if err:
            return finish(name, st, d, s, tip, "failed", "설정", err)
    elif not old:
        return finish(name, st, d, s, tip, "rejected", "이력",
                      "현재 배포 커밋 확인 불가 · 수동 배포 필요")
    else:
        rc, _, _ = v.git(repo_dir, "merge-base", "--is-ancestor", old, tip)
        if rc != 0:
            return finish(name, st, d, s, tip, "rejected", "이력",
                          f"배포본({old[:7]})의 후속 커밋이 아님")
    gate = ci_gate(name, st, tip, d)
    if gate == "wait":
        return
    if gate != "go":
        return finish(name, st, d, s, tip, "skipped", "CI", gate[1],
                      severity=gate[2] if len(gate) > 2 else None)
    d["attempt"] = tip
    return execute(name, st, d, s, tip, old)


def manual(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="run.py deploy")
    ap.add_argument("--stack", required=True)
    ap.add_argument("--commit")
    ap.add_argument("--force", action="store_true", required=True,
                    help="서명·이력·CI 확인 없이 배포한다(root 가 서버에서 직접 판단)")
    a = ap.parse_args(argv)
    cfg = c.load_config()
    st = cfg["stacks"].get(a.stack)
    if not st:
        sys.exit(f"알 수 없는 스택: {a.stack}")
    err = precheck(a.stack, st)
    if err:
        sys.exit(err)
    s = c.read_json(f"{c.STATE}/stacks/{a.stack}.json", {}) or {}
    tip = a.commit or s.get("tip") or ""
    repo_dir = f"{c.INTAKE}/{c.repo_key(st['repo'])}.git"
    rc, out, _ = v.git(repo_dir, "rev-parse", "--verify", f"{tip}^{{commit}}")
    tip = out.strip()
    if rc != 0 or not c.SHA_RE.match(tip):
        sys.exit("커밋을 찾을 수 없음 (해당 브랜치에 push 된 커밋만 가능)")
    with c.Lock("deploy"):
        d = c.read_json(dstate_path(a.stack), {}) or {}
        d.pop("running", None)
        old = current_deployed(st, d)
        if old:
            rc, _, _ = v.git(repo_dir, "cat-file", "-e", f"{old}^{{commit}}")
            old = old if rc == 0 else None
        d["attempt"] = tip
        rec = execute(a.stack, st, d, s, tip, old, manual=True)
    print(f"{rec['result']}: {rec['id']}  (기록 {c.STATE}/deploy-logs/{rec['id']}.log)")
    return 0 if rec["result"] == "succeeded" else 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        return manual(argv)
    cfg = c.load_config()
    os.makedirs(f"{c.STATE}/deploy", mode=0o2750, exist_ok=True)
    os.makedirs(STAGE, mode=0o755, exist_ok=True)
    rc = 0
    with c.Lock("deploy"):
        ecfg = edge.settings(cfg)
        if ecfg:                         # 설정에서 빠진 스택이 연 도메인을 걷는다
            class _Q:
                def w(self, line):
                    print(line, file=sys.stderr)
            for gone in set(c.read_json(edge.owners_path(), {}) or {}) - set(cfg["stacks"]):
                try:
                    edge.drop_stack(gone, ecfg, _Q())
                except Exception as e:
                    print(f"[{gone}] {type(e).__name__}: {e}", file=sys.stderr)
        for name, st in cfg["stacks"].items():
            try:
                tick(name, st, cfg)
            except Exception as e:
                rc = 1
                print(f"[{name}] {type(e).__name__}: {e}", file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
