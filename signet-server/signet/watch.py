"""감시: 저장소(GitHub, 또는 스택에 적은 host)의 대상 브랜치를 조회하고, 새 커밋을 묶음(bundle)으로 만들어 넘긴다.

권한 없는 signet 계정으로 돈다. 여기서 만든 것은 root 쪽에서 신뢰하지 않는
입력으로 취급한다(서명 확인 전).
"""
import os
import subprocess
import sys
import time

from . import common as c


def git_env(cfg, repo):
    key = f"{c.ETC}/watch/{c.repo_key(repo)}_ed25519"
    env = dict(c.GIT_ENV)
    env["HOME"] = c.VAR
    env["GIT_SSH_COMMAND"] = (
        f"ssh -i {key} -o IdentitiesOnly=yes -o BatchMode=yes "
        f"-o UserKnownHostsFile={c.ETC}/watch/known_hosts -o StrictHostKeyChecking=yes "
        f"-o ConnectTimeout=15")
    return env


WHY = (("Permission denied", "배포 키가 거부됨"),
       ("Repository not found", "저장소가 없거나 배포 키가 등록되지 않음"),
       ("IDENTIFICATION HAS CHANGED", "저장소 서버의 호스트 키가 바뀜"),
       ("Host key verification failed", "저장소 서버의 호스트 키를 확인하지 못함"),
       ("Could not resolve", "저장소 서버의 주소를 찾지 못함"),
       ("timed out", "연결 시간 초과"), ("Connection refused", "연결이 거부됨"))
# 큰 파일이 여럿 든 커밋을 묶을 때 메모리를 정해진 만큼만 쓰게 한다. 큰 파일은 차이를 계산하지 않고 그대로 담는다.
# 정하지 않으면 유닛의 한도(MemoryMax)를 넘겨 감시 전체가 죽는다.
LEAN = ["-c", "core.bigFileThreshold=8m", "-c", "pack.threads=1", "-c", "pack.windowMemory=64m", "-c", "pack.deltaCacheSize=32m"]
STUCK = 600                             # 넘긴 커밋을 검증 프로세스가 이만큼 가져가지 않으면 실패로 본다


def why(err):
    """git 과 ssh 의 오류를 한 줄로. 흔한 것은 이유를 앞에 적는다(이 텍스트가 앱과 웹 화면에 보인다)."""
    text = " ".join(w for w in err.split() if set(w) != {"@"})
    hit = next((ko for mark, ko in WHY if mark in text), None)
    return f"{hit} ({text[:120]})" if hit else text[:180]


def killed(rc):
    return "git 이 도중에 강제로 끝남(메모리 부족일 수 있음)" if rc < 0 or rc > 128 else f"git 이 {rc} 로 끝남"


def check(name, st, cfg, fetched):
    """스택 하나를 확인하고 새 커밋이 있으면 넘긴다. 반환: 실패한 이유, 없으면 None."""
    repo, branch = st["repo"], st["branch"]
    env = git_env(cfg, repo)
    url = c.git_url(st)
    mirror = f"{c.MIRROR}/{c.repo_key(repo)}.git"
    ref = f"refs/heads/{branch}"

    rc, out, err = c.run(["git", "ls-remote", url, ref], env=env, timeout=40)
    if rc != 0:
        return f"조회 실패: {why(err)}"
    # ls-remote 는 뒤가 같은 이름도 준다(refs/heads/a/refs/heads/main). 그런 브랜치를 밀어 넣어 새 커밋을 가리지 못하게 한다
    tip = next((ln.split("\t")[0] for ln in out.splitlines() if ln.split("\t")[1:] == [ref]), None)
    if tip is None:
        return f"조회 실패: {branch} 브랜치가 저장소에 없음"
    if not c.SHA_RE.match(tip):
        return "조회 실패: 커밋 번호가 아님"

    try:
        with open(f"{c.PUB}/{name}.tip", encoding="ascii") as f:
            processed = f.read().strip()
    except OSError:
        processed = ""
    if tip == processed:
        return None
    try:                 # 앞의 것이 아직 처리되지 않았다
        waited = time.time() - os.stat(f"{c.PENDING}/{name}.json").st_mtime
        return "앞서 넘긴 커밋을 검증 프로세스가 가져가지 않음" if waited > STUCK else None
    except FileNotFoundError:
        pass

    if not os.path.isdir(mirror):
        c.run(["git", "init", "-q", "--bare", mirror], env=env)
    if (repo, branch) not in fetched:
        c.clear_stale_git(mirror)
        # 이 스택의 브랜치만 받는다. 같은 저장소를 쓰는 스택들의 브랜치를 한 번에 받으면, 그중 하나가
        # 저장소에서 지워졌을 때 git 이 전부 실패해 다른 스택의 새 커밋까지 받지 못한다.
        rc, out, err = c.run(["git", "-C", mirror, *LEAN, "fetch", "-q", "--no-tags", "--prune", url, f"+{ref}:{ref}"],
                             env=env, timeout=600)
        if rc != 0:
            return f"가져오기 실패: {why(err) or killed(rc)}"
        fetched.add((repo, branch))

    # 지난번에 넘긴 커밋 이후만 묶는다. 이어지지 않으면(강제 push 등) 전체를 묶는다.
    spec = [ref]
    if c.SHA_RE.match(processed):
        rc, _, _ = c.run(["git", "-C", mirror, "merge-base", "--is-ancestor",
                          processed, ref], env=env)
        if rc == 0:
            spec = [f"{processed}..{ref}"]
    bundle = f"{c.PENDING}/{name}.bundle"
    tmp = bundle + ".tmp"
    for left in (tmp, tmp + ".lock"):       # 앞 실행의 git 이 도중에 죽었으면 남는다. 두면 이 스택은 다시 묶지 못한다
        c.discard(left)
    rc, out, err = c.run(["git", "-C", mirror, *LEAN, "bundle", "create", "-q", tmp] + spec,
                         env=env, timeout=600)
    if rc != 0:
        return f"묶음 생성 실패: {why(err) or killed(rc)}"
    os.chmod(tmp, 0o640)
    os.replace(tmp, bundle)
    c.write_json(f"{c.PENDING}/{name}.json",
                 {"stack": name, "tip": tip, "seen_at": c.now()}, 0o640)
    print(f"[{name}] 새 커밋 {tip[:7]} 넘김")
    return None


def last_cut():
    """앞 실행이 보다가 죽은 스택과, 그 스택에서 잇달아 죽은 횟수. 끝까지 돌았으면 (None, 0)."""
    at = c.read_json(c.watch_at(), {}) or {}
    if not isinstance(at, dict) or not isinstance(at.get("stack"), str):
        return None, 0
    n = at.get("times")
    return at["stack"], n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 1


def in_turn(names, cut=None):
    """볼 순서. 앞 실행이 어느 스택을 보다가 죽었으면(유닛의 시간 한도) 그 다음 스택부터 본다.

    항상 처음부터 보면, 오래 걸리는 저장소 하나가 매번 시간을 다 써서 뒤의 스택은 끝내 확인되지 않는다.
    끊긴 스택은 맨 뒤로 가는데, 같은 스택에서 두 번 잇달아 끊겼으면 다음 한 번은 그 스택을 맨 먼저 본다.
    항상 맨 뒤에 두면, 그 스택이 멈춘 것이 아니라 앞의 스택들이 시간을 다 써서 끊긴 것일 때 끝내 확인되지 않는다.
    """
    at, n = cut if cut is not None else last_cut()
    if at not in names:
        return list(names)
    i = names.index(at) + (n % 2)           # 홀수 번째: 그 다음부터(끊긴 스택이 맨 뒤). 짝수 번째: 그 스택부터
    return names[i:] + names[:i]


def main():
    try:
        cfg = c.load_config()
    except Exception as e:
        # 어느 스택도 볼 수 없다. "*" 로 적어 두면 수집 프로세스(root 라서 설정을 읽는다)이 모든 스택의 실패로 알린다
        text = f"{os.path.basename(str(e.filename or ''))}: {e.strerror}" if isinstance(e, OSError) else str(e)
        c.note_failure(c.watch_failures(), "*", f"감시 프로세스가 설정을 읽지 못함: {text}",
                       c.read_json(c.watch_failures(), {}) or {})
        raise
    rc_all = 0
    fetched = set()
    cut = last_cut()
    for name in in_turn(list(cfg["stacks"]), cut):
        st = cfg["stacks"][name]
        try:
            c.write_json(c.watch_at(), {"stack": name, "times": cut[1] + 1 if name == cut[0] else 1})
        except OSError as e:
            print(f"보는 스택을 적지 못함: {e}", file=sys.stderr)
        try:
            err = check(name, st, cfg, fetched)
        except subprocess.TimeoutExpired as e:
            err = f"시간 초과: {e.timeout:.0f}초 안에 끝나지 않음"
        except Exception as e:  # 한 스택의 실패가 다른 스택을 막지 않게
            err = f"{type(e).__name__}: {e}"
        c.note_failure(c.watch_failures(), name, err, cfg["stacks"])     # 스택마다 바로(도중에 끊겨도 남게)
        if err:
            rc_all = 1
            print(f"[{name}] {err}", file=sys.stderr)
    c.discard(c.watch_at())
    try:                                # 끝까지 돌았다는 표시. 오래 없으면 수집 프로세스가 알린다
        c.write_json(c.watch_done(), {"at": c.now()})
    except OSError as e:
        print(f"끝난 시각을 적지 못함: {e}", file=sys.stderr)
    return rc_all


if __name__ == "__main__":
    sys.exit(main())
