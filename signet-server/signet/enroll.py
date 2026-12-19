"""등록: 계정을 확인한 쪽이 넘긴 요청(서명 키 등록, 스택 추가·제외)을 처리한다. root.

계정을 확인하는 쪽은 창구(계정을 signet 에 만들었을 때)이거나 따로 둔 앞단이다.
요청 파일은 인터넷에 열린 프로세스가 쓴 것이라 신뢰하지 않는다 — 모든 값을
다시 검사하고, 지문은 ssh-keygen 으로 직접 계산한다. 이 앱이 뚫리면 공격자가
자기 키를 등록할 수 있다는 점은 남는다(그래서 등록마다 경보를 낸다).
"""
import json
import os
import re
import stat
import sys

from . import admin
from . import common as c
from . import collect
from . import stacks

ENROLL = f"{c.VAR}/enroll"
ACCOUNT_REQUESTS = f"{c.VAR}/accounts/requests"   # 계정 관리를 맡은 화면이 내려놓는 곳(선택)
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
ALLOWED = f"{c.ETC}/allowed_signers"
TOKENS = f"{c.ETC}/ops-tokens"
MAX_SIGNERS = 8
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
KEY_TYPES = ("ssh-ed25519", "sk-ssh-ed25519@openssh.com")
KEY_RE = re.compile(r"^AAAA[A-Za-z0-9+/]{40,700}={0,2}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
IP_RE = re.compile(r"^[0-9A-Fa-f:.]{2,45}$")


def read_request(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > 4096:
            raise ValueError("요청 파일이 올바르지 않다")
        return json.loads(f.read().decode("utf-8"))


def rewrite(path, lines, mode, gid=None):
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.writelines(lines)
    os.chmod(tmp, mode)
    if gid is not None:
        os.chown(tmp, 0, gid)
    os.replace(tmp, path)


def apply(req):
    name, ktype, key = req.get("principal"), req.get("key_type"), req.get("key")
    tok = req.get("token_sha256")
    if not (isinstance(name, str) and NAME_RE.match(name)):
        raise ValueError("이름이 올바르지 않다")
    if ktype not in KEY_TYPES or not (isinstance(key, str) and KEY_RE.match(key)):
        raise ValueError("키가 올바르지 않다")
    if not (isinstance(tok, str) and HEX64.match(tok)):
        raise ValueError("토큰 해시가 올바르지 않다")
    ip = req.get("ip") if isinstance(req.get("ip"), str) and IP_RE.match(req["ip"]) else "?"

    rc, out, _ = c.run(["ssh-keygen", "-lf", "-"], env={"PATH": c.GIT_ENV["PATH"]},
                       input=f"{ktype} {key}\n", timeout=10)
    parts = out.split()
    if rc != 0 or len(parts) < 2 or not parts[1].startswith("SHA256:"):
        raise ValueError("ssh-keygen 이 키를 읽지 못했다")
    fp = parts[1]

    with open(ALLOWED, encoding="utf-8") as f:
        lines = f.readlines()
    active = [l for l in lines if l.strip() and not l.startswith("#")]
    known = any(len(l.split()) >= 4 and key in l.split() for l in active)
    if not known:
        if len(active) >= MAX_SIGNERS:
            raise ValueError(f"허용 키가 이미 {MAX_SIGNERS}개다")
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f'{name} namespaces="git" {ktype} {key} signet:{name} {c.now()[:10]}\n')
        rewrite(ALLOWED, lines, 0o644)

    # 조회 토큰: 같은 기기 이름의 예전 것은 바꾼다.
    try:
        with open(TOKENS, encoding="utf-8") as f:
            tl = [l for l in f.readlines() if not (len(l.split()) >= 2 and l.split()[1] == name)]
    except OSError:
        tl = []
    tl.append(f"{tok} {name}\n")
    rewrite(TOKENS, tl, 0o640, os.stat(TOKENS).st_gid if os.path.exists(TOKENS) else None)

    c.write_json(f"{c.STATE}/signers.json", collect.signers())
    otp = "OTP 확인됨" if req.get("otp") is True else "OTP 없이"
    who = req.get("account")
    if isinstance(who, str) and NAME_RE.match(who):
        otp += f" · 계정 {who}"
    if known:
        c.emit("signer_token_renewed", "warning", f"조회 토큰 재발급: {name}",
               f"{fp} · {ip} · {otp}", principal=name, fingerprint=fp, ip=ip)
    else:
        c.emit("signer_added", "critical", f"서명 키 등록: {name}",
               f"{fp} · {ip} · {otp}", principal=name, fingerprint=fp, ip=ip)


def account_requests():
    """계정 요청은 이 폴더에서만 받는다 — 창구가 쓰는 폴더(enroll)에 놓인 것은 받지 않는다."""
    rc_all = 0
    try:
        names = sorted(os.listdir(ACCOUNT_REQUESTS))
    except OSError:
        return 0
    for fn in names:
        if not fn.endswith(".json") or fn.startswith("."):
            continue
        path = os.path.join(ACCOUNT_REQUESTS, fn)
        rid = fn[:-5] if ID_RE.match(fn[:-5]) else "?"
        res = {"id": rid, "action": None, "name": None, "ok": False, "error": None, "at": c.now()}
        try:
            req = read_request(path)
            if not isinstance(req, dict) or req.get("action") not in admin.REQUEST_ACTIONS:
                raise ValueError("알 수 없는 요청")
            res["action"] = req["action"]
            res["name"] = req.get("name") if isinstance(req.get("name"), str) else None
            admin.apply_request(req)
            res["ok"] = True
            print(f"[{fn}] 처리: {req['action']}")
        except Exception as e:
            rc_all = 1
            res["error"] = str(e)[:200]
            res["name"] = res["name"][:32] if res["name"] else None
            print(f"[{fn}] 거부: {type(e).__name__}: {e}", file=sys.stderr)
            c.emit("account_rejected", "warning", "계정 요청 거부", str(e)[:200])
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        admin.write_list(res)
    return rc_all


def main():
    rc_all = 0
    with c.Lock("enroll"):
        rc_all |= account_requests()
        for fn in sorted(os.listdir(ENROLL)) if os.path.isdir(ENROLL) else []:
            if not fn.endswith(".json") or fn.startswith("."):
                continue
            path = os.path.join(ENROLL, fn)
            action = None
            try:
                req = read_request(path)
                action = req.get("action") if isinstance(req, dict) else None
                if action == "stack_add":
                    stacks.add(req)
                elif action == "stack_remove":
                    stacks.remove(req)
                elif action == "stack_redeploy":
                    stacks.redeploy(req)
                elif action == "repos_refresh":
                    # 로그인한 앱이 저장소 목록을 새로 달라고 한 것. 조회는 네트워크가 있는 부품이 한다.
                    fd = os.open(f"{c.STATE}/.repos-refresh", os.O_WRONLY | os.O_CREAT, 0o640)
                    os.close(fd)
                elif action is None:
                    apply(req)
                else:
                    raise ValueError("알 수 없는 요청")
                print(f"[{fn}] 처리: {action or 'signer'}")
            except Exception as e:
                rc_all = 1
                print(f"[{fn}] 거부: {type(e).__name__}: {e}", file=sys.stderr)
                if action in ("stack_add", "stack_remove"):
                    c.emit("stack_rejected", "warning", "스택 요청 거부", str(e)[:200])
                else:
                    c.emit("signer_rejected", "warning", "서명 키 등록 거부", str(e)[:200])
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
    return rc_all


if __name__ == "__main__":
    sys.exit(main())
