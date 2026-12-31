"""배포: 서명이 확인된 마지막 커밋을 배포 폴더에 반영하고 스택의 배포 절차를 돌린다.

root 로 돈다(30초마다). 스택의 mode 가 "enforce" 일 때만 움직인다.

스택은 기본으로 차례로 하나씩 배포한다. 서버 설정에 [deploy] parallel = N(2~8)을 적으면 스택마다 일꾼
프로세스를 띄워 N개까지 함께 돌리고, 긴 배포가 도는 동안에도 다른 스택을 30초마다 다시 살핀다(dispatch).
어느 쪽이든 한 스택은 한 번에 하나만 돈다(스택마다 잠금 .deploy-<이름>.lock).

배포 조건(모두 만족해야 한다):
  1. 마지막 커밋의 서명이 /etc/signet/allowed_signers 의 키로 확인된다 (지금 다시 확인한다)
  2. 마지막 커밋이 지금 배포본의 후손이다 (과거로 되돌리거나 갈라진 이력은 거절).
     예외: 그 마지막 커밋을 새 기준으로 받는다는 서명한 승인(.history, 명세 6.15)이 있을 때
  3. ci_workflow 를 적은 스택은 그 워크플로가 이 커밋에서 통과했다

파일 반영:
  - root 소유 보관소(intake)에서 커밋을 꺼내 임시 폴더에 풀고, 배포 폴더에는
    그 폴더 소유자의 권한으로 덮어쓴다(root 로 쓰지 않는다). 배포 폴더에서 git 을 실행하지 않는다.
  - 지우는 것은 "이전 배포본에는 있었고 새 커밋에는 없는 파일"뿐이다.
    배포 폴더에만 있는 데이터(.env, 미디어, 백업)는 건드리지 않는다.

배포 절차는 /etc/signet/deploy/<스택>.sh (root 소유). `::step:: 이름` 줄로 단계를 알린다.

손으로 돌릴 때(되돌리기 포함, root):
  run.py deploy --stack <이름> --force [--commit <40자>]
"""
import contextlib
import glob
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time

from . import common as c
from . import policy
from . import project
from . import verify as v

STAGE = f"{c.VAR}/stage"
SCRIPTS = f"{c.ETC}/deploy"
TEMPLATES = "/usr/local/lib/signet/templates"   # 원격으로 추가한 스택이 고르는 정해진 절차
HOME = f"{c.VAR}/deploy-home"
STEP_MARK = "::step:: "
MAX_STEPS = 60                              # 배포 한 번의 기록에 남기는 단계 수
PROTECT = (".env",) + project.OVERRIDES     # 서버에만 있는 파일. 저장소가 덮어쓰지 못한다
CI_WAIT_MIN = 60        # CI 가 끝나기를 기다리는 한도
CI_NONE_MIN = 15        # CI 가 아예 돌지 않는 커밋(예: 모바일만 바뀜)으로 보는 시점
SCRIPT_TIMEOUT = 40 * 60
PRIVATE = f"{c.VAR}/deploy-private"     # 실패한 배포의 컨테이너 로그(root 만 읽는다). API 서버로 나가지 않는다
ROLLBACK_WAIT = 180
# 서버 설정에서 읽어 두는 값. main()·manual() 이 채운다.
OPTS = {"expose_container_logs": False, "deploy_logs_days": 90, "deploys_keep": 1000, "parallel": 1,
        "prune_images": True}
PRUNE_LABEL = "com.docker.compose.project"     # compose 가 빌드한 이미지에 붙는 라벨. 이것이 붙은 것만 정리한다
PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}\Z")
ROUND_SEC = 30          # 함께 돌릴 때: 긴 배포가 도는 동안 다른 스택을 다시 살피는 간격(타이머의 주기와 같다)
SPAWN_WINDOW = 3600     # 함께 돌릴 때: 이만큼 지나면 새 일을 시작하지 않고, 돌던 것이 끝나면 물러난다(다음 주기가 잇는다)
ENV_FILE_UNSEEN = "x-signet-env-file-unseen"     # compose_config 가 남기는 표시: env_file 경로를 보지 못했다
RAW = "\0raw"                  # compose_config 가 검사한 설정의 원문을 실어 보내는 열쇠(검사 전에 뺀다)
ENV_RAW = "\0env"              # 그때 읽은 .env 의 원문(bytes)을 실어 보내는 열쇠
UNSET = "\0unset"              # compose 가 값을 찾지 못해 빈 글자로 바꾼 이름들을 실어 보내는 열쇠(있을 때만)
UNSET_RE = re.compile(r'The \\?"([A-Za-z_][A-Za-z0-9_]*)\\?" variable is not set')
HELD = "지금 있는 컨테이너 "      # held_writes 가 컨테이너 이름 앞에 붙이는 말
DID_RE = re.compile(r"^[0-9]{1,12}-[A-Za-z0-9._-]{1,64}\Z")     # 배포 id. 기록 파일 이름으로 쓴다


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
    """파일을 쓸 계정: deploy_user 를 적었으면 그것, 아니면 배포 폴더의 소유자."""
    if st.get("deploy_user"):
        return st["deploy_user"]
    import pwd
    uid = os.stat(st["deploy_dir"]).st_uid
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        raise LookupError(f"배포 폴더의 소유자(uid {uid})이 이 서버에 없는 계정임. "
                          "폴더 소유자를 바꾸거나 스택에 deploy_user 를 적어야 함") from None


def user_gid(user):
    """그 계정의 기본 그룹 번호. 그룹 이름이 계정 이름과 같다고 가정하지 않는다."""
    import pwd
    try:
        return pwd.getpwnam(user).pw_gid
    except KeyError:
        raise LookupError(f"이 서버에 없는 계정: {user}") from None


def as_user(user):
    """배포 폴더에 쓰는 일은 폴더 소유자 권한으로만 한다(docker 그룹도 떼고)."""
    if not user or user == "root":
        return []
    return ["setpriv", f"--reuid={user}", f"--regid={user_gid(user)}", "--clear-groups", "--"]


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
           manual=False, severity=None, title=None, extra=None):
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
    rec.update(extra or {})         # approved_by·approved_via, rollback
    record(rec)
    d.update({"attempt": tip, "result": result, "failed_step": rec["failed_step"],
              "reason": why or None, "finished_at": at, "last_id": did})
    d.pop("waiting", None)
    if result == "succeeded":
        d.update({"deployed_commit": tip, "deployed_at": at})
        d.pop("down", None)             # 제외하면서 내렸던 컨테이너가 다시 올라왔다
    c.write_json(dstate_path(name), d)
    short = f"{tip[:7]} {(rec['subject'] or '')[:80]}".strip()
    kind, sev, label = {
        "succeeded": ("deploy_succeeded", "info", "배포 완료"),
        "failed": ("deploy_failed", "critical", "배포 실패"),
        "rejected": ("deploy_rejected", "critical", "배포 거부"),
        "skipped": ("deploy_skipped", "warning", "배포 건너뜀"),
    }[result]
    c.emit(kind, severity or sev, f"{name} {title or label}", f"{why}: {short}" if why else short,
           stack=name, commit=tip, deploy_id=did)
    return rec


def interrupted(name, st, d, s, run):
    """배포 도중 꺼졌다(재부팅 등). 그 배포를 실패로 적는다.

    같은 커밋을 자동으로 다시 돌리지는 않는다. 실패로 남아 있어야 앱의 재배포 요청이 받아들여지고,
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


def approval_gate(name, st, cfg, tip, d, s):
    """관리자의 승인을 받도록 한 스택에서, 서명·이력·CI 를 지난 커밋을 올려도 되는지 본다.

    반환: None(승인을 요구하지 않음) | {"approved_by", "approved_via"} | "wait" | ("skip", 이유)
    승인은 커밋 하나에 대한 것이다. 기다리는 동안 새 커밋이 오면 그 커밋은 새로 승인받는다.
    approval = "merges" 인 스택은 GitHub 병합으로 받은 커밋(s["signature"]["via"] == "merge")만 승인을 기다린다.
    """
    if not c.approval_needed(st, s.get("signature")):
        return None
    a = c.read_json(c.approval_path(name))
    if isinstance(a, dict) and a.get("commit") == tip:
        if a.get("decision") == "approve":
            return {"approved_by": a.get("by"), "approved_via": a.get("via")}
        if a.get("decision") == "reject":
            return ("skip", f"승인 거부: {a.get('by') or '?'}")
    now = int(time.time())
    w = d.get("waiting") or {}
    if w.get("commit") != tip or w.get("approval") != "pending":
        w = {"commit": tip, "since": w.get("since", now) if w.get("commit") == tip else now,
             "approval": "pending", "approval_since": now, "ci_passed": True}
        d["waiting"] = w
        c.write_json(dstate_path(name), d)
        c.emit("deploy_approval_pending", "warning", f"{name} 승인 대기",
               f"{tip[:7]} {(s.get('tip_subject') or '')[:80]}".strip(), stack=name, commit=tip)
    if (now - w.get("approval_since", now)) / 3600 > c.approval_hours(cfg):
        return ("skip", f"승인 대기 시간 초과 ({c.approval_hours(cfg)}시간)")
    return "wait"


def set_paused(name, by, reason):
    os.makedirs(f"{c.STATE}/deploy", mode=0o2750, exist_ok=True)
    c.write_json(f"{c.STATE}/deploy/{name}.paused", {"by": by, "at": c.now(), "reason": reason})


def rollback(name, st, cfg, d, s, path):
    """되돌리기 요청(요청 처리 프로세스가 권한을 확인하고 내려놓은 것)을 실행한다.

    서명한 승인 없이 이력 확인을 건너뛰는 유일한 원격 기능이므로 조건을 여기서 다시 본다: 켜 둔 서버인가, 이 스택에서 성공한 적이
    있는 최근 배포본인가, 그 커밋의 서명이 지금도 유효한가. 되돌린 스택은 같이 일시정지한다
    (그러지 않으면 다음 주기에 마지막 커밋이 다시 올라간다).
    """
    req = c.read_json(path, {}) or {}
    try:
        os.unlink(path)
    except OSError:
        pass
    target, who = req.get("commit"), str(req.get("by") or "?")[:80]

    def refuse(why):
        c.emit("rollback_rejected", "warning", f"{name} 되돌리기 거부", f"{c.actor(who)} 요청했지만 되돌리지 않았습니다. {why}", stack=name)

    on, depth = c.rollback_opts(cfg)
    old = current_deployed(st, d)
    if not req.get("local") and not on:
        return refuse("원격 되돌리기 꺼짐")
    if not (isinstance(target, str) and c.SHA_RE.match(target)):
        return refuse("커밋 형식 오류")
    if target == old:
        return refuse("이미 그 배포본임")
    if target not in [x["commit"] for x in c.rollback_candidates(name, depth, old)]:
        return refuse(f"되돌릴 수 있는 배포본이 아님 ({target[:7]})")
    err = precheck(name, st)
    if err:
        return refuse(err)
    repo_dir = f"{c.INTAKE}/{c.repo_key(st['repo'])}.git"
    rc, _, _ = v.git(repo_dir, "cat-file", "-e", f"{target}^{{commit}}")
    if rc != 0:
        return refuse(f"커밋을 찾을 수 없음 ({target[:7]})")
    sig = v.stack_signature(repo_dir, target, st, old, strict=True)
    if sig["status"] != "valid":            # 그 뒤에 키를 폐기했거나 서명자에서 뺐으면 되돌리지 못한다(병합이 합친 커밋도)
        return refuse(f"{v.reject_reason(sig)} ({target[:7]})")
    rc, out, _ = v.git(repo_dir, "log", "-1", "--format=%s", target)
    subject = out.strip()[:200] if rc == 0 else None
    set_paused(name, who, f"되돌림 {target[:7]}")
    c.emit("deploy_rollback", "critical", f"{name} 되돌리기", f"{c.actor(who)} {target[:7]} 배포본으로 되돌렸습니다. 배포는 일시정지 상태입니다.",
           stack=name, commit=target, account=req.get("account"))
    d["attempt"] = target
    d.pop("waiting", None)
    return execute(name, st, d, {"tip": target, "tip_subject": subject, "signature": sig}, target, old,
                   extra={"rollback": True, "rollback_by": who})


def env_secrets(deploy_dir):
    """배포 폴더 .env 의 값들. 배포 로그에 같은 문자열이 나오면 가린다(8자 이상인 값만)."""
    out = set()
    try:
        fd = os.open(os.path.join(deploy_dir, ".env"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            text = f.read(256 * 1024).decode("utf-8", "replace")
    except OSError:
        return []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        v = line.split("=", 1)[1].strip()
        # compose 는 값 뒤의 주석을 떼고 쓴다. 뗀 값과 적힌 그대로를 모두 가린다(어느 쪽이 찍힐지 모른다)
        if v[:1] in ("'", '"'):
            end = re.search(r"(?<!\\)" + v[0], v[1:])
            vals = [v[1:1 + end.start()]] if end else []
            if not end or end.end() + 1 < len(v):       # 따옴표로 끝나지 않는다(뒤에 주석이 있거나 닫지 않았다)
                vals.append(v)
        else:
            vals = [v, re.split(r"\s#", v, maxsplit=1)[0].rstrip()]
        out.update(x for x in vals if len(x) >= 8)
    return sorted(out, key=len, reverse=True)       # 긴 값부터 가려야 짧은 값이 긴 값을 쪼개지 않는다


class Log:
    mask = ()
    LIMIT = 16 << 20            # 배포 하나의 기록 상한(빌드 출력이 아무리 커도 디스크를 채우지 않게)

    def __init__(self, did):
        self.size = 0
        os.makedirs(f"{c.STATE}/deploy-logs", mode=0o2750, exist_ok=True)
        self.path = f"{c.STATE}/deploy-logs/{did}.log"
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
        self.f = os.fdopen(fd, "a", encoding="utf-8", errors="replace")
        os.chmod(self.path, 0o640)

    def w(self, line):
        for secret in self.mask:
            if secret in line:
                line = line.replace(secret, "***")
        text = f"{time.strftime('%H:%M:%S')} {line.rstrip()}\n"
        if self.size >= self.LIMIT:
            return
        self.size += len(text.encode("utf-8", "replace"))
        if self.size >= self.LIMIT:
            text = f"{time.strftime('%H:%M:%S')} … 기록이 {self.LIMIT >> 20} MiB 를 넘어 여기서 줄임\n"
        self.f.write(text)
        self.f.flush()

    def close(self):
        self.f.close()


def stage_commit(repo_dir, name, tip, group, log):
    """커밋의 파일을 root 소유 임시 폴더에 푼다.

    커밋이 아니라 그 트리를 푼다. 커밋을 주면 git 이 export-subst 를 적은 파일에 커밋 제목·작성자를 채워 넣는데,
    GitHub 병합 커밋의 그 값은 누구도 서명하지 않은 것이다(받는 것은 다시 계산한 트리뿐이다).
    """
    dst = f"{STAGE}/{name}"
    shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(dst, mode=0o750)
    ga = subprocess.Popen(["git", "-C", repo_dir, "-c", "tar.umask=0022", "archive",
                           "--format=tar", f"{tip}^{{tree}}"], env=c.GIT_ENV, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE)
    tx = subprocess.run(["tar", "-x", "--no-same-owner", "-C", dst], stdin=ga.stdout,
                        stderr=subprocess.PIPE, timeout=900)
    ga.stdout.close()
    err = ga.stderr.read().decode("utf-8", "replace")
    ga.stderr.close()
    if ga.wait() != 0 or tx.returncode != 0:
        log.w(err + tx.stderr.decode("utf-8", "replace"))
        return None
    if group and group != "root":            # group: 배포 폴더에 쓸 계정. 그 계정의 기본 그룹이 읽게 한다
        os.chown(dst, 0, user_gid(group))
    os.chmod(dst, 0o750)
    return dst


LFS_HEAD = b"version https://git-lfs.github.com/spec/v1\n"


def unfetched(repo_dir, tip, stage):
    """풀어 놓은 파일 중 내용이 빠진 것: (서브모듈의 경로들, Git LFS 파일의 경로들). 목록을 못 읽으면 None.

    저장소만 받으므로 서브모듈은 빈 폴더가 되고, LFS 파일은 어디서 받을지 적은 짧은 텍스트가 된다. 그대로 빌드하면
    오류 없이 틀린 것이 올라간다. .gitattributes 에 export-ignore 를 적은 경로는 git archive 가 풀지 않으므로
    여기에도 나오지 않는다. 배포에 필요 없는 서브모듈은 그렇게 뺀다.
    """
    rc, out, _ = v.git(repo_dir, "ls-tree", "-r", "-l", "-z", f"{tip}^{{tree}}")
    if rc != 0:
        return None
    subs, lfs = [], []
    for ent in out.split("\0"):
        meta, _, path = ent.partition("\t")
        got = meta.split()                                  # 모드, 종류, 해시, 크기
        if len(got) != 4 or not path:
            continue
        p = f"{stage}/{path}"
        if got[0] == "160000":
            if os.path.isdir(p):
                subs.append(path)
        elif got[0] in ("100644", "100755") and got[3].isdigit() and int(got[3]) < 1024 and os.path.isfile(p):
            with open(p, "rb") as f:
                body = f.read(1024)
            if body.startswith(LFS_HEAD) and b"\noid sha256:" in body:
                lfs.append(path)
    return subs, lfs


def unfetched_words(subs, lfs):
    """unfetched 의 결과를 사람이 읽을 수 있는 이유로. 빠진 것이 없으면 빈 글자."""
    def some(paths):
        return ", ".join(paths[:3]) + (f" 등 {len(paths)}개" if len(paths) > 3 else "")
    return " · ".join(([f"서브모듈은 받아 오지 않아 비어 있음: {some(subs)}"] if subs else [])
                      + ([f"Git LFS 파일은 받아 오지 않아 내용이 없음: {some(lfs)}"] if lfs else []))


# 배포 폴더에서 돌리는 삭제. 폴더로 바뀐 경로는 건드리지 않는다(지울 것은 추적하던 파일뿐이다).
# 경로 중간이 링크인 것도 건너뛴다. 끝나지 못한 배포가 폴더를 링크로 바꿔 두었으면 그 너머는 저장소의 파일이 아니다.
_LINKED = 'linked() { d=$1; while [ "$d" != "${d%/*}" ]; do d=${d%/*}; [ -L "$d" ] && return 0; done; return 1; }; '
RM_FILES = _LINKED + 'for p; do linked "$p" || { [ -d "$p" ] && [ ! -L "$p" ]; } || rm -f -- "$p" || exit 1; done'
RM_DIRS = _LINKED + 'for p; do linked "$p" || [ ! -d "$p" ] || [ -L "$p" ] || rmdir -- "$p" || exit 1; done'


def blocking_dirs(stage, gone):
    """지운 파일이 있던 폴더 중 새 커밋에서 파일(또는 링크)이 된 것과 그 아래 폴더. 깊은 것부터.

    rsync 는 비어 있지 않은 폴더를 파일로 바꾸지 못한다. --force 는 폴더에 남은 것을 모두 지우므로 쓰지 않는다.
    """
    out = set()
    for p in gone:
        up = [p[:i] for i, ch in enumerate(p) if ch == "/"]          # 얕은 것부터
        top = next((i for i, d in enumerate(up) if os.path.lexists(f"{stage}/{d}")
                    and (os.path.islink(f"{stage}/{d}") or not os.path.isdir(f"{stage}/{d}"))), None)
        if top is not None:
            out.update(up[top:])
    return sorted(out, key=lambda d: (-d.count("/"), d))


def remove_gone(repo_dir, user, dest, stage, olds, tip, log):
    """olds 의 커밋에 있고 tip 에 없는 파일을 배포 폴더에서 지운다.

    파일은 모든 커밋의 것을 먼저 지우고, 그다음에 빈 폴더를 지운다. 커밋마다 따로 하면 뒤 커밋의 파일이 남아 있는
    폴더를 앞에서 지우려다 실패한다.

    rsync 보다 먼저 한다. 폴더가 링크로 바뀐 뒤에 옛 경로를 지우면 링크를 따라가 새 파일을 지운다.
    이름을 바꾼 파일의 옛 이름도 지운다: git 은 기본으로 이름 바꾸기를 삭제로 세지 않는다(--no-renames).
    """
    gone = {}
    for old in olds:
        rc, out, err = v.git(repo_dir, "diff", "--no-renames", "--name-only", "-z", "--diff-filter=D", old, tip)
        if rc != 0:
            log.w("삭제 목록 생성 실패: " + err.strip()[:300])
            return False
        gone.update((p, None) for p in out.split("\0") if safe_rel(p) and not p.startswith(".github/"))
    if not gone:
        return True
    log.w(f"삭제 {len(gone)}개")
    for script, paths in ((RM_FILES, gone), (RM_DIRS, blocking_dirs(stage, gone))):
        if not paths:
            continue
        rc, _, err = c.run(as_user(user) + ["xargs", "-0", "sh", "-c", script, "sh"],
                           env={"PATH": c.GIT_ENV["PATH"], "LC_ALL": "C"}, cwd=dest,
                           input="\0".join(paths), timeout=300)
        if rc != 0:
            log.w(err[-2000:])
            if script is RM_DIRS:
                log.w("새 커밋에서 파일로 바뀐 폴더에 저장소에 없는 파일이 남아 있음. 서버에서 옮긴 뒤 다시 배포")
            return False
    return True


def sync_files(repo_dir, st, stage, olds, tip, log):
    """olds: 배포 폴더에 파일이 있을 수 있는 커밋들(배포본, 끝나지 못한 배포). 거기에만 있는 파일은 지운다."""
    user = dir_owner(st)
    dest = st["deploy_dir"].rstrip("/")
    if not remove_gone(repo_dir, user, dest, stage, [o for o in olds if o and o != tip], tip, log):
        return False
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
    return True


def compose_env():
    """docker compose 가 보는 환경 변수. 정책 검사와 실제로 올릴 때가 같아야 한다.

    compose 파일은 `${변수:+…}` 로 환경 변수에 따라 다른 내용이 될 수 있다. 검사할 때 없던 변수가 올릴 때
    생기면 검사를 통과한 것과 다른 설정이 올라간다. 그래서 compose 에는 이 목록만 넘긴다 — 배포마다 달라지는
    값(SIGNET_COMMIT 등)은 넣지 않는다. 정해진 절차(templates/compose.sh)도 docker 를 이 목록으로만 부른다.
    """
    return {"PATH": c.GIT_ENV["PATH"], "HOME": HOME, "LANG": "C.UTF-8",
            "DOCKER_CLI_HINTS": "false", "BUILDKIT_PROGRESS": "plain", "COMPOSE_ANSI": "never"}


def script_env(name, st, tip=""):
    """배포 절차(bash)가 받는 환경. compose 에 넘어가는 것은 compose_env 뿐이다(서버 스크립트는 직접 정한다)."""
    return {**compose_env(), "DEPLOY_DIR": st["deploy_dir"], "SIGNET_STACK": name, "SIGNET_COMMIT": tip}


def checked_path(name):
    """정책 검사를 통과한 compose 설정을 두는 곳(root 600). 배포 절차와 되돌리기는 이 파일로만 올린다."""
    return f"{HOME}/{name}.compose.json"


def checked_env_path(name):
    """검사할 때 읽은 .env 의 사본(root 600). 올릴 때 compose 는 배포 폴더의 .env 대신 이것을 읽는다."""
    return f"{HOME}/{name}.env"


def as_loaded(v):
    """`compose config` 출력의 값을, 그 출력을 compose 가 다시 읽었을 때의 값으로 바꾼다.

    출력은 $ 를 전부 $$ 로 적는다(다시 읽을 때 변수로 풀리지 않게). 그대로 검사하면 정책 검사는 `$${L}` 이라는
    없는 경로를 보고, docker 는 `${L}` 을 연다. 커밋에 든 그 이름의 심볼릭 링크가 호스트의 다른 곳을 가리킬 수 있다.
    짝이 없는 $ 가 있으면 다시 읽을 때 무엇으로 풀릴지 알 수 없으므로 ValueError. 열쇠는 compose 도 풀지 않는다.
    """
    if isinstance(v, str):
        if "$" in v.replace("$$", ""):
            raise ValueError("짝이 없는 $")
        return v.replace("$$", "$")
    if isinstance(v, list):
        return [as_loaded(x) for x in v]
    if isinstance(v, dict):
        return {k: as_loaded(x) for k, x in v.items()}
    return v


def last_line(err):
    return (err.strip().splitlines() or ["docker compose config 실패"])[-1][:300]


def read_dotenv(dd):
    """배포 폴더의 .env 원문(bytes). 없으면 빈 것. 링크이거나 보통 파일이 아니거나 너무 크면 ValueError.

    배포 폴더를 쓰기로 마운트한 컨테이너가 .env 를 다른 스택의 .env 로 가는 링크로 바꿀 수 있다. 따라가지 않는다.
    """
    try:
        fd = os.open(f"{dd}/.env", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return b""
    except OSError as e:
        raise ValueError(f".env 를 읽을 수 없음 (링크가 아닌 보통 파일이어야 함: {e.strerror})") from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):      # 폴더는 fdopen 이 받지 않으므로 먼저 본다
        os.close(fd)
        raise ValueError(".env 가 보통 파일이 아님")
    with os.fdopen(fd, "rb") as f:
        data = f.read((1 << 20) + 1)
    if len(data) > 1 << 20:
        raise ValueError(".env 가 너무 큼 (1MB 까지)")
    return data


# compose 가 기본으로 찾는 순서(compose-go 의 DefaultFileNames, DefaultOverrideFileNames). 각각 처음 있는 것 하나만 쓴다
DEFAULT_FILES = ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")
DEFAULT_OVERRIDES = ("compose.override.yml", "compose.override.yaml", "docker-compose.override.yml", "docker-compose.override.yaml")


def compose_files(dd, dotenv=b"", named=False):
    """compose 에 -f 로 넘길 파일들: .env(원문)의 COMPOSE_FILE, 없으면 compose 가 고르는 기본 파일과 override. 읽지 못하면 ValueError.
    named 가 참이면 COMPOSE_FILE 에 적은 것만 돌려준다(적지 않았으면 빈 목록).

    고르는 일을 compose 에 맡기지 않고 여기서 정한 것을 그대로 넘긴다. .env 를 읽는 방법이 compose 와 조금이라도
    다르면(BOM, 여러 줄 값, 이스케이프) 검사한 파일과 다른 파일이 합쳐진다.
    """
    env = dict(m.groups() for m in re.finditer(
        r"(?m)^\s*(?:export\s+)?(COMPOSE_FILE|COMPOSE_PATH_SEPARATOR)\s*[=:][ \t]*(.*?)[ \t]*\r?$",
        dotenv.decode("utf-8-sig", "replace")))
    val = {k: re.sub(r"\s+#.*$", "", x).strip().strip("'\"") for k, x in env.items()}
    if "$" in "".join(val.values()):
        raise ValueError(".env 의 COMPOSE_FILE 에 변수를 쓸 수 없음")
    out = [p.strip() if p.strip().startswith("/") else f"{dd}/{p.strip()}"
           for p in val.get("COMPOSE_FILE", "").split(val.get("COMPOSE_PATH_SEPARATOR") or ":") if p.strip()]
    if out or named:
        return out
    there = [[f"{dd}/{fn}" for fn in names if os.path.exists(f"{dd}/{fn}")] for names in (DEFAULT_FILES, DEFAULT_OVERRIDES)]
    # 하나도 없으면 없는 이름을 넘겨 오류가 나게 한다. 넘기지 않으면 compose 가 상위 폴더에서 찾는다
    return (there[0][:1] or [f"{dd}/{DEFAULT_FILES[0]}"]) + there[1][:1]


def named_files(dd):
    """.env 의 COMPOSE_FILE 이 가리키는 파일들. 적지 않았거나 .env 를 읽지 못하면 빈 목록(읽지 못한 것은 compose_config 가 알린다)."""
    try:
        return compose_files(dd, read_dotenv(dd), named=True)
    except ValueError:
        return []


def compose_parse(text):
    """policy.wrap_yaml 로 담은 텍스트를 compose 로 읽는다. 반환: (파일 안의 문서들, 오류)"""
    rc, out, err = c.run(["docker", "compose", "-p", "x", "--env-file", "/dev/null", "-f", "-", "config",
                          "--format", "json", "--no-interpolate"], env=compose_env(), timeout=60, cwd="/", input=text)
    if rc != 0:
        return None, last_line(err)
    try:
        got = json.loads(out)
    except ValueError:
        got = None
    keys = [f"x-f{i}" for i in range(text.count("\nx-f"))]       # 줄 맨 앞의 x-f 는 wrap_yaml 이 적은 것뿐이다
    if not isinstance(got, dict) or any(k not in got for k in keys):      # 확장 항목을 돌려주지 않는 옛 compose
        return None, "이 서버의 docker compose 로는 검사할 수 없음 (docker compose 를 올려야 함)"
    return [got[k] for k in keys], None


def unset_names(names, dotenv):
    """compose 가 값을 찾지 못한 이름을 둘로 나눈다: (compose 파일이 쓰는데 .env 에 없는 이름, .env 의 값에 든 $이름).

    뒤의 것은 `PW=ab$cd` 처럼 적은 값을 compose 가 변수로 읽어 지운 것이다. 이름을 .env 에 더할 일이 아니라
    그 값을 작은따옴표로 감싸야 한다.
    """
    inside = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", dotenv.decode("utf-8", "replace")))
    return sorted(set(names) - inside), sorted(set(names) & inside)


def stale_images(cfg):
    """새로 받지 않아 옛 이미지로 남을 수 있는 것: [(서비스, 이미지)].

    빌드하지 않는 서비스가 latest(또는 태그 없음)를 쓰는데 pull_policy 가 없으면, compose 는 서버에 있는 이미지를
    그대로 쓴다. CI 가 같은 이름으로 새 이미지를 올려도 배포는 성공하고 옛 것이 돈다.
    """
    out = []
    for name, svc in sorted(cfg["services"].items()):
        img = svc.get("image") if isinstance(svc, dict) else None
        if not isinstance(img, str) or svc.get("build") or svc.get("pull_policy") or "@" in img:
            continue
        if img.rpartition("/")[2].partition(":")[2] in ("", "latest"):
            out.append((name, img))
    return out


def compose_config(name, st):
    """docker 가 실제로 쓸 compose 설정(저장소 파일 + 서버의 override·.env). 반환: (dict 또는 None, 오류 문구)

    프로필로 꺼 둔 서비스까지 전부 본다(--profile "*"). .env 의 값은 풀려 들어 있다. 기록에 남기지 않는다.

    한 번만 읽는다. 검사한 것과 남겨 두고 올리는 것(RAW)이 같은 출력이어야 한다. 두 번 읽으면 그 사이에
    배포 폴더를 쓸 수 있는 쪽이 파일을 바꿔치기할 수 있다. env_file 은 풀지 않고(--no-env-resolution)
    경로째 남겨 검사한다. 올릴 때 compose 가 그 파일을 읽는다(그 경로는 정책 검사가 본다).
    이 옵션을 모르는 옛 compose 에서는 풀린 결과를 쓰고, env_file 경로는 보지 못했다고 표시한다.
    검사할 dict 는 docker 가 실제로 쓸 값이고(as_loaded), RAW 는 출력 그대로다.

    .env 도 한 번만 읽어 root 만 쓰는 폴더의 사본으로 넘긴다(ENV_RAW). override 와 .env 도 다른 파일과 똑같이
    검사한다: 배포 폴더를 쓰기로 마운트한 컨테이너가 만들 수 있어서, 관리자가 쓴 것인지 알 수 없다.
    """
    dd = st["deploy_dir"].rstrip("/")
    try:
        dotenv = read_dotenv(dd)
        files = compose_files(dd, dotenv)
        bad = policy.outside_reads(dd, files, policy.read_allow(st)["binds"], compose_parse)
    except ValueError as e:
        bad = [str(e)]
    if bad:
        return None, " · ".join(bad[:5])[:600]
    for old in glob.glob(f"{HOME}/.{name}.*.env*"):       # 도중에 죽은 실행이 남긴 사본
        try:
            if time.time() - os.lstat(old).st_mtime > 3600:
                os.unlink(old)
        except OSError:
            pass
    copy = f"{HOME}/.{name}.{os.getpid()}.env"
    try:
        write_private(copy, dotenv)
        cfg, err = _compose_config(st, copy, files)
    finally:
        c.discard(copy)
    if cfg is not None:
        cfg[ENV_RAW] = dotenv
    return cfg, err


def _compose_config(st, dotenv, files):
    """compose_config 의 뒷부분. dotenv: .env 대신 읽힐 파일. files: 합칠 파일(-f 가 .env 의 COMPOSE_FILE 을 이긴다)."""
    base = ["docker", "compose", "--env-file", dotenv, "--profile", "*", *(x for f in files for x in ("-f", f)),
            "config", "--format", "json"]
    env = dict(compose_env(), COMPOSE_EXPERIMENTAL_GIT_REMOTE="false", COMPOSE_EXPERIMENTAL_OCI_REMOTE="false")
    rc, out, err = c.run(base + ["--no-env-resolution"], cwd=st["deploy_dir"], env=env, timeout=120)
    unseen = False
    if rc != 0 and "no-env-resolution" in err:         # 옛 compose
        rc, out, err = c.run(base, cwd=st["deploy_dir"], env=env, timeout=120)
        unseen = True
    if rc != 0:
        return None, last_line(err)
    try:
        cfg = json.loads(out)
    except ValueError:
        return None, "docker compose config 의 결과를 읽지 못함"
    if not isinstance(cfg, dict) or not isinstance(cfg.get("services"), dict):
        return None, "docker compose config 의 결과를 읽지 못함"
    try:
        cfg = as_loaded(cfg)
    except ValueError:
        return None, "docker compose config 가 $ 를 $$ 로 적지 않아 검사할 수 없음 (docker compose 를 올려야 함)"
    if unseen:
        cfg[ENV_FILE_UNSEEN] = True
    if UNSET_RE.search(err):            # 기본값(${이름:-…})을 적은 것과 .env 에 `이름=` 으로 비워 둔 것은 알리지 않는다
        cfg[UNSET] = UNSET_RE.findall(err)
    cfg[RAW] = out
    return cfg, None


def held_writes(name, st):
    """이 스택의 컨테이너(멈춘 것 포함)가 지금 쓰기로 마운트한 호스트 폴더: [(누가, 경로)]. 알 수 없으면 None."""
    def ask(*args):
        rc, out, _ = c.run(["docker", *args], env=compose_env(), timeout=60)
        return out if rc == 0 else None
    out = ask("ps", "-a", "--no-trunc", "--filter", f"label={PRUNE_LABEL}", "--format",
              '{{.ID}}\t{{.Label "com.docker.compose.project.config_files"}}\t{{.Label "com.docker.compose.project.working_dir"}}')
    if out is None:
        return None
    dd = os.path.realpath(st["deploy_dir"])
    ids = []
    for line in out.splitlines():
        cid, _, rest = line.partition("\t")
        files, _, wd = rest.partition("\t")
        if checked_path(name) in files.split(",") or (wd and os.path.realpath(wd) == dd):
            ids.append(cid)
    held = []
    for cid in ids:
        got = ask("inspect", "--type", "container", cid)
        if got is None:
            continue                    # 묻는 사이에 없어졌다
        try:
            info = json.loads(got)[0]
            who = HELD + str(info.get("Name") or cid[:12]).lstrip("/")
            for m in info.get("Mounts") or []:
                if not m.get("RW"):
                    continue
                src = m.get("Source") if m.get("Type") == "bind" else None
                if m.get("Type") == "volume" and m.get("Name"):      # 호스트 폴더를 묶은 이름 붙은 볼륨
                    vol = ask("volume", "inspect", m["Name"])
                    if vol is None:
                        return None
                    opts = json.loads(vol)[0].get("Options") or {}
                    src = opts.get("device") if opts.get("type") in (None, "", "none") else None
                if isinstance(src, str) and src.startswith("/"):
                    held.append((who, src))
        except (ValueError, LookupError, AttributeError, TypeError):
            return None
    return held


def evict(name, st, cfg, held, log):
    """되돌릴 때, 옛 설정이 쓰는 경로를 쓰기로 마운트한 컨테이너를 지운다. 반환: 다시 본 held_writes.

    그 컨테이너는 되돌리려는 배포의 것이라 어차피 새로 만들어진다. 그대로 두면 정책 검사에 걸려 되돌리지 못한다.
    지운 뒤에 경로를 다시 보므로, 그 전에 링크로 바꿔 두었어도 검사가 본다.
    이 프로젝트의 것만 지운다. held_writes 는 배포 폴더에서 다른 이름으로 띄운 것도 담는데, 그것은 되돌리기가 다시 만들지 않는다.
    """
    allow = policy.read_allow(st)
    rc, out, _ = c.run(["docker", "ps", "-a", "--filter", f"label={PRUNE_LABEL}={cfg.get('name')}", "--format", "{{.Names}}"],
                       env=compose_env(), timeout=60)
    own = set(out.split()) if rc == 0 else set()
    who = sorted({w for w, p in held if w.removeprefix(HELD) in own and policy.violations(cfg, st["deploy_dir"], allow, [(w, p)])})
    for w in who:
        cid = w.removeprefix(HELD)
        rc, _, err = c.run(["docker", "rm", "-f", cid], env=compose_env(), timeout=120)
        log.w(f"  되돌릴 설정의 경로를 마운트한 컨테이너 지움: {cid}" if rc == 0 else f"  컨테이너 {cid} 를 지우지 못함: {last_line(err)}")
    return held_writes(name, st) if who else held


def policy_check(name, st, log, dp=None, back=False, hold=None):
    """정해진 절차로 올리는 compose 가 호스트에 접근하는지 본다. 반환: 오류 문구 또는 None

    dp: 저장소의 [deploy]. 거기 적은 서비스는 검사한 설정 안에 있는 것이어야 한다.
    back: 이전 배포본으로 되돌리는 중인가(evict). 그때는 .env 에 없는 이름이 있어도 막지 않는다(한 번 돌던 배포본이다).
    hold(프로젝트): 컨테이너를 지우기 직전에 불러 지금 것을 보관해 둔다. 보관하지 못하면(거짓) 지우지 않는다.
    """
    drop_checked(name)                  # 검사하지 않은 설정이 남아 쓰이지 않게, 통과했을 때만 새로 둔다
    cfg, err = compose_config(name, st)
    if cfg is None:
        log.w(f"compose 설정 오류: {err}")
        return "compose 설정 오류"
    raw, dotenv = cfg.pop(RAW, None), cfg.pop(ENV_RAW, b"")
    missing, eaten = unset_names(cfg.pop(UNSET, ()), dotenv)
    if cfg.pop(ENV_FILE_UNSEEN, None):
        log.w("  참고: 이 서버의 docker compose 는 env_file 이 읽는 경로를 알려 주지 않아 그 항목은 검사하지 못함")
    why = project_conflict(name, st, cfg.get("name"))
    held = held_writes(name, st)
    # 검사하지 않은 서비스를 docker compose run 으로 올리지 못하게
    extra = [f"{it['service']}: [deploy] {when} 에 적은 서비스가 compose 설정에 없음"
             for when in ("before", "after") for it in (dp or {}).get(when) or [] if it["service"] not in cfg["services"]]
    allow = policy.read_allow(st)
    if (back and held and not why and not extra and not policy.violations(cfg, st["deploy_dir"], allow)
            and policy.violations(cfg, st["deploy_dir"], allow, held) and (hold is None or hold(cfg.get("name")))):
        held = evict(name, st, cfg, held, log)
    bad = policy.violations(cfg, st["deploy_dir"], allow, held or ())
    if held is None:
        bad.append("지금 있는 컨테이너가 무엇을 마운트했는지 확인하지 못함 (docker 가 답하지 않음)")
    if why:
        bad.append(why)
    bad += extra
    for b in bad[:40]:
        log.w("  허용되지 않음: " + b)
    if bad:
        log.w(f"  고칠 줄과 허용하는 방법은 서버에서 봅니다: sudo signet check {name}")
        return f"허용되지 않은 compose 설정 {len(bad)}건 · {bad[0]}"[:200]
    if eaten:
        log.w(f"  참고: .env 의 값에 든 ${', $'.join(eaten)} 을 compose 가 변수로 읽어 지움. 글자 그대로 쓰려면 그 값을 작은따옴표로 감싼다")
    if missing:
        log.w(f"  서버의 .env 에 없는 이름: {', '.join(missing)}")
        log.w("  값을 적는다. 비워도 되는 값이면 .env 에 `이름=` 으로 적거나 compose 파일에 ${이름:-} 로 적는다")
        if not back:
            return f"서버의 .env 에 없는 이름: {', '.join(missing)}"[:200]
    for svc, img in stale_images(cfg):
        log.w(f"  참고: {svc} 의 {img} 은 서버에 이미 있으면 새로 받지 않음. 새 이미지를 올려 배포한다면 pull_policy: always 를 적는다")
    keep_checked(name, raw if raw is not None else json.dumps(cfg), dotenv)
    log.w("통과")
    return None


def project_conflict(name, st, project):
    """compose 프로젝트 이름이 다른 스택이나 signet 밖의 compose 프로젝트와 겹치는가. 겹치면 그 문구.

    프로젝트 이름은 컨테이너를 묶는 열쇠다. 스택 A 의 커밋이 name 을 스택 B 의 것으로 적으면 B 의 컨테이너를
    A 의 정의로 바꾸고, 되돌리기(--remove-orphans)는 B 의 나머지를 지운다. 스택마다 서명자를 정해 둔 제한이
    그렇게 무력해지지 않게 한다.
    """
    if not (isinstance(project, str) and PROJECT_RE.match(project)):
        return f"compose 프로젝트 이름 {str(project)[:40]!r} 을 쓸 수 없음"
    mine = checked_path(name)
    for fn in os.listdir(HOME) if os.path.isdir(HOME) else []:
        other = fn[:-len(".compose.json")] if fn.endswith(".compose.json") else None
        if other and other != name and checked_project(other) == project:
            return f"compose 프로젝트 이름 {project} 을 스택 {other} 이 쓰고 있음"
    rc, out, _ = c.run(["docker", "ps", "-a", "--filter", f"label={PRUNE_LABEL}={project}", "--format",
                        '{{.Label "com.docker.compose.project.config_files"}}\t{{.Label "com.docker.compose.project.working_dir"}}'],
                       env=compose_env(), timeout=60)
    if rc != 0:
        return "compose 프로젝트 이름을 확인하지 못함 (docker ps 실패)"
    dd = os.path.realpath(st["deploy_dir"])
    for line in out.splitlines():
        files, _, wd = line.partition("\t")
        if mine in files.split(",") or (wd and os.path.realpath(wd) == dd):
            continue                    # 이 스택이 올린 것(검사한 설정으로, 또는 예전처럼 배포 폴더에서)
        return f"compose 프로젝트 이름 {project} 을 이 스택 밖의 컨테이너가 쓰고 있음 ({(wd or files)[:80]})"
    return None


def write_private(path, data):
    """root 만 읽는 파일로 쓴다(600). 다 쓴 뒤에 옮긴다."""
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:               # .env 의 조각이 남지 않게
        c.discard(tmp)
        raise


def keep_checked(name, text, dotenv=b""):
    """검사한 설정을 그대로 적어 둔다. 배포 폴더의 compose 파일과 .env 는 검사 뒤에도 바뀔 수 있다
    (배포 폴더를 마운트한 컨테이너, 빌드 도중). 올릴 때는 그 파일들을 다시 읽지 않고 이것만 쓴다.
    .env 의 값은 이미 풀려 있고 경로는 절대 경로다. env_file 은 경로째 남아 올릴 때 compose 가 읽는다.

    .env 도 그때의 사본을 둔다. 설정만 남기면 compose 가 올릴 때 배포 폴더의 .env 를 또 읽어, 거기 적힌
    COMPOSE_PROJECT_NAME 이 검사한 이름을 이긴다(다른 스택의 컨테이너를 바꾼다)."""
    write_private(checked_env_path(name), dotenv)
    write_private(checked_path(name), text.encode("utf-8"))


def checked_project(name):
    """검사한 설정의 compose 프로젝트 이름. 읽지 못하거나 모양이 다르면 None."""
    try:
        with open(checked_path(name), encoding="utf-8") as f:
            v = json.load(f).get("name")
    except (OSError, ValueError, AttributeError):
        return None
    return v if isinstance(v, str) and PROJECT_RE.match(v) else None


def drop_checked(name):
    for path in (checked_path(name), checked_env_path(name)):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


def docker(name, st, *args, timeout=120):
    env = compose_env()
    if args[:1] == ("compose",):        # 검사한 설정으로만 올린다(정해진 절차의 스택)
        if not os.path.isfile(checked_path(name)):
            return 1, "", "검사한 compose 설정이 없음"
        # .env 에 적힌 이름과 구분자가 검사한 것을 이기지 못하게 직접 정한다(templates/compose.sh 의 docker 도 같다)
        env.update(COMPOSE_FILE=checked_path(name), COMPOSE_PATH_SEPARATOR=":", COMPOSE_PROJECT_NAME=checked_project(name) or "")
        if os.path.isfile(checked_env_path(name)):          # 0.15.9 까지의 배포본에는 없다
            args = ("compose", "--env-file", checked_env_path(name), *args[1:])
    return c.run(["docker", *args], cwd=st["deploy_dir"], env=env, timeout=timeout)


def snapshot_containers(name, st, log, project):
    """되돌릴 수 있게, 이 프로젝트의 지금 컨테이너들의 이미지를 보관해 둔다(rollback = true 이거나 컨테이너를 지우기 전).

    새로 빌드하면 같은 태그가 새 이미지로 넘어가고 옛 이미지는 이름 없이 남아 정리 대상이 된다.
    태그를 하나 더 붙여 두면 지워지지 않는다. 반환: [(원래 이름, 이미지 id, 보관용 태그)]
    """
    snaps = []
    # compose ps 는 검사한 설정이 있어야 돈다. 정책 검사에서 막힌 뒤에는 그 파일이 없으므로 라벨로 찾는다
    rc, out, _ = docker(name, st, "ps", "-aq", "--filter", f"label={PRUNE_LABEL}={project}") if project else (1, "", "")
    for i, cid in enumerate(out.split() if rc == 0 else []):
        rc, o, _ = docker(name, st, "inspect", "-f", "{{.Config.Image}}\t{{.Image}}", cid)
        parts = o.strip().split("\t")
        if rc != 0 or len(parts) != 2 or not parts[1].startswith("sha256:"):
            continue
        keep = f"signet-rollback/{name.lower()}:{i}"
        if docker(name, st, "tag", parts[1], keep)[0] == 0:
            snaps.append((parts[0], parts[1], keep))
    log.w(f"되돌릴 이미지 {len(snaps)}개를 보관해 둠")
    return snaps


def drop_snapshot(name, st, snaps):
    for _, _, keep in snaps:
        docker(name, st, "rmi", keep)          # 태그만 뗀다. 쓰는 컨테이너가 없으면 이미지도 정리된다


def restore_containers(name, st, snaps, log):
    """실패한 배포 뒤에, 보관해 둔 이미지로 이전 컨테이너 구성을 다시 올린다(파일은 이미 되돌린 뒤)."""
    for img, iid, _ in snaps:
        if "@" not in img and not img.startswith("sha256:"):
            docker(name, st, "tag", iid, img)
    rc, out, err = docker(name, st, "compose", "up", "-d", "--no-build", "--remove-orphans", "--wait",
                          "--wait-timeout", str(ROLLBACK_WAIT), timeout=ROLLBACK_WAIT + 120)
    for ln in (out + err).splitlines()[-30:]:
        log.w("  " + ln)
    return rc == 0


def run_script(name, st, tip, log, steps, dp=None, did=None):
    """배포 절차를 돌린다. 반환: (성공 여부, 실패한 단계)

    dp: 저장소의 [deploy] 설정. 정해진 절차(template)를 쓰는 스택에서만 쓴다.
    """
    script = script_path(name, st)
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    extra = {}
    if st.get("template") and dp is not None:
        body = project.compose_script(script, dp)
        script = f"{HOME}/{name}.run.sh"          # root 만 쓰는 폴더에 만든다
        fd = os.open(script, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o700)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        extra = {"SIGNET_OPTIONAL": " ".join(dp["optional"]),
                 "SIGNET_WAIT_TIMEOUT": str(dp["wait_timeout"]),
                 "SIGNET_COMPOSE_FILE": checked_path(name), "SIGNET_ENV_FILE": checked_env_path(name)}
        project_name = checked_project(name)
        extra["SIGNET_PROJECT"] = project_name or ""
        if project_name:                   # 끝날 때 이 프로젝트가 빌드한 이름 없는 이미지만 정리한다
            extra["SIGNET_PRUNE_FILTER"] = f"label={PRUNE_LABEL}={project_name}"
        if not OPTS["prune_images"] or not project_name:
            extra["SIGNET_PRUNE_LATER"] = "1"
        if OPTS["prune_images"] and OPTS["parallel"] > 1:   # 다른 스택이 빌드하는 중일 수 있다. 정리는 나중에 한 번
            extra["SIGNET_PRUNE_LATER"] = "1"
            want_prune()
    elif dp and (dp["before"] or dp["after"] or dp["optional"]):
        log.w(f"{project.FILE} 의 [deploy] 는 쓰지 않음 (서버의 배포 스크립트 사용)")
    env = script_env(name, st, tip)
    env.update(extra)
    if did and not OPTS["expose_container_logs"]:
        # 실패했을 때 붙이는 컨테이너 로그는 앱의 출력이다. 무엇이 찍힐지 모르므로 API 서버로 내보내는
        # 배포 기록에 싣지 않고 root 만 읽는 파일에 따로 둔다.
        os.makedirs(PRIVATE, mode=0o700, exist_ok=True)
        env["SIGNET_PRIVATE_LOG"] = f"{PRIVATE}/{did}.log"
        os.close(os.open(env["SIGNET_PRIVATE_LOG"], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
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
            if line.startswith(STEP_MARK) and len(steps) >= MAX_STEPS:
                # 훅의 출력(컨테이너 안에서 나온 텍스트)도 이 줄을 낼 수 있다. 끝없이 받으면 배포 기록이 그만큼 커진다
                if not cur.get("full"):
                    cur["full"] = True
                    log.w(f"단계가 {MAX_STEPS}개를 넘어 더 나누지 않음")
                log.w(line)
            elif line.startswith(STEP_MARK):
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


def has_partial(st, d):
    """끝나지 못한 배포의 파일이 이 배포 폴더에 있는가. 그 뒤에 배포 폴더를 바꿨으면 새 폴더의 것은 우리가 푼 것이 아니다."""
    return bool(d.get("partial")) and d.get("partial_dir") == st["deploy_dir"].rstrip("/")


def leftovers(repo_dir, st, d):
    """성공하지도 되돌리지도 못해 파일이 배포 폴더에 남아 있을 수 있는 커밋들(execute 가 적는다)."""
    out = d.get("partial") if has_partial(st, d) else None
    out = [x for x in out if isinstance(x, str) and c.SHA_RE.match(x)] if isinstance(out, list) else []
    # 강제 푸시 뒤 git 이 정리해 이제 없는 커밋은 비교할 수 없다
    return [x for x in out if v.git(repo_dir, "cat-file", "-e", f"{x}^{{commit}}")[0] == 0]


def restore_files(repo_dir, name, st, old, olds, log, steps):
    """실패한 배포가 반영한 파일을 이전 배포본으로 되돌린다. 배포 폴더가 항상 마지막으로 성공한 커밋과 같게."""
    t = time.time()
    log.w("── 파일 되돌림")
    ok = False
    try:
        stage = stage_commit(repo_dir, name, old, dir_owner(st), log)
        if stage:
            ok = sync_files(repo_dir, st, stage, olds, old, log)     # 새 커밋이 더한 파일은 지워진다
            shutil.rmtree(stage, ignore_errors=True)
    except Exception as e:
        log.w(f"예외: {type(e).__name__}: {e}")
    steps.append({"name": "파일 되돌림", "seconds": round(time.time() - t), "ok": ok})
    if not ok:
        log.w("되돌리지 못함. 배포 폴더에 새 커밋의 파일이 섞여 있을 수 있음")
    return ok


def execute(name, st, d, s, tip, old, *, manual=False, extra=None):
    repo_dir = f"{c.INTAKE}/{c.repo_key(st['repo'])}.git"
    did = f"{int(time.time())}-{name}"
    started = c.now()
    log = Log(did)
    log.mask = env_secrets(st["deploy_dir"])
    steps = []
    touched = {"files": False, "snaps": []}
    c.emit("deploy_started", "info", f"{name} 배포 시작",
           f"{tip[:7]} {(s.get('tip_subject') or '')[:80]}" + (" (수동)" if manual else ""),
           stack=name, commit=tip, deploy_id=did)
    d.update({"running": {"id": did, "commit": tip, "started_at": started}})
    c.write_json(dstate_path(name), d)

    left = leftovers(repo_dir, st, d)

    def done(result, step, why=""):
        if result == "succeeded":
            d.pop("partial", None)
        if result == "failed" and touched["files"] and old and old != tip:
            restored = restore_files(repo_dir, name, st, old, left + [tip], log, steps)
            if restored:
                d.pop("partial", None)
            if restored and touched["snaps"]:
                t = time.time()
                log.w("── 컨테이너 되돌림")
                # 되돌린 파일도 올리기 전에 지금의 허용 목록으로 다시 본다(허용을 거둔 뒤일 수 있다)
                ok = not policy_check(name, st, log, back=True) and restore_containers(name, st, touched["snaps"], log)
                steps.append({"name": "컨테이너 되돌림", "seconds": round(time.time() - t), "ok": ok})
            why = (why + " · " if why else f"{step} 단계 실패 · ") + \
                ("이전 배포본으로 되돌림" if restored else "되돌리지 못함")
        if touched["snaps"]:
            drop_snapshot(name, st, touched["snaps"])
        d.pop("running", None)
        log.close()
        return finish(name, st, d, s, tip, result, step, why, did=did, started=started,
                      steps=steps, manual=manual, extra=extra)
    try:
        t = time.time()
        log.w("── 체크아웃")
        stage = stage_commit(repo_dir, name, tip, dir_owner(st), log)
        steps.append({"name": "체크아웃", "seconds": round(time.time() - t), "ok": bool(stage)})
        if not stage:
            return done("failed", "체크아웃")
        gaps = unfetched(repo_dir, tip, stage)
        why = "커밋의 파일 목록을 읽지 못함" if gaps is None else unfetched_words(*gaps)
        if why:
            log.w(why)
            # 되돌릴 때는 막지 않는다. 한 번 돌던 배포본이다(policy_check 의 back 과 같다)
            if not (extra or {}).get("rollback"):
                shutil.rmtree(stage, ignore_errors=True)
                steps[-1]["ok"] = False
                return done("failed", "체크아웃", why)
        try:                            # 저장소의 signet.config.toml: 배포 단계
            dp = project.read_deploy(stage, st["branch"])
        except project.ConfigError as e:
            shutil.rmtree(stage, ignore_errors=True)
            steps.append({"name": "프로젝트 설정", "seconds": 0, "ok": False})
            log.w(f"{project.FILE}: {e}")
            return done("failed", "프로젝트 설정", str(e))
        t = time.time()
        log.w("── 파일 동기화")
        touched["files"] = True
        # 여기서부터 이 커밋의 파일이 배포 폴더에 섞인다. 성공하거나 되돌리기 전에 멈추면(재부팅 등) 다음 배포가
        # 이것을 보고 남은 파일을 지운다. 첫 배포였다면 폴더가 비어 있지 않아도 이어서 배포한다(tick)
        d["partial"], d["partial_dir"] = [x for x in left if x != tip][-20:] + [tip], st["deploy_dir"].rstrip("/")
        c.write_json(dstate_path(name), d)
        ok = sync_files(repo_dir, st, stage, [old] + left, tip, log)
        steps.append({"name": "파일 동기화", "seconds": round(time.time() - t), "ok": ok})
        shutil.rmtree(stage, ignore_errors=True)
        if not ok:
            return done("failed", "파일 동기화")
        d["partial"] = [tip]            # 앞서 남은 파일은 방금 지웠다
        log.mask = env_secrets(st["deploy_dir"])
        if st.get("template"):          # 서버 스크립트를 쓰는 스택은 root 가 직접 쓴 절차라 검사하지 않는다
            t = time.time()
            log.w("── 정책 검사")
            back = bool((extra or {}).get("rollback"))
            keep = st.get("rollback") is True and old and old != tip

            def hold(project):          # 되돌리기에 실패하면 지운 컨테이너를 되살린다(rollback 을 켜지 않은 스택도)
                touched["snaps"] = touched["snaps"] or snapshot_containers(name, st, log, project)
                return touched["snaps"]
            err = policy_check(name, st, log, dp, back=back, hold=hold)
            steps.append({"name": "정책 검사", "seconds": round(time.time() - t), "ok": not err})
            if err:
                return done("failed", "정책 검사", err)
            if keep:
                hold(checked_project(name))
        try:
            ok, step = run_script(name, st, tip, log, steps, dp, did)
        except project.ConfigError as e:
            return done("failed", "프로젝트 설정", str(e))
        if not ok:
            return done("failed", step)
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


def fresh_dir(st):
    """배포 폴더가 있고, 서버에만 두는 파일(.env, override) 말고는 비어 있는가."""
    dd = (st.get("deploy_dir") or "").rstrip("/")
    try:
        if not dd or os.path.islink(dd):
            return False
        return all(fn in PROTECT for fn in os.listdir(dd))
    except OSError:
        return False


def prepare_new_dir(st):
    """원격으로 추가한 스택의 첫 배포: 빈 새 폴더에만 푼다. 반환: 오류 문구 또는 None

    서버에만 두는 파일(.env, compose override)은 미리 놓여 있어도 빈 폴더로 본다.
    그 파일 없이는 뜨지 않는 프로젝트가 첫 배포부터 성공하게 하려는 것이다.
    """
    dd = st["deploy_dir"].rstrip("/")
    parent = os.path.dirname(dd)
    if os.path.lexists(dd):
        if os.path.islink(dd) or not os.path.isdir(dd):
            return "배포 폴더가 이미 있음 (빈 폴더에만 배포 가능)"
        for fn in os.listdir(dd):
            fp = os.path.join(dd, fn)
            if fn not in PROTECT or os.path.islink(fp) or not os.path.isfile(fp):
                return "배포 폴더가 이미 있음 (빈 폴더에만 배포 가능. .env 와 compose override 는 있어도 됨)"
        return None
    ps = os.stat(parent)
    os.mkdir(dd, 0o755)
    if st.get("deploy_user"):           # [remote_stacks] deploy_user: 새 폴더의 소유자(로그인할 수 없는 전용 계정)
        import pwd
        try:
            pw = pwd.getpwnam(st["deploy_user"])
        except KeyError:
            os.rmdir(dd)
            return f"이 서버에 없는 계정: {st['deploy_user']}"
        os.chown(dd, pw.pw_uid, pw.pw_gid)
    else:
        os.chown(dd, ps.st_uid, ps.st_gid)
    return None


def perm_problem(st):
    """배포 폴더와 compose 가 읽는 파일을 아무나 고칠 수 있으면 서명 확인이 소용없다.

    signet 은 그 폴더에서 docker compose 를 root 로 돌린다. 폴더의 소유자는 그 안의 파일을 바꿔치기할 수
    있으므로, 소유자는 root 이거나 로그인할 수 없는 계정이어야 한다. 반환: 오류 문구 또는 None
    """
    if st.get("trust_deploy_owner") is True:
        return None
    import pwd
    dd = st["deploy_dir"].rstrip("/")
    try:
        sd = os.lstat(dd)
    except OSError:
        return "배포 폴더 없음"
    if sd.st_mode & 0o022:
        return "배포 폴더를 그룹·다른 계정이 쓸 수 있음 (chmod go-w 필요)"
    if sd.st_uid != 0:
        try:
            pw = pwd.getpwuid(sd.st_uid)
            who, shell = pw.pw_name, os.path.basename(pw.pw_shell or "")
        except KeyError:
            who, shell = f"uid {sd.st_uid}", "nologin"
        if shell not in ("nologin", "false"):
            return (f"배포 폴더의 소유자({who})이 로그인할 수 있는 계정임. 로그인할 수 없는 전용 계정이나 root 로 "
                    "바꾸거나, 그 계정을 믿는다면 스택에 trust_deploy_owner = true")
    # .env 의 COMPOSE_FILE 이 가리키는 파일도 compose 가 읽는다. 기본 이름이 아니어도 똑같이 본다
    more = [p[len(dd) + 1:] if p.startswith(dd + "/") else p for p in named_files(dd)]
    for fn in PROTECT + project.COMPOSE_FILES + tuple(more):
        try:
            sf = os.lstat(fn if fn.startswith("/") else f"{dd}/{fn}")
        except OSError:
            continue
        import stat as _s
        if not _s.S_ISREG(sf.st_mode):
            return f"{fn} 이 보통 파일이 아님"
        if sf.st_mode & 0o022 or sf.st_uid not in (0, sd.st_uid):
            return f"{fn} 을 다른 계정이 쓸 수 있음 (소유자는 root 나 배포 폴더의 소유자, chmod go-w 필요)"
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
    if not (first and st.get("managed")):
        err = perm_problem(st)
        if err:
            return err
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


def history_path(name):
    return f"{c.STATE}/deploy/{name}.history"


def drop_history(name):
    try:
        os.unlink(history_path(name))
    except OSError:
        pass


def history_accept(name, tip):
    """지금 마지막 커밋을 새 기준으로 받기로 한 승인(요청 처리 프로세스가 서명을 확인하고 적은 것). 없으면 None.

    다른 커밋을 가리키거나 기한(24시간)이 지난 것은 지운다.
    """
    h = c.read_json(history_path(name))
    if h is None:
        return None
    ok = (isinstance(h, dict) and h.get("commit") == tip and isinstance(h.get("by"), str) and h["by"]
          and isinstance(h.get("expires"), str) and h["expires"] >= c.now())
    if not ok:
        drop_history(name)
        return None
    return h


def tick(name, st, cfg):
    s = c.read_json(f"{c.STATE}/stacks/{name}.json", {}) or {}
    d = c.read_json(dstate_path(name), {}) or {}
    run = d.pop("running", None)
    if run:                 # 관찰 모드 스택도 손으로 배포하다 꺼졌을 수 있으니 mode 보다 먼저 본다
        interrupted(name, st, d, s, run)
    rb = f"{c.STATE}/deploy/{name}.rollback"
    if c.stack_mode(cfg, st) != "enforce":
        if os.path.exists(rb):          # 남겨 두면 나중에 enforce 로 바꾸는 순간 옛 요청이 실행된다
            who = str((c.read_json(rb, {}) or {}).get("by") or "?")[:80]
            os.unlink(rb)
            c.emit("rollback_rejected", "warning", f"{name} 되돌리기 거부",
                   f"{c.actor(who)} 요청했지만 되돌리지 않았습니다. 관찰 모드 스택입니다.", stack=name)
        return
    if os.path.exists(rb):  # 일시정지보다 먼저 본다(멈춰 둔 스택도 되돌릴 수 있어야 한다)
        return rollback(name, st, cfg, d, s, rb)
    if c.paused(name):      # 일시정지: 감시와 서명 판정은 계속 돌고, 배포만 멈춘다. 재개하면 그때의 마지막 커밋을 판정한다
        return
    tip = s.get("tip")
    if not tip or not c.SHA_RE.match(tip):
        return
    old = current_deployed(st, d)
    retry = f"{c.STATE}/deploy/{name}.retry"
    if os.path.exists(retry):
        # 재배포 요청(계정+OTP 확인을 거친 것). 실패하거나 건너뛴 마지막 커밋을 한 번 더 시도한다.
        # 서명·이력·CI 확인은 아래에서 똑같이 다시 한다.
        os.unlink(retry)
        if d.get("attempt") == tip and d.get("result") in ("failed", "skipped"):
            d.pop("attempt", None)
            d.pop("waiting", None)
            try:                        # 다시 여는 커밋은 승인도 새로 받는다
                os.unlink(c.approval_path(name))
            except OSError:
                pass
    # 이력 이어 받기(서명한 승인, 명세 6.15). 지금 마지막 커밋을 가리키고 기한 안인 것만 쓴다.
    hist = history_accept(name, tip)
    if hist and d.get("attempt") == tip and d.get("result") == "rejected" and d.get("failed_step") == "이력":
        d.pop("attempt", None)          # 이력 때문에 거부했던 그 커밋을 다시 판정한다(서명 확인은 아래에서 똑같이)
        d.pop("waiting", None)
    # 제외하면서 컨테이너를 내린 스택을 되살렸으면(down), 배포본이 그대로여도 한 번 더 배포해 컨테이너를 올린다
    if (tip == old and not d.get("down")) or d.get("attempt") == tip:
        return
    # 첫 배포: 원격으로 추가한 스택이거나, 서버에서 추가했고 배포 폴더가 아직 비어 있는 스택.
    # 어느 쪽이든 서명은 아래에서 똑같이 확인하고, 이미 무엇인가 든 폴더에는 풀지 않는다(prepare_new_dir).
    # 첫 배포가 파일을 푼 뒤에 실패했으면 폴더에 든 것은 우리가 푼 것이다. 그때는 이어서 배포한다(partial).
    resume = not old and has_partial(st, d)
    first = not old and (bool(st.get("managed")) or resume or fresh_dir(st))
    rewritten = False
    err = precheck(name, st, first)
    if err:
        return finish(name, st, d, s, tip, "failed", "설정", err)
    repo_dir = f"{c.INTAKE}/{c.repo_key(st['repo'])}.git"

    memo = {}                           # 이 판정 안에서 같은 커밋의 서명을 여러 번 보지 않게
    sig = v.stack_signature(repo_dir, tip, st, old, memo)
    if sig["status"] != "valid":
        return finish(name, st, d, s, tip, "rejected", "서명", v.reject_reason(sig))
    s["signature"] = sig
    if first:
        dd = st["deploy_dir"].rstrip("/")
        there = resume and os.path.isdir(dd) and not os.path.islink(dd)
        err = (None if there else prepare_new_dir(st)) or perm_problem(st)
        if err:
            return finish(name, st, d, s, tip, "failed", "설정", err)
    elif not old:
        return finish(name, st, d, s, tip, "rejected", "이력",
                      "현재 배포 커밋 확인 불가 · 수동 배포 필요")
    else:
        rc, _, _ = v.git(repo_dir, "merge-base", "--is-ancestor", old, tip)
        if rc != 0 and not hist:
            return finish(name, st, d, s, tip, "rejected", "이력",
                          f"배포본({old[:7]})의 후속 커밋이 아님")
        rewritten = rc != 0             # 서명한 승인으로 새 이력을 받는다. CI·배포 승인을 기다리는 동안에도 승인은 남겨 둔다
    if st.get("require_signed") == "all" and old:
        # 마지막 커밋만이 아니라 이전 배포본 뒤의 모든 커밋에 허용 키의 서명이 있어야 한다.
        rc, out, _ = v.git(repo_dir, "rev-list", "--max-count=2001", f"{old}..{tip}")
        shas = out.split()
        if rc != 0 or len(shas) > 2000:
            return finish(name, st, d, s, tip, "rejected", "서명", "커밋 목록 확인 불가 (2000개 초과 등)")
        for sha in shas[1:]:
            if v.stack_signature(repo_dir, sha, st, old, memo)["status"] != "valid":
                return finish(name, st, d, s, tip, "rejected", "서명",
                              f"서명이 없거나 모르는 키로 서명한 커밋 포함: {sha[:7]}")
    w = d.get("waiting") or {}
    # 승인을 기다리는 동안(사흘까지) 주기마다 GitHub 에 CI 를 다시 묻지 않는다
    gate = "go" if w.get("commit") == tip and w.get("ci_passed") else ci_gate(name, st, tip, d)
    if gate == "wait":
        return
    if gate != "go":
        return finish(name, st, d, s, tip, "skipped", "CI", gate[1],
                      severity=gate[2] if len(gate) > 2 else None)
    ap = approval_gate(name, st, cfg, tip, d, s)
    if ap == "wait":
        return
    if isinstance(ap, tuple):
        return finish(name, st, d, s, tip, "skipped", "승인", ap[1])
    if rewritten:
        c.emit("history_accepted", "critical", f"{name} 새 이력으로 배포",
               f"{hist['by']} 키로 승인해 {old[:7]}에서 이어지지 않는 {tip[:7]}을 배포합니다.",
               stack=name, commit=tip, account=hist.get("account"), signer=hist["by"])
        ap = dict(ap or {}, history_accepted_by=hist["by"])
    drop_history(name)
    d["attempt"] = tip
    return execute(name, st, d, s, tip, old, extra=ap)


def load_opts(cfg):
    ops = cfg.get("ops") if isinstance(cfg.get("ops"), dict) else {}
    ret = cfg.get("retention") if isinstance(cfg.get("retention"), dict) else {}
    dep = cfg.get("deploy") if isinstance(cfg.get("deploy"), dict) else {}
    OPTS["expose_container_logs"] = ops.get("expose_container_logs") is True
    OPTS["prune_images"] = dep.get("prune_images") is not False
    par = dep.get("parallel")
    OPTS["parallel"] = par if isinstance(par, int) and not isinstance(par, bool) and 1 <= par <= 8 else 1
    for k, lo, hi in (("deploy_logs_days", 1, 3650), ("deploys_keep", 20, 100000)):
        val = ret.get(k)
        if isinstance(val, int) and not isinstance(val, bool) and lo <= val <= hi:
            OPTS[k] = val


def prune():
    """오래된 기록을 정리한다(하루에 한 번). 배포 로그는 날짜로, 배포 기록은 개수로."""
    _, fresh = c.cache_get("prune", 86400)
    if fresh:
        return
    c.cache_put("prune", c.now())
    cut = time.time() - OPTS["deploy_logs_days"] * 86400
    for folder in (f"{c.STATE}/deploy-logs", PRIVATE):
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for fn in names:
            p = os.path.join(folder, fn)
            try:
                if fn.endswith(".log") and os.lstat(p).st_mtime < cut:
                    os.unlink(p)
            except OSError:
                pass
    with c.Lock("deploys"):
        p = f"{c.STATE}/deploys.jsonl"
        try:
            with open(p, encoding="utf-8") as f:
                lines = f.readlines()
        except OSError:
            return
        if len(lines) > OPTS["deploys_keep"]:
            tmp = p + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.writelines(lines[-OPTS["deploys_keep"]:])
            os.replace(tmp, p)


def manual(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="run.py deploy")
    ap.add_argument("--stack", required=True)
    ap.add_argument("--commit")
    ap.add_argument("--force", action="store_true", required=True,
                    help="서명·이력·CI 확인 없이 배포한다(root 가 서버에서 직접 판단)")
    ap.add_argument("--pause", action="store_true",
                    help="배포한 뒤 이 스택을 일시정지한다(옛 커밋으로 되돌릴 때: 그러지 않으면 다음 주기에 마지막 커밋이 다시 올라간다)")
    a = ap.parse_args(argv)
    cfg = c.load_config()
    load_opts(cfg)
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
    # 그 스택이 지금 배포 중이면 끝나기를 기다린다. 하나씩 배포하는 서버(기본)에서는 전처럼 다른 스택의
    # 배포도 기다린다. 함께 돌리는 서버에서는 그 스택만 기다린다(나누는 프로세스가 전체 잠금을 오래 잡고 있다).
    with contextlib.ExitStack() as locks:
        if OPTS["parallel"] <= 1:
            locks.enter_context(c.Lock("deploy"))
        locks.enter_context(stack_lock(a.stack))
        d = c.read_json(dstate_path(a.stack), {}) or {}
        d.pop("running", None)
        old = current_deployed(st, d)
        if old:
            rc, _, _ = v.git(repo_dir, "cat-file", "-e", f"{old}^{{commit}}")
            old = old if rc == 0 else None
        d["attempt"] = tip
        if a.pause:
            set_paused(a.stack, "서버 명령", f"되돌림 {tip[:7]}")
            c.emit("stack_paused", "warning", f"{a.stack} 배포 일시정지", f"서버에서 {tip[:7]} 배포본으로 되돌리고 일시정지했습니다.", stack=a.stack)
        rec = execute(a.stack, st, d, s, tip, old, manual=True)
    print(f"{rec['result']}: {rec['id']}  (기록 {c.STATE}/deploy-logs/{rec['id']}.log)")
    return 0 if rec["result"] == "succeeded" else 1


TEARDOWN_KEEP = ("/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/opt", "/proc", "/root", "/run", "/sbin",
                 "/srv", "/sys", "/tmp", "/usr", "/var")


def own_containers(name, dd):
    """이 스택이 올린 컨테이너. 반환: ([id], {compose 프로젝트 이름}). docker 에 묻지 못하면 RuntimeError.

    프로젝트 이름만으로 고르지 않는다. 검사한 설정으로 올렸거나(정해진 절차) 배포 폴더에서 올린(서버 스크립트)
    것만 이 스택의 것이다. 이름이 같은 남의 컨테이너를 건드리지 않는다.
    """
    fmt = "\t".join('{{.Label "%s"}}' % k for k in (PRUNE_LABEL, PRUNE_LABEL + ".config_files", PRUNE_LABEL + ".working_dir"))
    rc, out, err = c.run(["docker", "ps", "-a", "--format", "{{.ID}}\t" + fmt], cwd="/", env=compose_env(), timeout=60)
    if rc != 0:
        raise RuntimeError(f"docker ps 실패: {last_line(err)}")
    mine, real = checked_path(name), os.path.realpath(dd) if dd else None
    ids, projects = [], set()
    for line in out.splitlines():
        cid, project, files, wd = (line.split("\t") + ["", "", ""])[:4]
        if cid and (mine in files.split(",") or (real and wd and os.path.realpath(wd) == real)):
            ids.append(cid)
            if PROJECT_RE.match(project):
                projects.add(project)
    return ids, projects


def take_down(name, dd):
    """이 스택의 컨테이너와 그 프로젝트의 네트워크를 내린다. 이름 붙은 볼륨은 지우지 않는다. 반환: 내린 컨테이너 수.

    compose 파일을 다시 읽지 않는다(배포 폴더의 파일은 검사 뒤에 바뀌었을 수 있다). docker 에 직접 시킨다.
    """
    ids, projects = own_containers(name, dd)
    if ids:
        c.run(["docker", "stop", "-t", "30", *ids], cwd="/", env=compose_env(), timeout=60 + 35 * len(ids))
        rc, _, err = c.run(["docker", "rm", "-f", *ids], cwd="/", env=compose_env(), timeout=120)
        left = own_containers(name, dd)[0]
        if left:
            raise RuntimeError(f"컨테이너 {len(left)}개를 지우지 못함: {last_line(err) or 'docker rm 실패'}")
    for project in sorted(projects):
        rc, out, _ = c.run(["docker", "network", "ls", "-q", "--filter", f"label={PRUNE_LABEL}={project}"],
                           cwd="/", env=compose_env(), timeout=60)
        for net in out.split() if rc == 0 else []:      # 다른 컨테이너가 붙어 있는 네트워크는 docker 가 지우지 않는다
            c.run(["docker", "network", "rm", net], cwd="/", env=compose_env(), timeout=60)
    return len(ids)


def wipe_problem(name, dd, others):
    """배포 폴더를 통째로 지워도 되는가. 반환: 안 되는 이유 또는 None. others: 다른 스택의 배포 폴더 {이름: 경로}"""
    if not isinstance(dd, str) or not dd.startswith("/") or ".." in dd.split("/"):
        return "배포 폴더를 알 수 없음"
    dd = os.path.normpath(dd)
    if dd in TEARDOWN_KEEP or dd.count("/") < 2:
        return f"{dd} 는 지우지 않음 (시스템 폴더이거나 너무 위의 폴더)"
    try:
        mode = os.lstat(dd).st_mode
    except FileNotFoundError:
        return None
    except OSError as e:
        return f"배포 폴더를 볼 수 없음: {e.strerror}"
    if not stat.S_ISDIR(mode):
        return "배포 폴더가 링크이거나 폴더가 아님"
    if os.path.ismount(dd):
        return "배포 폴더에 다른 파일 시스템이 물려 있음"
    real = os.path.realpath(dd)
    inside = lambda a, b: a == b or a.startswith(b.rstrip("/") + "/")    # noqa: E731
    for other, path in sorted(others.items()):
        op = os.path.realpath(path) if isinstance(path, str) and path.startswith("/") else None
        if other != name and op and (inside(op, real) or inside(real, op)):
            return f"배포 폴더가 {other} 스택의 폴더와 겹침"
    for own in (c.VAR, c.ETC, c.STATE):
        op = os.path.realpath(own)
        if inside(op, real) or inside(real, op):
            return f"배포 폴더가 signet 의 폴더({own})와 겹침"
    return None


def forget_stack(name):
    """모두 지운 스택에 대해 남겨 둔 것을 정리한다: 배포 상태, 서명 판정, 검사한 설정과 .env 사본, 받아 둔 커밋, 한 번짜리 요청."""
    for p in (dstate_path(name), f"{c.STATE}/stacks/{name}.json", checked_path(name), checked_env_path(name),
              f"{HOME}/{name}.run.sh", f"{c.PUB}/{name}.tip", f"{c.PENDING}/{name}.json", f"{c.PENDING}/{name}.bundle",
              c.approval_path(name), history_path(name), f"{c.STATE}/deploy/{name}.paused",
              f"{c.STATE}/deploy/{name}.rollback", f"{c.STATE}/deploy/{name}.retry"):
        c.discard(p)
    shutil.rmtree(f"{STAGE}/{name}", ignore_errors=True)
    rc, out, _ = c.run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}", f"signet-rollback/{name.lower()}"],
                       cwd="/", env=compose_env(), timeout=60)
    for tag in out.split() if rc == 0 else []:          # 되돌리기에 쓰려고 보관해 둔 이미지의 태그
        c.run(["docker", "rmi", tag], cwd="/", env=compose_env(), timeout=60)


def teardown(name, req, cfg_all):
    """제외하면서 맡긴 정리를 한다. 반환: 이벤트에 적을 문장. 못 하면 RuntimeError."""
    cleanup, dd = req.get("cleanup"), req.get("deploy_dir")
    if cleanup not in ("containers", "all"):
        raise RuntimeError("무엇을 정리할지 알 수 없는 요청")
    known = (cfg_all["stacks"].get(name) or {}).get("deploy_dir")
    if known is not None and (not isinstance(dd, str) or known.rstrip("/") != dd.rstrip("/")):
        # 요청 파일에 적힌 폴더가 설정의 것과 다르다. 그것을 믿고 지우지 않는다
        raise RuntimeError("요청에 적힌 배포 폴더가 설정과 다름")
    n = take_down(name, dd)
    done = f"컨테이너 {n}개를 내렸습니다." if n else "돌고 있던 컨테이너는 없었습니다."
    if cleanup == "containers":
        d = c.read_json(dstate_path(name), {}) or {}
        if d.get("deployed_commit"):        # 되살리면 같은 배포본으로 컨테이너를 다시 올린다(tick)
            d["down"] = True
            d.pop("attempt", None)
            d.pop("waiting", None)
            c.write_json(dstate_path(name), d)
        return done + " 배포 폴더는 그대로입니다."
    others = {k: st.get("deploy_dir") for k, st in cfg_all["stacks"].items()}
    why = wipe_problem(name, dd, others)
    if why:
        raise RuntimeError(f"{done} 배포 폴더는 지우지 않았습니다: {why}")
    try:
        if os.path.lexists(dd):
            shutil.rmtree(os.path.normpath(dd))
    except OSError as e:
        raise RuntimeError(f"{done} 배포 폴더를 다 지우지 못했습니다: {e.strerror or e}") from None
    forget_stack(name)
    c.write_json(f"{c.STATE}/deploy/{name}.gone", {"at": c.now()}, 0o640)
    return done + f" 배포 폴더 {os.path.normpath(dd)} 를 지웠습니다."


def teardowns(cfg):
    """제외한 스택의 정리 요청(<이름>.teardown)을 처리한다. 스택마다 한 번만 한다.

    실패해도 요청은 정리하고 이벤트로 알린다. 남겨 두면 주기마다 반복하다가, 나중에 사정이 바뀌었을 때
    (같은 이름으로 다시 추가 등) 뜻하지 않은 것을 지운다. 다시 하려면 서버에서 signet remove-stack 을 쓴다.
    """
    folder = f"{c.STATE}/deploy"
    for fn in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        name = fn[:-len(".teardown")] if fn.endswith(".teardown") else None
        if name is None:
            continue
        path = f"{folder}/{fn}"
        if not c.NAME_RE.match(name) or name in cfg["stacks"]:      # 그 사이에 같은 이름으로 되살렸다: 건드리지 않는다
            c.discard(path)
            continue
        try:
            with stack_lock(name, wait=False):
                req = c.read_json(path, {})
                req = req if isinstance(req, dict) else {}
                c.discard(path)
                who = req.get("account") if isinstance(req.get("account"), str) else None
                repo = req.get("repo") if isinstance(req.get("repo"), str) else None
                try:
                    text = teardown(name, req, c.load_config(include_removed=True))
                except Exception as e:
                    print(f"[{name}] 정리 실패: {type(e).__name__}: {e}", file=sys.stderr)
                    c.emit("stack_cleanup_failed", "critical", f"{name} 스택 정리 실패",
                           f"{str(e)[:300]} 서버에서 확인한 뒤 signet remove-stack 으로 다시 할 수 있습니다.",
                           stack=name, repo=repo, account=who)
                else:
                    c.emit("stack_cleaned", "warning", f"{name} 스택 정리", text, stack=name, repo=repo, account=who,
                           cleanup=req.get("cleanup"))
        except BlockingIOError:
            pass                        # 손으로 배포하는 중이다. 다음 주기에 한다


def stack_lock(name, wait=True):
    """한 스택의 배포는 한 번에 하나만 돈다(주기마다 도는 것, 손으로 돌리는 것 모두 이 잠금을 잡는다)."""
    return c.Lock(f"deploy-{name}", wait=wait)


def run_stack(name, st, cfg):
    """한 스택을 한 번 살핀다. 반환: 종료 코드(0 정상, 1 예외).

    그 스택을 남이 잡고 있으면(손으로 돌리는 배포 등) 건드리지 않고 지나간다. tick 은 '배포 중' 표시가
    남아 있으면 도중에 꺼진 것으로 보고 실패로 적는데, 잠금을 잡은 뒤에만 그렇게 봐야 맞다.
    """
    try:
        with stack_lock(name, wait=False):
            tick(name, st, cfg)
    except BlockingIOError:
        pass
    except Exception as e:
        print(f"[{name}] {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


def spawn(name, st, cfg, inherited=()):
    """스택 하나를 맡을 작업 프로세스를 띄운다. 반환: 그 프로세스 번호.

    작업 프로세스는 이 프로세스를 그대로 본뜬 것(fork)이라 설정과 OPTS 를 그대로 본다. 물려받은 전체 잠금의
    파일은 닫는다 — 전체 잠금은 나누는 프로세스만 잡는다.
    """
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid:
        return pid
    code = 1
    try:
        for fd in inherited:
            try:
                os.close(fd)
            except OSError:
                pass
        code = run_stack(name, st, cfg)
    finally:                # 어떤 경우에도 부모의 나머지 코드(다른 스택, 테스트)를 이어 돌지 않는다
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(code)


def prune_flag():
    return f"{STAGE}/.prune-images"


def want_prune():
    """함께 배포하는 서버: 배포가 끝나면 이름 없는 이미지를 정리해야 한다는 표시를 남긴다(prune_images 가 본다)."""
    try:
        os.close(os.open(prune_flag(), os.O_WRONLY | os.O_CREAT, 0o600))
    except OSError:
        pass


def prune_images(cfg):
    """표시가 있으면 이름 없는 이미지를 한 번 정리한다. 반환: 정리했는지.

    도는 배포가 하나도 없을 때만 한다. 스택마다 잠금을 기다리지 않고 잡아 보고, 하나라도 잡혀 있으면
    (손으로 돌리는 배포 등) 표시를 남겨 둔 채 다음 주기로 미룬다. 정리하는 동안에는 잠금을 잡고 있어서
    그 사이에 새 배포가 시작되지 않는다.
    """
    if not os.path.exists(prune_flag()):
        return False
    with contextlib.ExitStack() as locks:
        try:
            for name in cfg["stacks"]:
                locks.enter_context(stack_lock(name, wait=False))
        except BlockingIOError:
            return False
        try:
            os.unlink(prune_flag())
        except OSError:
            pass
        rc, _, err = c.run(["docker", "image", "prune", "-f", "--filter", f"label={PRUNE_LABEL}"],
                           env=compose_env(), timeout=600)
        if rc != 0:
            print(f"이미지 정리: {err.strip()[:300]}", file=sys.stderr)
    return True


def dispatch(cfg, inherited=()):
    """스택마다 작업 프로세스를 띄워 OPTS["parallel"] 개까지 함께 돌린다. 반환: 종료 코드.

    할 일이 없는 스택의 작업 프로세스는 바로 끝나므로, 배포가 없을 때는 한 바퀴 돌고 곧 물러난다(전과 같다).
    배포가 도는 동안에는 물러나지 않고 ROUND_SEC 마다 설정을 다시 읽어, 돌고 있지 않은 스택을 다시 살핀다.
    그래서 한 스택의 긴 배포가 다른 스택의 새 커밋을 기다리게 하지 않는다. 이 프로세스가 끝없이 살아 있지
    않도록 SPAWN_WINDOW 가 지나면 새 일을 시작하지 않는다.
    """
    rc = 0
    started = round_at = time.monotonic()
    stacks = dict(cfg["stacks"])
    queue = list(stacks)
    workers = {}            # 프로세스 번호 → 스택 이름
    while True:
        while True:         # 끝난 작업 프로세스을 거둔다
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid == 0:
                break
            if workers.pop(pid, None) is not None and status != 0:
                rc = 1
        while queue and len(workers) < OPTS["parallel"]:
            name = queue.pop(0)
            if name in workers.values() or name not in stacks:
                continue
            try:
                workers[spawn(name, stacks[name], cfg, inherited)] = name
            except OSError as e:        # 프로세스를 더 만들 수 없다. 이 스택은 다음 주기에 본다
                rc = 1
                print(f"[{name}] 작업 프로세스를 띄우지 못함: {e}", file=sys.stderr)
        if not workers and not queue:
            try:
                prune_images(cfg)
            except Exception as e:      # 정리를 못 해도 배포 결과는 그대로다
                print(f"이미지 정리: {type(e).__name__}: {e}", file=sys.stderr)
            return rc
        now = time.monotonic()
        if not queue and now - round_at >= ROUND_SEC and now - started < SPAWN_WINDOW:
            round_at = now
            try:
                cfg = c.load_config()
                load_opts(cfg)
                stacks = dict(cfg["stacks"])
            except Exception as e:      # 고치는 중인 설정일 수 있다. 읽어 둔 설정으로 이어 간다
                print(f"설정 다시 읽기: {type(e).__name__}: {e}", file=sys.stderr)
            queue = [n for n in stacks if n not in workers.values()]
        time.sleep(0.2)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        return manual(argv)
    cfg = c.load_config()
    os.makedirs(f"{c.STATE}/deploy", mode=0o2750, exist_ok=True)
    os.makedirs(STAGE, mode=0o755, exist_ok=True)
    rc = 0
    load_opts(cfg)
    with c.Lock("deploy") as lock:
        try:
            prune()
        except Exception as e:
            print(f"기록 정리: {type(e).__name__}: {e}", file=sys.stderr)
        try:
            teardowns(cfg)
        except Exception as e:
            print(f"제외한 스택 정리: {type(e).__name__}: {e}", file=sys.stderr)
        if OPTS["parallel"] > 1:
            return dispatch(cfg, (lock.fd,))
        for name, st in cfg["stacks"].items():
            rc |= run_stack(name, st, cfg)
    return rc


if __name__ == "__main__":
    sys.exit(main())
