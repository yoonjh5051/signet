"""스택 추가·제외: API 서버가 계정을 확인하고 넘긴 요청을 root 가 다시 검사해 반영한다.

등록(enroll) 프로세스가 부른다. 요청은 신뢰하지 않는다 — 여기서 정한 범위 밖은 전부 거부한다.

  - 저장소 소유자는 gh-token 의 소유자와 같아야 한다(남의 저장소는 추가할 수 없다)
  - 배포 폴더는 [remote_stacks] deploy_root 아래 <스택 이름> 으로 서버가 정한다.
    첫 배포는 그 폴더가 없거나 비어 있을 때만 된다(deploy 프로세스가 확인)
  - 배포 절차는 정해진 것(template)만 고른다. 명령을 받지 않는다
  - 로그인한 세션의 요청만 받는다. OTP 는 켠 계정에만 묻는다(API 서버가 확인한다)
  - 제외는 원격으로 추가한 스택만. 서버 설정에 적은 스택은 서버에서 뺀다
    ([remote_stacks] manage_all = true 를 적은 서버는 전부)

제외는 설정에서 빼서 감시·배포를 멈춘다. 요청이 고르면(cleanup) 컨테이너를 내리거나 배포 폴더까지 지운다.
그 일은 docker 와 배포 폴더를 다루는 배포 프로세스가 한다(여기서는 맡기는 요청 파일만 남긴다). GitHub 저장소는 그대로다.

추가와 제외는 이 PC 의 서명 키로 서명한 승인이 있어야 한다(0.16, enroll.check_approval). API 서버가 뚫려도
서비스를 올리거나 내리지 못하게 하려는 것이다.
"""
import os
import re

from . import common as c

MAX_REMOTE = 16
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")
REPO_RE = re.compile(r"^([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})\Z")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}\Z")
TEMPLATES = ("compose",)
CLEANUPS = ("none", "containers", "all")       # 제외하면서 정리할 것: 없음, 컨테이너, 컨테이너와 배포 폴더
# 스택마다 남겨 두는 한 번짜리 요청. 제외한 뒤에 남으면 같은 이름으로 되살릴 때 옛 요청이 실행된다
ONE_SHOT = (".rollback", ".retry", ".approval.json", ".history")
IP_RE = re.compile(r"^[0-9A-Fa-f:.]{2,45}\Z")


class Rejected(ValueError):
    pass


def _ip(req):
    return req["ip"] if isinstance(req.get("ip"), str) and IP_RE.match(req["ip"]) else "?"


def _who(req):
    """요청한 계정. 이벤트에 싣는다. API 서버가 적어 넘긴 값이다."""
    from . import accounts
    w = req.get("account")
    return w if isinstance(w, str) and accounts.NAME_RE.match(w) else None


def _by(req):
    """알림 문장의 주어. 요청한 주소는 이벤트의 ip 칸에만 싣는다."""
    return c.actor(_who(req))


def ensure_watch_key(repo):
    """저장소의 읽기 전용 배포 키. 없으면 만든다. 반환: 공개 키 한 줄"""
    key = f"{c.ETC}/watch/{c.repo_key(repo)}_ed25519"
    if not os.path.exists(key):
        rc, _, err = c.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "signet-watch",
                            "-f", key], env={"PATH": c.GIT_ENV["PATH"]}, timeout=20)
        if rc != 0:
            raise Rejected("배포 키를 만들지 못했습니다.")
        import pwd
        try:
            u = pwd.getpwnam("signet")
            os.chown(key, u.pw_uid, u.pw_gid)
            os.chown(key + ".pub", u.pw_uid, u.pw_gid)
        except KeyError:
            pass
        os.chmod(key, 0o600)
    with open(key + ".pub", encoding="ascii") as f:
        return " ".join(f.read().split()[:2])


def add_target(req):
    """추가 승인이 가리키는 대상. 앱이 같은 글자에 서명한다(명세 6.3)."""
    name, repo, branch = req.get("name"), req.get("repo"), req.get("branch") or "main"
    if not all(isinstance(x, str) for x in (name, repo, branch)):
        raise Rejected("요청 형식이 올바르지 않습니다.")
    return f"{name}:{repo}:{branch}"


def remove_target(req):
    """제외 승인이 가리키는 대상. 무엇을 정리할지도 서명에 들어간다: API 서버가 '그대로 두기'를 '지우기'로 바꾸지 못한다(명세 6.4)."""
    name, cleanup = req.get("name"), req.get("cleanup") or "none"
    if not isinstance(name, str) or cleanup not in CLEANUPS:
        raise Rejected("요청 형식이 올바르지 않습니다.")
    return f"{name}:{cleanup}"


def gone_path(name):
    """배포 프로세스가 그 스택의 컨테이너·폴더·기록을 모두 지웠다는 표시."""
    return f"{c.STATE}/deploy/{name}.gone"


def teardown_path(name):
    return f"{c.STATE}/deploy/{name}.teardown"


def request_cleanup(name, st, cleanup, by, account=None):
    """제외한 스택의 한 번짜리 요청을 정리하고, 고른 정리를 배포 프로세스에 맡긴다.

    배포 폴더와 프로젝트는 지금 설정에서 읽어 적어 둔다. 서버 명령으로 뺀 스택은 설정에서 사라져서,
    배포 프로세스가 나중에 찾을 수 없다.
    """
    os.makedirs(f"{c.STATE}/deploy", mode=0o2750, exist_ok=True)
    for ext in ONE_SHOT:
        c.discard(f"{c.STATE}/deploy/{name}{ext}")
    if cleanup != "none":
        c.write_json(teardown_path(name), {"cleanup": cleanup, "deploy_dir": st.get("deploy_dir"), "repo": st.get("repo"),
                                           "by": by, "account": account, "at": c.now()}, 0o640)


def cleanup_words(cleanup):
    return {"none": "폴더와 컨테이너는 그대로입니다.", "containers": "컨테이너를 내립니다. 폴더는 그대로입니다.",
            "all": "컨테이너를 내리고 배포 폴더를 지웁니다."}[cleanup]


def forget_gone():
    """모두 지운 스택(.gone)의 정의와 제외 표시를 정리한다. 남길 폴더도 컨테이너도 없으니 그 이름을 묶어 둘 이유가 없다.

    앱에서 추가한 스택만이다. 서버 설정에 적은 스택은 제외 표시를 지우면 되살아나므로 그대로 둔다.
    """
    folder = f"{c.STATE}/deploy"
    for fn in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        name = fn[:-len(".gone")] if fn.endswith(".gone") else None
        if not (name and c.NAME_RE.match(name)):
            continue
        if not os.path.exists(f"{c.STACKS_D}/{name}.removed"):       # 그 뒤에 같은 이름으로 다시 추가했다
            c.discard(f"{folder}/{fn}")
        elif os.path.exists(f"{c.STACKS_D}/{name}.json") and not os.path.exists(teardown_path(name)):
            c.discard(f"{c.STACKS_D}/{name}.json")
            c.discard(f"{c.STACKS_D}/{name}.removed")
            c.discard(c.app_allow_path(name))
            c.discard(f"{folder}/{fn}")


def clear_removed(name):
    """설정에 없는 스택의 제외 표시를 지운다. 남아 있으면 같은 이름으로 새로 추가한 스택이 아무 알림 없이 빠진다."""
    try:
        os.unlink(f"{c.STACKS_D}/{name}.removed")
    except FileNotFoundError:
        pass


def add(req):
    name, repo, branch = req.get("name"), req.get("repo"), req.get("branch") or "main"
    template = req.get("template") or "compose"
    if not (isinstance(name, str) and NAME_RE.match(name)):
        raise Rejected("스택 이름 형식이 올바르지 않습니다.")
    m = REPO_RE.match(repo) if isinstance(repo, str) else None
    if not m or repo.endswith(".git") or ".." in repo:
        raise Rejected("저장소 형식이 올바르지 않습니다.")
    if not (isinstance(branch, str) and BRANCH_RE.match(branch)) or ".." in branch:
        raise Rejected("브랜치 형식이 올바르지 않습니다.")
    if template not in TEMPLATES:
        raise Rejected("알 수 없는 배포 절차입니다.")

    forget_gone()                      # 모두 지운 스택의 이름은 새 스택이 쓸 수 있다
    cfg = c.load_config(include_removed=True)
    root = (cfg.get("remote_stacks") or {}).get("deploy_root")
    if not (isinstance(root, str) and root.startswith("/") and ".." not in root.split("/")):
        raise Rejected("이 서버는 원격 스택 추가가 꺼져 있습니다.")
    allowed = c.owners(cfg)          # gh-token 의 소유자와 [remote_stacks] owners
    if not allowed:
        raise Rejected("GitHub 토큰이 없거나 아직 조회하지 못해서 저장소 소유자를 확인할 수 없습니다.")
    owner = next((o for o in allowed if o.lower() == m.group(1).lower()), None)
    if not owner:
        raise Rejected(f"{m.group(1)} 소유자의 저장소는 추가할 수 없습니다. 허용된 소유자는 {', '.join(allowed)}입니다.")
    repo = f"{owner}/{m.group(2)}"

    stacks = cfg["stacks"]
    cur = stacks.get(name)
    if cur and not cur.get("removed"):
        raise Rejected(f"{name} 스택이 이미 있습니다.")
    if cur and (cur["repo"].lower() != repo.lower() or cur["branch"] != branch):
        # 폴더와 컨테이너가 남아 있어서 다른 저장소가 그 이름을 이어 쓰지 못한다
        raise Rejected(f"{name} 이름은 제외한 스택({cur['repo']}의 {cur['branch']} 브랜치)이 쓰던 것입니다. 다른 이름으로 추가하세요.")
    for n, st in stacks.items():
        if st["repo"].lower() == repo.lower() and st["branch"] == branch and not st.get("removed"):
            raise Rejected(f"같은 저장소와 브랜치가 {n} 스택으로 이미 등록돼 있습니다.")
    cap = c.limits()["remote_stacks"]           # 제외한 스택은 세지 않는다. 되살릴 때도 자리가 있어야 한다
    if not (cur and not cur.get("managed")) and \
            sum(1 for st in stacks.values() if st.get("managed") and not st.get("removed")) >= cap:
        raise Rejected(f"원격으로 추가한 스택이 이미 {cap}개라서 더 추가할 수 없습니다.")
    if cur and os.path.exists(teardown_path(name)):
        raise Rejected(f"{name} 스택은 제외한 뒤의 정리가 아직 끝나지 않았습니다. 잠시 뒤에 다시 추가하세요.")
    if cur:
        os.unlink(f"{c.STACKS_D}/{name}.removed")      # 제외했던 것을 되살린다
        c.emit("stack_added", "critical", f"{name} 스택 복구",
               f"{_by(req)} {repo}의 {branch} 브랜치를 다시 추가했습니다.", stack=name, repo=repo, ip=_ip(req), account=_who(req))
        return
    dd = f"{root.rstrip('/')}/{name}"
    for n, st in stacks.items():
        if (st.get("deploy_dir") or "").rstrip("/") == dd:
            raise Rejected(f"배포 폴더가 {n} 스택과 겹칩니다.")

    pub = ensure_watch_key(repo)
    os.makedirs(c.STACKS_D, mode=0o755, exist_ok=True)
    st = {"repo": repo, "branch": branch, "deploy_dir": dd, "mode": "enforce",
          "template": template, "added_at": c.now(), "added_from": _ip(req)}
    clear_removed(name)
    c.discard(c.app_allow_path(name))          # 새 스택은 허용한 것 없이 시작한다
    c.write_json(f"{c.STACKS_D}/{name}.json", st, 0o644)
    c.emit("stack_added", "critical", f"{name} 스택 추가",
           f"{_by(req)} {repo}의 {branch} 브랜치를 추가했습니다.", stack=name, repo=repo, ip=_ip(req),
           deploy_key=pub, account=_who(req))


def remove(req):
    name, cleanup = req.get("name"), req.get("cleanup") or "none"
    if not (isinstance(name, str) and c.NAME_RE.match(name)):
        raise Rejected("스택 이름 형식이 올바르지 않습니다.")
    if cleanup not in CLEANUPS:
        raise Rejected("무엇을 정리할지 알 수 없는 요청입니다.")
    cfg = c.load_config()
    st = cfg["stacks"].get(name)
    if not st:
        raise Rejected(f"{name} 스택이 없습니다.")
    if not st.get("managed") and (cfg.get("remote_stacks") or {}).get("manage_all") is not True:
        raise Rejected(f"{name} 스택은 서버 설정에 적혀 있어서 서버에서만 뺄 수 있습니다.")
    os.makedirs(c.STACKS_D, mode=0o755, exist_ok=True)
    fd = os.open(f"{c.STACKS_D}/{name}.removed", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"{c.now()} {_ip(req)}\n")
    request_cleanup(name, st, cleanup, _who(req) or "?", _who(req))
    c.emit("stack_removed", "critical", f"{name} 스택 제외",
           f"{_by(req)} 자동 배포에서 뺐습니다. {cleanup_words(cleanup)}", stack=name,
           repo=st["repo"], ip=_ip(req), account=_who(req), cleanup=cleanup)


def _clean(text, n=200):
    return "".join(ch for ch in str(text or "") if ch.isprintable())[:n].strip()


def pause(req, by=None):
    """배포를 멈춘다. 감시와 서명 판정은 계속 돈다. by: 서버에서 명령으로 했을 때의 표시"""
    name = req.get("name")
    if not (isinstance(name, str) and c.NAME_RE.match(name)) or name not in c.load_config()["stacks"]:
        raise Rejected(f"{str(name)[:40]} 스택이 없습니다.")
    reason = _clean(req.get("reason"))
    who = by or _who(req) or "?"
    os.makedirs(f"{c.STATE}/deploy", mode=0o2750, exist_ok=True)
    c.write_json(f"{c.STATE}/deploy/{name}.paused", {"by": who, "at": c.now(), "reason": reason})
    c.emit("stack_paused", "warning", f"{name} 배포 일시정지",
           f"{c.actor(by) if by else _by(req)} 일시정지했습니다." + (f" 사유: {reason}" if reason else ""), stack=name, account=_who(req),
           ip=None if by else _ip(req))


def resume(req, by=None):
    name = req.get("name")
    if not (isinstance(name, str) and c.NAME_RE.match(name)) or name not in c.load_config()["stacks"]:
        raise Rejected(f"{str(name)[:40]} 스택이 없습니다.")
    try:
        os.unlink(f"{c.STATE}/deploy/{name}.paused")
    except FileNotFoundError:
        raise Rejected(f"{name} 스택은 일시정지 상태가 아닙니다.") from None
    c.emit("stack_resumed", "warning", f"{name} 배포 재개",
           f"{c.actor(by) if by else _by(req)} 재개했습니다.", stack=name, account=_who(req),
           ip=None if by else _ip(req))


def approve(req, by=None):
    """기다리는 배포를 승인하거나 거부한다. 승인만으로는 배포되지 않는다(그 커밋은 서명·이력·CI 를 이미 지난 것이다).

    req: {"name", "commit"(없으면 지금의 마지막 커밋), "decision": "approve"|"reject", "account", "via"}
    by: 서버에서 명령으로 했을 때의 표시(이때는 계정을 보지 않는다)
    """
    from . import accounts
    name, decision = req.get("name"), req.get("decision")
    st = c.load_config()["stacks"].get(name) if isinstance(name, str) and c.NAME_RE.match(name) else None
    if not st:
        raise Rejected(f"{str(name)[:40]} 스택이 없습니다.")
    if not c.approval_on(st):
        raise Rejected(f"{name} 스택은 승인을 받지 않습니다.")
    if decision not in ("approve", "reject"):
        raise Rejected("처리할 수 없는 요청입니다.")
    who = by
    if not by:
        who = _who(req)
        rec = accounts.load().get(who) if who else None
        if rec is None or not c.can_approve(st, who, accounts.role_of(rec)):
            raise Rejected(f"{who or '?'} 계정은 {name} 스택의 승인자가 아닙니다.")
    tip = (c.read_json(f"{c.STATE}/stacks/{name}.json", {}) or {}).get("tip")
    commit = req.get("commit") or tip
    if not (isinstance(commit, str) and c.SHA_RE.match(commit)) or commit != tip:
        raise Rejected("이미 지나간 커밋이라 승인할 수 없습니다.")        # 승인은 지금의 마지막 커밋 하나에 대한 것이다
    os.makedirs(f"{c.STATE}/deploy", mode=0o2750, exist_ok=True)
    c.write_json(c.approval_path(name), {"commit": commit, "decision": decision, "by": who,
                                         "via": "server" if by else (req.get("via") or "session"), "at": c.now()})
    if decision == "approve":
        c.emit("deploy_approved", "info", f"{name} 배포 승인", f"{c.actor(by) if by else _by(req)} {commit[:7]} 배포를 승인했습니다.", stack=name,
               commit=commit, account=_who(req))
    else:
        c.emit("deploy_approval_declined", "warning", f"{name} 승인 거부", f"{c.actor(by) if by else _by(req)} {commit[:7]} 배포를 거부했습니다.",
               stack=name, commit=commit, account=_who(req))


def rollback(req, by=None):
    """이전 배포본으로 되돌려 달라는 요청을 적어 둔다. 조건 확인과 실행은 배포 프로세스가 한다."""
    name, commit = req.get("name"), req.get("commit")
    cfg = c.load_config()
    if not (isinstance(name, str) and c.NAME_RE.match(name)) or name not in cfg["stacks"]:
        raise Rejected(f"{str(name)[:40]} 스택이 없습니다.")
    if not by and not c.rollback_opts(cfg)[0]:
        raise Rejected("이 서버는 원격 되돌리기가 꺼져 있습니다.")
    if c.stack_mode(cfg, cfg["stacks"][name]) != "enforce":
        raise Rejected(f"{name} 스택은 관찰 모드라서 signet이 배포본을 바꾸지 않습니다.")
    if not (isinstance(commit, str) and c.SHA_RE.match(commit)):
        raise Rejected("커밋 형식이 올바르지 않습니다.")
    if commit not in [x["commit"] for x in c.rollback_candidates(name, c.rollback_opts(cfg)[1])]:
        raise Rejected(f"{commit[:7]}은 되돌릴 수 있는 배포본이 아닙니다.")
    os.makedirs(f"{c.STATE}/deploy", mode=0o2750, exist_ok=True)
    c.write_json(f"{c.STATE}/deploy/{name}.rollback", {"commit": commit, "by": by or _who(req) or "?", "account": _who(req),
                                                      "local": bool(by), "at": c.now()})


def redeploy(req):
    """실패하거나 건너뛴 마지막 커밋을 한 번 더 시도하게 한다. 배포 프로세스가 조건을 다시 확인한다."""
    name = req.get("name")
    if not (isinstance(name, str) and c.NAME_RE.match(name)) or name not in c.load_config()["stacks"]:
        raise Rejected(f"{str(name)[:40]} 스택이 없습니다.")
    os.makedirs(f"{c.STATE}/deploy", mode=0o2750, exist_ok=True)
    fd = os.open(f"{c.STATE}/deploy/{name}.retry", os.O_WRONLY | os.O_CREAT, 0o640)
    os.close(fd)
    c.emit("deploy_retry", "info", f"{name} 재배포 요청", f"{_by(req)} 다시 배포를 요청했습니다.", stack=name,
           account=_who(req))


HISTORY_HOURS = 24                      # 이력 이어 받기 승인은 하루 안에 배포 프로세스가 써야 한다


def accept_history(req, approve):
    """강제 푸시로 이력이 바뀌어 거부된 마지막 커밋 하나를 새 기준으로 받기로 한다(명세 6.15).

    approve(target): 요청에 붙은 서명한 승인을 확인하고 서명한 키의 이름을 돌려준다(enroll.check_approval).
    대상은 "<스택>:<커밋>" 이다. 서명 판정과 배포는 배포 프로세스가 다음 주기에 다시 한다.
    """
    import time
    name, commit = req.get("name"), req.get("commit")
    st = c.load_config()["stacks"].get(name) if isinstance(name, str) and c.NAME_RE.match(name) else None
    if not st:
        raise Rejected(f"{str(name)[:40]} 스택이 없습니다.")
    if not (isinstance(commit, str) and c.SHA_RE.match(commit)):
        raise Rejected("커밋 형식이 올바르지 않습니다.")
    tip = (c.read_json(f"{c.STATE}/stacks/{name}.json", {}) or {}).get("tip")
    if commit != tip:
        raise Rejected(f"{commit[:7]}은 지금 마지막 커밋이 아닙니다.")
    who = approve(f"{name}:{commit}")
    allowed = st.get("signers")
    if allowed is not None and who not in allowed:
        raise Rejected(f"{who} 키는 이 스택에 허용되지 않은 서명자입니다.")
    os.makedirs(f"{c.STATE}/deploy", mode=0o2750, exist_ok=True)
    expires = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + HISTORY_HOURS * 3600))
    c.write_json(f"{c.STATE}/deploy/{name}.history", {"commit": commit, "by": who, "account": _who(req),
                                                     "at": c.now(), "expires": expires})
    c.emit("history_accept_requested", "info", f"{name} 이력 이어 받기 요청",
           f"{_by(req)} {commit[:7]}부터 새 이력으로 받기로 했습니다. 서명한 키는 {who}입니다.",
           stack=name, commit=commit, account=_who(req), signer=who)
