"""스택 추가·제외: 창구가 계정을 확인하고 넘긴 요청을 root 가 다시 검사해 반영한다.

등록(enroll) 부품이 부른다. 요청은 신뢰하지 않는다 — 여기서 정한 범위 밖은 전부 거부한다.

  - 저장소 소유자는 gh-token 의 주인과 같아야 한다(남의 저장소는 추가할 수 없다)
  - 배포 폴더는 [remote_stacks] deploy_root 아래 <스택 이름> 으로 서버가 정한다.
    첫 배포는 그 폴더가 없거나 비어 있을 때만 된다(deploy 부품이 확인)
  - 배포 절차는 정해진 것(template)만 고른다. 명령을 받지 않는다
  - 추가·제외는 OTP 확인을 거친 요청만 받는다(재배포 요청은 OTP 없이도 받는다)
  - 제외는 원격으로 추가한 스택만. 서버 설정에 적은 스택은 서버에서 뺀다
    ([remote_stacks] manage_all = true 를 적은 서버는 전부)

제외는 설정에서 빼서 감시·배포를 멈출 뿐이다. 폴더·컨테이너·GitHub 저장소는 그대로다.
"""
import os
import re

from . import common as c

MAX_REMOTE = 16
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
REPO_RE = re.compile(r"^([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
TEMPLATES = ("compose",)
IP_RE = re.compile(r"^[0-9A-Fa-f:.]{2,45}$")


class Rejected(ValueError):
    pass


def _ip(req):
    return req["ip"] if isinstance(req.get("ip"), str) and IP_RE.match(req["ip"]) else "?"


def ensure_watch_key(repo):
    """저장소의 읽기 전용 배포 키. 없으면 만든다. 반환: 공개 키 한 줄"""
    key = f"{c.ETC}/watch/{c.repo_key(repo)}_ed25519"
    if not os.path.exists(key):
        rc, _, err = c.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "signet-watch",
                            "-f", key], env={"PATH": c.GIT_ENV["PATH"]}, timeout=20)
        if rc != 0:
            raise Rejected("배포 키 생성 실패")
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


def need_otp(req):
    if req.get("otp") is not True:
        raise Rejected("OTP 를 확인한 요청만 받음 (계정에 OTP 를 켜야 함: sudo signet set-otp <이름>)")


def add(req):
    need_otp(req)
    name, repo, branch = req.get("name"), req.get("repo"), req.get("branch") or "main"
    template = req.get("template") or "compose"
    if not (isinstance(name, str) and NAME_RE.match(name)):
        raise Rejected("스택 이름 형식 오류")
    m = REPO_RE.match(repo) if isinstance(repo, str) else None
    if not m or repo.endswith(".git") or ".." in repo:
        raise Rejected("저장소 형식 오류")
    if not (isinstance(branch, str) and BRANCH_RE.match(branch)) or ".." in branch:
        raise Rejected("브랜치 형식 오류")
    if template not in TEMPLATES:
        raise Rejected("알 수 없는 배포 절차")

    cfg = c.load_config(include_removed=True)
    root = (cfg.get("remote_stacks") or {}).get("deploy_root")
    if not (isinstance(root, str) and root.startswith("/") and ".." not in root.split("/")):
        raise Rejected("원격 스택 추가가 꺼져 있음 ([remote_stacks] deploy_root 미설정)")
    owner = c.gh_owner()
    if not owner:
        raise Rejected("허용 소유자 확인 불가 (gh-token 없음 또는 미조회)")
    if m.group(1).lower() != owner.lower():
        raise Rejected(f"허용되지 않은 소유자: {m.group(1)} (허용: {owner})")
    repo = f"{owner}/{m.group(2)}"

    stacks = cfg["stacks"]
    cur = stacks.get(name)
    if cur:
        same = cur["repo"].lower() == repo.lower() and cur["branch"] == branch
        if cur.get("removed") and same:
            os.unlink(f"{c.STACKS_D}/{name}.removed")      # 제외했던 것을 되살린다
            c.emit("stack_added", "critical", f"{name} 스택 복구",
                   f"{repo}@{branch} · {_ip(req)}", stack=name, repo=repo, ip=_ip(req))
            return
        raise Rejected(f"이미 있는 스택 이름: {name}")
    for n, st in stacks.items():
        if st["repo"].lower() == repo.lower() and st["branch"] == branch and not st.get("removed"):
            raise Rejected(f"이미 등록된 저장소·브랜치: {n}")
    dd = f"{root.rstrip('/')}/{name}"
    for n, st in stacks.items():
        if (st.get("deploy_dir") or "").rstrip("/") == dd:
            raise Rejected(f"다른 스택의 배포 폴더와 겹침: {n}")
    if sum(1 for st in stacks.values() if st.get("managed")) >= MAX_REMOTE:
        raise Rejected(f"원격 추가 스택이 이미 {MAX_REMOTE}개")

    pub = ensure_watch_key(repo)
    os.makedirs(c.STACKS_D, mode=0o755, exist_ok=True)
    st = {"repo": repo, "branch": branch, "deploy_dir": dd, "mode": "enforce",
          "template": template, "added_at": c.now(), "added_from": _ip(req)}
    c.write_json(f"{c.STACKS_D}/{name}.json", st, 0o644)
    c.emit("stack_added", "critical", f"{name} 스택 추가",
           f"{repo}@{branch} → {dd} · {_ip(req)}", stack=name, repo=repo, ip=_ip(req),
           deploy_key=pub)


def remove(req):
    name = req.get("name")
    if not (isinstance(name, str) and c.NAME_RE.match(name)):
        raise Rejected("스택 이름 형식 오류")
    need_otp(req)
    cfg = c.load_config()
    st = cfg["stacks"].get(name)
    if not st:
        raise Rejected(f"없는 스택: {name}")
    if not st.get("managed") and (cfg.get("remote_stacks") or {}).get("manage_all") is not True:
        raise Rejected(f"서버 설정에 적은 스택은 서버에서만 제외할 수 있음: {name}")
    os.makedirs(c.STACKS_D, mode=0o755, exist_ok=True)
    fd = os.open(f"{c.STACKS_D}/{name}.removed", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"{c.now()} {_ip(req)}\n")
    c.emit("stack_removed", "critical", f"{name} 스택 제외",
           f"{st['repo']}@{st['branch']} 의 자동 배포를 멈췄습니다. 폴더와 컨테이너는 그대로입니다 · {_ip(req)}", stack=name,
           repo=st["repo"], ip=_ip(req))


def redeploy(req):
    """실패하거나 건너뛴 끝 커밋을 한 번 더 시도하게 한다. 배포 부품이 조건을 다시 확인한다."""
    name = req.get("name")
    if not (isinstance(name, str) and c.NAME_RE.match(name)) or name not in c.load_config()["stacks"]:
        raise Rejected(f"없는 스택: {str(name)[:40]}")
    os.makedirs(f"{c.STATE}/deploy", mode=0o2750, exist_ok=True)
    fd = os.open(f"{c.STATE}/deploy/{name}.retry", os.O_WRONLY | os.O_CREAT, 0o640)
    os.close(fd)
    c.emit("deploy_retry", "info", f"{name} 재배포 요청", f"앱에서 다시 배포를 요청했습니다 · {req.get('ip') or '?'}", stack=name)
