"""검증: 감시가 넘긴 묶음을 root 소유 보관소로 옮기고, 마지막 커밋을 판정한다.

root 로 돈다. 넘겨받은 파일은 신뢰하지 않는다 — 이름·커밋 번호는 설정과
git 이 직접 알려 준 값만 쓰고, 넘겨받은 json 의 내용은 믿지 않는다.

판정을 기록할 뿐이다. 배포는 deploy.py 가 이 판정과 별개로 서명을 다시 확인하고 한다.
"""
import functools
import os
import re
import shutil
import subprocess
import sys
import time

from . import common as c

MAX_BUNDLE = 4 * 1024 ** 3
ALLOWED = f"{c.ETC}/allowed_signers"
REVOKED = f"{c.ETC}/revoked_signers"        # 폐기한 키. 허용 목록에 다시 들어가도 이 키의 서명은 받지 않는다


def git(repo, *args, timeout=300):
    return c.run(["git", "-C", repo, "-c", "transfer.fsckObjects=true", *args],
                 env=c.GIT_ENV, timeout=timeout)


def take_bundle(name):
    """넘겨받은 묶음을 root 소유 임시 파일로 복사한다(심볼릭 링크는 따라가지 않는다)."""
    src = f"{c.PENDING}/{name}.bundle"
    dst = f"{c.INTAKE}/.incoming-{name}.bundle"
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        import stat as _s
        if not _s.S_ISREG(st.st_mode) or st.st_size > MAX_BUNDLE:
            raise OSError("묶음 파일이 올바르지 않다")
        with os.fdopen(os.dup(fd), "rb") as fi, open(dst, "wb") as fo:
            shutil.copyfileobj(fi, fo, 1024 * 1024)
    finally:
        os.close(fd)
    os.chmod(dst, 0o600)
    return dst


def check_signature(repo, sha):
    """반환: {status: valid|untrusted|none, principal, fingerprint, kind}"""
    rc, raw, _ = git(repo, "cat-file", "commit", sha)
    header = raw.split("\n\n", 1)[0] if rc == 0 else ""
    m = re.search(r"^gpgsig(?:-sha256)? -----BEGIN ([A-Z ]+)-----", header, re.M)
    if not m:
        return {"status": "none", "principal": None, "fingerprint": None, "kind": None}
    kind = "ssh" if "SSH" in m.group(1) else "pgp"
    res = {"status": "untrusted", "principal": None, "fingerprint": None, "kind": kind}
    if kind != "ssh":
        return res  # 웹에서 만든 커밋 등: 이 서버가 아는 키가 아니다
    revoked = []
    try:
        if os.path.getsize(REVOKED) > 0:
            revoked = ["-c", f"gpg.ssh.revocationFile={REVOKED}"]
    except OSError:
        pass
    rc, out, err = c.run(
        ["git", "-C", repo, "-c", "gpg.format=ssh",
         "-c", f"gpg.ssh.allowedSignersFile={ALLOWED}", *revoked, "verify-commit", sha],
        env=c.GIT_ENV, timeout=30)
    text = out + err
    fp = re.search(r"(SHA256:[A-Za-z0-9+/]+)", text)
    if fp:
        res["fingerprint"] = fp.group(1)
    ok = re.search(r'Good "git" signature for (\S+) with', text)
    if rc == 0 and ok:
        res["status"] = "valid"
        res["principal"] = ok.group(1)
    return res


def _plain_signature(repo, sha, st):
    """check_signature 에 스택의 서명자 제한(signers)을 더한 판정."""
    sig = check_signature(repo, sha)
    allowed = st.get("signers") if isinstance(st, dict) else None
    if sig["status"] == "valid" and allowed is not None and sig["principal"] not in allowed:
        sig["status"] = "untrusted"
        sig["note"] = "이 스택에 허용되지 않은 서명자"
    return sig


def stack_signature(repo, sha, st, base=None, memo=None, strict=False):
    """스택에서 이 커밋을 받을 수 있는가. 배포·검증·사전 확인·되돌리기가 모두 이것을 쓴다.

    서명은 유효하지만 그 스택에 허용된 서명자가 아니면 status 를 untrusted 로 내리고 note 에 이유를 적는다.
    principal 과 fingerprint 는 그대로 둔다(누가 서명했는지는 보여야 한다).

    accept_merges 를 끄지 않은 스택이면(기본 켜짐), 서명으로 받지 못한 커밋이 GitHub 병합 커밋인지 본다(merge_signature).
    base: 지금 배포본(없으면 None). memo: 한 실행 안에서 판정을 기억해 둘 dict(strict 가 다른 판정과 섞어 쓰지 않는다).
    strict: 되돌리기. 병합이 합친 두 커밋 중 지금은 받지 않는 키로 서명한 것이 있으면 받지 않는다(merge_signature).
    """
    memo = {} if memo is None else memo
    sig = _signed(repo, sha, st, memo)
    if sig["status"] == "valid" or not accepts_merges(st):
        return dict(sig)
    memo.pop("budget", None)            # 병합의 수와 시간은 판정 하나마다 센다
    m = merge_signature(repo, sha, st, base, memo, strict=strict)
    if m is None:                       # 병합 커밋이 아니다
        return dict(sig)
    if m["status"] == "valid":
        return dict(m)
    out = dict(sig)
    out["note"] = m["note"]
    return out


def accepts_merges(st):
    """GitHub 병합 받기를 하는 스택인가. 기본 켜짐이고, 스택에 accept_merges = false 를 적으면 끈다."""
    return isinstance(st, dict) and st.get("accept_merges", True) is not False


MERGE_DEPTH = 20                        # 병합이 이어진 이력을 거슬러 볼 깊이
MERGE_COUNT = 64                        # 한 판정에서 다시 계산해 보는 병합의 수
MERGE_SECONDS = 300                     # 한 판정에서 병합 확인에 쓰는 시간
MERGE_TREE_GIT = (2, 38)                # git merge-tree --write-tree


def _signed(repo, sha, st, memo):
    k = ("sig", sha)
    if k not in memo:
        memo[k] = _plain_signature(repo, sha, st)
    return memo[k]


@functools.lru_cache(maxsize=1)
def _git_version():
    rc, out, _ = c.run(["git", "--version"], env=c.GIT_ENV, timeout=10)
    m = re.search(r"(\d+)\.(\d+)", out) if rc == 0 else None
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _parents(repo, sha):
    rc, out, _ = git(repo, "rev-list", "--parents", "-n1", sha, timeout=30)
    parts = out.split()
    if rc != 0 or not parts or parts[0] != sha or not all(c.SHA_RE.match(p) for p in parts):
        return None
    return parts[1:]


def _deployed_content(repo, p, base):
    """이미 배포된 내용인가: 지금 배포본과 같거나 그 조상."""
    if not base:
        return False
    if p == base:
        return True
    rc, _, _ = git(repo, "merge-base", "--is-ancestor", p, base, timeout=60)
    return rc == 0


def merge_signature(repo, sha, st, base, memo, depth=0, strict=False):
    """GitHub 병합 커밋을 서버가 다시 계산해 받을 수 있는지 본다(명세 9절 v0.14, 서버 README "GitHub에서 병합하기").

    반환: 병합 커밋이 아니면 None. 받으면 {"status": "valid", ..., "via": "merge", "merge": {"base", "head"}},
    받지 못하면 {"status": "untrusted", "note": 이유}.
    받는 조건: 부모가 정확히 둘이고, 둘 다 믿을 수 있는 커밋(허용 키의 서명, 이미 배포된 내용,
    이 규칙으로 받을 수 있는 병합)이며, 적어도 하나는 서명으로 믿게 된 것이고,
    git merge-tree 로 다시 계산한 병합의 트리가 그 커밋의 트리와 같다.

    strict(되돌리기): SSH 로 서명했지만 지금은 받지 않는 키의 부모는 "이미 배포된 내용"으로 받아 주지 않는다.
    되돌릴 배포본은 지금 배포본의 조상이라, 그러지 않으면 폐기한 키로 서명한 쪽이 항상 그 조건으로 통과한다.
    서명이 없거나 GitHub 가 서명한 부모(이어진 병합)는 그대로 받는다.
    """
    k = ("merge", sha)
    if k in memo:
        return memo[k]

    def no(note):
        memo[k] = {"status": "untrusted", "principal": None, "fingerprint": None, "kind": None, "note": note}
        return memo[k]

    parents = _parents(repo, sha)
    if parents is None:
        return no("커밋의 부모를 읽지 못함")
    if len(parents) < 2:
        memo[k] = None
        return None
    if len(parents) > 2:
        return no("부모가 셋 이상인 병합")
    # 서명 없는 병합은 GitHub 에 쓸 수 있는 누구나 얼마든지 쌓을 수 있다. 수와 시간을 함께 제한하지 않으면
    # 한 저장소가 검증 프로세스를 차지해 다른 스택까지 멈춘다.
    n, until = memo.get("budget") or (0, time.monotonic() + MERGE_SECONDS)
    memo["budget"] = (n + 1, until)
    if n >= MERGE_COUNT:
        return no(f"서명 없는 병합이 {MERGE_COUNT}개 넘게 이어짐")
    if time.monotonic() > until:
        return no("병합 확인이 너무 오래 걸림")
    signed = []                         # (부모, 그 부모를 믿게 한 서명 판정)
    for p in parents:
        sig = _signed(repo, p, st, memo)
        if sig["status"] == "valid":
            signed.append((p, sig))
            continue
        if not (strict and sig.get("kind") == "ssh") and _deployed_content(repo, p, base):
            continue
        if depth < MERGE_DEPTH:
            m = merge_signature(repo, p, st, base, memo, depth + 1, strict)
            if m is not None and m["status"] == "valid":
                signed.append((p, m))
                continue
        why = sig.get("note") if sig.get("note") else "서명 없는 부모" if sig["status"] == "none" else "모르는 키로 서명한 부모"
        return no(f"{why}: {p[:7]}")
    if not signed:
        return no("이미 배포된 내용만 합친 병합")
    if _git_version() < MERGE_TREE_GIT:
        return no("병합 확인에는 git 2.38 이상이 필요")
    try:
        rc, out, _ = git(repo, "merge-tree", "--write-tree", "--no-messages", parents[0], parents[1],
                         timeout=max(1, until - time.monotonic()))
    except subprocess.TimeoutExpired:
        return no("병합 확인이 너무 오래 걸림")
    if rc == 1:
        return no("충돌을 손으로 푼 병합")
    tree = out.split("\n", 1)[0].strip()
    if rc != 0 or not re.fullmatch(r"[0-9a-f]{40}", tree):
        return no("병합을 다시 계산하지 못함")
    rc, out, _ = git(repo, "rev-parse", "--verify", f"{sha}^{{tree}}", timeout=30)
    if rc != 0 or out.strip() != tree:
        return no("병합 결과가 서명한 커밋들을 합친 것과 다름")
    by = next((sg for p, sg in signed if p == parents[1]), signed[0][1])
    memo[k] = {"status": "valid", "principal": by.get("principal"), "fingerprint": by.get("fingerprint"),
               "kind": "ssh", "via": "merge", "merge": {"base": parents[0], "head": parents[1]}}
    return memo[k]


MERGE_PR_RE = re.compile(r"^Merge pull request #(\d{1,9}) from \S")


def merge_pr(subject):
    """GitHub 병합 커밋 제목("Merge pull request #12 from …")의 PR 번호. 없으면 None.

    제목은 병합한 사람이 바꿀 수 있으니 알림에 붙이는 참고용으로만 쓴다.
    """
    m = MERGE_PR_RE.match(subject or "")
    return int(m.group(1)) if m else None


def reject_reason(sig):
    note = sig.get("note")
    if note and sig.get("principal") and sig["status"] != "none":
        return f"{note} ({sig['principal']})"
    if note:
        return note
    if sig["status"] == "none":
        return "서명 없음"
    return "등록되지 않은 서명 키"


def process(name, st, cfg):
    repo_dir = f"{c.INTAKE}/{c.repo_key(st['repo'])}.git"
    ref = f"refs/signet/{name}"
    prev = c.read_json(f"{c.STATE}/stacks/{name}.json", {}) or {}
    prev_tip = prev.get("tip")

    if not os.path.isdir(repo_dir):
        c.run(["git", "init", "-q", "--bare", repo_dir], env=c.GIT_ENV)
    c.clear_stale_git(repo_dir)

    try:
        bundle = take_bundle(name)
    except OSError as e:
        return f"묶음을 읽지 못함: {e}"
    try:
        rc, _, err = git(repo_dir, "bundle", "verify", "-q", bundle)
        if rc != 0:
            # 앞선 커밋이 보관소에 없다 → 다음 번에 전체 묶음을 받도록 표시를 지운다
            try:
                os.unlink(f"{c.PUB}/{name}.tip")
            except OSError:
                pass
            return f"묶음 확인 실패: {err.strip()[:200]}"
        rc, _, err = git(repo_dir, "fetch", "-q", "--no-tags", bundle,
                         f"+refs/heads/{st['branch']}:{ref}", timeout=900)
        if rc != 0:
            return f"묶음에서 꺼내기 실패: {err.strip()[:200]}"
    finally:
        try:
            os.unlink(bundle)
        except OSError:
            pass

    rc, out, _ = git(repo_dir, "rev-parse", "--verify", f"{ref}^{{commit}}")
    tip = out.strip()
    if rc != 0 or not c.SHA_RE.match(tip):
        return "마지막 커밋을 읽지 못함"

    _, info, _ = git(repo_dir, "log", "-1", "--format=%s%x00%an%x00%cI", tip)
    subject, author, committed = (info.strip().split("\x00") + ["", "", ""])[:3]
    # 병합 받기(accept_merges)에서 "이미 배포된 내용"의 기준. 배포 프로세스가 남긴 배포본이다.
    base = (c.read_json(f"{c.STATE}/deploy/{name}.json", {}) or {}).get("deployed_commit")
    sig = stack_signature(repo_dir, tip, st, base if isinstance(base, str) and c.SHA_RE.match(base) else None)

    ff = None
    if prev_tip and c.SHA_RE.match(prev_tip) and prev_tip != tip:
        rc, _, _ = git(repo_dir, "merge-base", "--is-ancestor", prev_tip, tip)
        ff = (rc == 0)

    mode = c.stack_mode(cfg, st)
    state = {
        "stack": name, "repo": st["repo"], "branch": st["branch"],
        "tip": tip, "tip_subject": subject[:200], "tip_author": author[:100],
        "tip_committed_at": committed, "signature": sig, "fast_forward": ff,
        "ci": c.ci_state(st, tip), "processed_at": c.now(),
    }
    os.makedirs(f"{c.STATE}/stacks", mode=0o750, exist_ok=True)
    with c.Lock("stacks"):                  # 수집 프로세스가 옛 커밋의 CI 결과로 덮어쓰지 않게(collect.stacks)
        c.write_json(f"{c.STATE}/stacks/{name}.json", state)

    short = f"{tip[:7]} {subject[:80]}"
    tail = " (관찰 모드)" if mode == "observe" else ""
    if ff is False:
        c.emit("non_fast_forward", "critical", f"{name} 강제 푸시 감지",
               f"마지막 커밋이 {prev_tip[:7]}에서 이어지지 않습니다. 지금 마지막 커밋: {short}{tail}", stack=name, commit=tip)
    if sig["status"] == "valid" and sig.get("via") == "merge":
        # GitHub 쓰기 권한만 있으면 서명된 어느 커밋이든 합칠 수 있으므로, 직접 서명해 올린 커밋보다 한 단계 높여 알린다.
        head = (sig.get("merge") or {}).get("head") or ""
        pr = merge_pr(subject)
        c.emit("commit_seen", "warning", f"{name} 병합 확인" + (f" (PR #{pr})" if pr else ""),
               f"{sig['principal']} 키로 서명한 {head[:7]}을 GitHub에서 병합했습니다. 서버가 다시 계산한 병합과 같습니다. "
               f"의도한 병합인지 확인하세요. {short}",
               stack=name, commit=tip, signature="valid", via="merge", pr=pr)
    elif sig["status"] == "valid":
        c.emit("commit_seen", "info", f"{name} 서명 확인",
               f"{sig['principal']} 키로 서명됐습니다. {short}", stack=name, commit=tip, signature="valid")
    else:
        why = "서명 없음" if sig["status"] == "none" else (sig.get("note") or "등록되지 않은 서명 키")
        c.emit("signature_rejected", "warning" if mode == "observe" else "critical",
               f"{name} {why}", f"{short}{tail}", stack=name, commit=tip,
               signature=sig["status"])

    with open(f"{c.PUB}/{name}.tip.tmp", "w", encoding="ascii") as f:
        f.write(tip + "\n")
    os.chmod(f"{c.PUB}/{name}.tip.tmp", 0o644)
    os.replace(f"{c.PUB}/{name}.tip.tmp", f"{c.PUB}/{name}.tip")
    return None


def running_path():
    return f"{c.STATE}/.verify-running.json"


def drop_unfinished(stacks):
    """앞 실행이 어느 스택을 보다가 죽었으면(시간 초과, 재부팅) 그 스택이 넘겨받은 것을 정리한다.

    표시를 그대로 두면 이 프로세스가 다시 깨어나 같은 것부터 보다가 또 죽고, 뒤의 스택은 끝내 확인되지 않는다.
    감시가 1분 안에 다시 넘기므로 그 스택을 잃지는 않는다.
    """
    name = (c.read_json(running_path(), {}) or {}).get("stack")
    if name in stacks:
        c.discard(f"{c.PENDING}/{name}.json")
        c.discard(f"{c.PENDING}/{name}.bundle")
        c.note_failure(c.verify_failures(), name, "앞선 검증이 끝나지 못함(시간 초과나 재시작)", stacks)
        print(f"[{name}] 앞선 검증이 끝나지 못해 다음으로 미룸", file=sys.stderr)
    c.discard(running_path())


def main():
    try:
        cfg = c.load_config()
    except Exception:
        time.sleep(10)          # 표시가 남아 있어 끝나자마자 다시 깨어난다. 설정을 고칠 때까지 쉬어 가며 다시 본다
        raise
    rc_all = 0
    with c.Lock("verify"):
        drop_unfinished(cfg["stacks"])
        for name, st in cfg["stacks"].items():
            marker = f"{c.PENDING}/{name}.json"
            if not os.path.lexists(marker):
                continue
            err = None
            try:                        # 디스크가 차서 적지 못해도 본다. 여기서 죽으면 표시가 남아 끝없이 다시 깨어난다
                c.write_json(running_path(), {"stack": name, "at": c.now()}, 0o600)
            except OSError as e:
                print(f"[{name}] 보는 스택을 적지 못함: {e}", file=sys.stderr)
            try:
                err = process(name, st, cfg)
            except Exception as e:  # 한 스택의 실패가 다른 스택을 막지 않게
                err = f"{type(e).__name__}: {e}"
            c.note_failure(c.verify_failures(), name, err, cfg["stacks"])
            if err:
                rc_all = 1
                print(f"[{name}] {err}", file=sys.stderr)
            # 성공·실패와 무관하게 넘겨받은 것은 정리한다(같은 것으로 계속 깨어나지 않게)
            c.discard(marker)
            c.discard(f"{c.PENDING}/{name}.bundle")
            c.discard(running_path())
        # 감시가 받는 사이에 제외한 스택의 표시. 두면 이 프로세스가 끝없이 다시 깨어나 다른 스택까지 막는다
        for fn in os.listdir(c.PENDING) if os.path.isdir(c.PENDING) else []:
            if fn.endswith(".json") and fn[:-5] not in cfg["stacks"]:
                c.discard(f"{c.PENDING}/{fn}")
                c.discard(f"{c.PENDING}/{fn[:-5]}.bundle")
    return rc_all


if __name__ == "__main__":
    sys.exit(main())
