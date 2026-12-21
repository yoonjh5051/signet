"""감시: 저장소(GitHub, 또는 스택에 적은 host)의 대상 브랜치를 조회하고, 새 커밋을 묶음(bundle)으로 만들어 넘긴다.

권한 없는 signet 계정으로 돈다. 여기서 만든 것은 root 쪽에서 신뢰하지 않는
입력으로 취급한다(서명 확인 전).
"""
import os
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


def main():
    cfg = c.load_config()
    rc_all = 0
    fetched = set()
    for name, st in cfg["stacks"].items():
        repo, branch = st["repo"], st["branch"]
        env = git_env(cfg, repo)
        url = c.git_url(st)
        mirror = f"{c.MIRROR}/{c.repo_key(repo)}.git"
        ref = f"refs/heads/{branch}"

        rc, out, err = c.run(["git", "ls-remote", url, ref], env=env, timeout=40)
        if rc != 0 or not out.strip():
            print(f"[{name}] 조회 실패: {err.strip()[:200]}", file=sys.stderr)
            rc_all = 1
            continue
        tip = out.split()[0]
        if not c.SHA_RE.match(tip):
            rc_all = 1
            continue

        try:
            with open(f"{c.PUB}/{name}.tip", encoding="ascii") as f:
                processed = f.read().strip()
        except OSError:
            processed = ""
        if tip == processed:
            continue
        if os.path.exists(f"{c.PENDING}/{name}.json"):
            continue  # 앞의 것이 아직 처리되지 않았다

        if not os.path.isdir(mirror):
            c.run(["git", "init", "-q", "--bare", mirror], env=env)
        if repo not in fetched:
            # 배포할 브랜치만 받는다(이 저장소를 쓰는 스택들의 브랜치). 다른 브랜치까지 받을 까닭이 없다.
            heads = sorted({s["branch"] for s in cfg["stacks"].values() if s["repo"] == repo})
            rc, out, err = c.run(
                ["git", "-C", mirror, "fetch", "-q", "--no-tags", "--prune", url]
                + [f"+refs/heads/{b}:refs/heads/{b}" for b in heads], env=env, timeout=600)
            if rc != 0:
                print(f"[{name}] 가져오기 실패: {err.strip()[:200]}", file=sys.stderr)
                rc_all = 1
                continue
            fetched.add(repo)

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
            print(f"[{name}] 묶음 생성 실패: {err.strip()[:200]}", file=sys.stderr)
            rc_all = 1
            continue
        os.chmod(tmp, 0o640)
        os.replace(tmp, bundle)
        c.write_json(f"{c.PENDING}/{name}.json",
                     {"stack": name, "tip": tip, "seen_at": c.now()}, 0o640)
        print(f"[{name}] 새 커밋 {tip[:7]} 넘김")
    return rc_all


if __name__ == "__main__":
    sys.exit(main())
