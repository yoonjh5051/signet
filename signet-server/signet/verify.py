"""검증: 감시가 넘긴 묶음을 root 소유 보관소로 옮기고, 끝 커밋을 판정한다.

root 로 돈다. 넘겨받은 파일은 신뢰하지 않는다 — 이름·커밋 번호는 설정과
git 이 직접 알려 준 값만 쓰고, 넘겨받은 json 의 내용은 믿지 않는다.

판정을 기록할 뿐이다. 배포는 deploy.py 가 이 판정과 별개로 서명을 다시 확인하고 한다.
"""
import os
import re
import shutil
import sys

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


def stack_signature(repo, sha, st):
    """check_signature 에 스택의 서명자 제한(signers)을 더한 판정. 배포·검증·사전 확인이 모두 이것을 쓴다.

    서명은 유효하지만 그 스택에 허락된 서명자가 아니면 status 를 untrusted 로 내리고 note 에 까닭을 적는다.
    principal 과 fingerprint 는 그대로 둔다(누가 서명했는지는 보여야 한다).
    """
    sig = check_signature(repo, sha)
    allowed = st.get("signers") if isinstance(st, dict) else None
    if sig["status"] == "valid" and allowed is not None and sig["principal"] not in allowed:
        sig["status"] = "untrusted"
        sig["note"] = "이 스택에 허락되지 않은 서명자"
    return sig


def reject_reason(sig):
    if sig["status"] == "none":
        return "서명 없음"
    return f"{sig['note']} ({sig.get('principal')})" if sig.get("note") else "등록되지 않은 서명 키"


def process(name, st, cfg):
    repo_dir = f"{c.INTAKE}/{c.repo_key(st['repo'])}.git"
    ref = f"refs/signet/{name}"
    prev = c.read_json(f"{c.STATE}/stacks/{name}.json", {}) or {}
    prev_tip = prev.get("tip")

    if not os.path.isdir(repo_dir):
        c.run(["git", "init", "-q", "--bare", repo_dir], env=c.GIT_ENV)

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
        return "끝 커밋을 읽지 못함"

    _, info, _ = git(repo_dir, "log", "-1", "--format=%s%x00%an%x00%cI", tip)
    subject, author, committed = (info.strip().split("\x00") + ["", "", ""])[:3]
    sig = stack_signature(repo_dir, tip, st)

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
    c.write_json(f"{c.STATE}/stacks/{name}.json", state)

    short = f"{tip[:7]} {subject[:80]}"
    tail = " (관찰 모드)" if mode == "observe" else ""
    if ff is False:
        c.emit("non_fast_forward", "critical", f"{name} 강제 푸시 감지",
               f"끝 커밋이 {prev_tip[:7]}에서 이어지지 않습니다. 지금 끝 커밋: {short}{tail}", stack=name, commit=tip)
    if sig["status"] == "valid":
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


def main():
    cfg = c.load_config()
    rc_all = 0
    with c.Lock("verify"):
        for name, st in cfg["stacks"].items():
            marker = f"{c.PENDING}/{name}.json"
            if not os.path.lexists(marker):
                continue
            err = None
            try:
                err = process(name, st, cfg)
            except Exception as e:  # 한 스택의 실패가 다른 스택을 막지 않게
                err = f"{type(e).__name__}: {e}"
            if err:
                rc_all = 1
                print(f"[{name}] {err}", file=sys.stderr)
            # 성공·실패와 무관하게 넘겨받은 것은 치운다(같은 것으로 계속 깨어나지 않게)
            for p in (marker, f"{c.PENDING}/{name}.bundle"):
                try:
                    os.unlink(p)
                except OSError:
                    pass
    return rc_all


if __name__ == "__main__":
    sys.exit(main())
