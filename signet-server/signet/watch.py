"""감시: 저장소(GitHub, 또는 스택에 적은 host)의 대상 브랜치를 조회하고, 새 커밋을 묶음(bundle)으로 만들어 넘긴다.

권한 없는 signet 계정으로 돈다. 여기서 만든 것은 root 쪽에서 신뢰하지 않는
입력으로 취급한다(서명 확인 전).
"""
import os
import subprocess
import sys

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


def check(name, st, cfg, fetched):
    """스택 하나를 확인하고 새 커밋이 있으면 넘긴다. 반환: 실패한 까닭, 없으면 None."""
    repo, branch = st["repo"], st["branch"]
    env = git_env(cfg, repo)
    url = c.git_url(st)
    mirror = f"{c.MIRROR}/{c.repo_key(repo)}.git"
    ref = f"refs/heads/{branch}"

    rc, out, err = c.run(["git", "ls-remote", url, ref], env=env, timeout=40)
    if rc != 0:
        return f"조회 실패: {err.strip()[:200]}"
    if not out.strip():
        return f"조회 실패: {branch} 브랜치가 저장소에 없음"
    tip = out.split()[0]
    if not c.SHA_RE.match(tip):
        return "조회 실패: 커밋 번호가 아님"

    try:
        with open(f"{c.PUB}/{name}.tip", encoding="ascii") as f:
            processed = f.read().strip()
    except OSError:
        processed = ""
    if tip == processed:
        return None
    if os.path.exists(f"{c.PENDING}/{name}.json"):
        return None  # 앞의 것이 아직 처리되지 않았다

    if not os.path.isdir(mirror):
        c.run(["git", "init", "-q", "--bare", mirror], env=env)
    if (repo, branch) not in fetched:
        # 이 스택의 브랜치만 받는다. 같은 저장소를 쓰는 스택들의 브랜치를 한 번에 받으면, 그중 하나가
        # 저장소에서 지워졌을 때 git 이 전부 실패해 다른 스택의 새 커밋까지 받지 못한다.
        rc, out, err = c.run(["git", "-C", mirror, "fetch", "-q", "--no-tags", "--prune", url, f"+{ref}:{ref}"],
                             env=env, timeout=600)
        if rc != 0:
            return f"가져오기 실패: {err.strip()[:200]}"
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
    rc, out, err = c.run(["git", "-C", mirror, "bundle", "create", "-q", tmp] + spec,
                         env=env, timeout=600)
    if rc != 0:
        return f"묶음 생성 실패: {err.strip()[:200]}"
    os.chmod(tmp, 0o640)
    os.replace(tmp, bundle)
    c.write_json(f"{c.PENDING}/{name}.json",
                 {"stack": name, "tip": tip, "seen_at": c.now()}, 0o640)
    print(f"[{name}] 새 커밋 {tip[:7]} 넘김")
    return None


def main():
    cfg = c.load_config()
    rc_all = 0
    fetched = set()
    for name, st in cfg["stacks"].items():
        try:
            err = check(name, st, cfg, fetched)
        except subprocess.TimeoutExpired as e:
            err = f"시간 초과: {e.timeout:.0f}초 안에 끝나지 않음"
        except Exception as e:  # 한 스택의 실패가 다른 스택을 막지 않게
            err = f"{type(e).__name__}: {e}"
        if err:
            rc_all = 1
            print(f"[{name}] {err}", file=sys.stderr)
    return rc_all


if __name__ == "__main__":
    sys.exit(main())
