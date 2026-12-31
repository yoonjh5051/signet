"""등록: API 서버가 계정을 확인하고 넘긴 요청(서명 키 등록, 스택 추가·제외)을 처리한다. root.

요청 파일은 인터넷에 열린 프로세스가 쓴 것이라 신뢰하지 않는다 — 모든 값을
다시 검사하고, 지문은 ssh-keygen 으로 직접 계산한다. API 서버가 뚫리면 공격자가
자기 키를 등록할 수 있다는 점은 남는다(그래서 등록마다 경보를 낸다).
"""
import json
import os
import re
import stat
import shutil
import sys
import tempfile
import time

from . import accounts as accts
from . import admin
from . import common as c
from . import collect
from . import stacks

ENROLL = f"{c.VAR}/enroll"
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}\Z")
ALLOWED = f"{c.ETC}/allowed_signers"
TOKENS = f"{c.ETC}/ops-tokens"
PENDING = f"{c.ETC}/pending_signers.json"     # 받았지만 아직 허용하지 않은 키(root 600)
REVOKED = f"{c.ETC}/revoked_signers"          # 폐기한 키. 검증이 이 키의 서명을 거부한다
MAX_SIGNERS = 8
MAX_PENDING = 8
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}\Z")
KEY_TYPES = ("ssh-ed25519", "sk-ssh-ed25519@openssh.com")
KEY_RE = re.compile(r"^AAAA[A-Za-z0-9+/]{40,700}={0,2}\Z")
HEX64 = re.compile(r"^[0-9a-f]{64}\Z")
IP_RE = re.compile(r"^[0-9A-Fa-f:.]{2,45}\Z")


REQUEST_MAX = 65536         # 요청 파일의 한도. API 서버가 받는 본문(serve.BODY_MAX)에 계정·주소 등을 더해도 들어가야 한다


def read_request(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > REQUEST_MAX:
            raise ValueError("요청 파일을 읽을 수 없습니다.")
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


def settings():
    return accts.settings(c.ETC)


def fingerprint(ktype, key):
    rc, out, _ = c.run(["ssh-keygen", "-lf", "-"], env={"PATH": c.GIT_ENV["PATH"]},
                       input=f"{ktype} {key}\n", timeout=10)
    parts = out.split()
    if rc != 0 or len(parts) < 2 or not parts[1].startswith("SHA256:"):
        raise ValueError("키를 읽을 수 없습니다.")
    return parts[1]


def _lines(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.readlines()
    except OSError:
        return []


def _active(lines):
    return [l for l in lines if l.strip() and not l.startswith("#")]


def _key_of(line):
    """허용 키 한 줄에서 (이름, 키 종류, 키). 형식이 아니면 None."""
    parts = line.split()
    i = next((n for n, p in enumerate(parts) if p in KEY_TYPES), None)
    if i is None or i + 1 >= len(parts) or not parts:
        return None
    return parts[0], parts[i], parts[i + 1]


def pending():
    data = c.read_json(PENDING, {}) or {}
    return [p for p in data.get("pending", []) if isinstance(p, dict)] if isinstance(data, dict) else []


def _save_pending(items):
    c.write_json(PENDING, {"pending": items}, 0o600)


DECLINED = f"{c.STATE}/.declined.json"         # 방금 버린 요청의 키: {키: [이름, 계정, 언제까지]}. root 600


def _declined():
    data = c.read_json(DECLINED, {}) or {}
    now = time.time()
    return {k: v for k, v in data.items() if isinstance(v, list) and len(v) == 3
            and isinstance(v[2], (int, float)) and now < v[2] <= now + APPROVE_TTL + 120} if isinstance(data, dict) else {}


def _note_declined(gone):
    """버린 요청의 키를, 그 요청에 낸 승인이 살아 있을 수 있는 동안 적어 둔다.

    승인은 지문에만 서명한다. API 서버가 뚫리면 관리자가 서명한 승인을 붙들어 두고, 거부를 꾸민 뒤(서명이 필요 없다)
    같은 키를 다른 이름이나 계정으로 다시 올려 그 승인을 쓸 수 있다. 관리자가 보지 않은 이름이 허용된다.
    """
    cur = _declined()
    for p in gone:
        if isinstance(p.get("key"), str):
            cur[p["key"]] = [p.get("principal"), p.get("account"), time.time() + APPROVE_TTL + 120]
    c.write_json(DECLINED, cur, 0o600)


def is_revoked(key):
    return any(key in l.split() for l in _active(_lines(REVOKED)))


def _allow(name, ktype, key):
    lines = _lines(ALLOWED)
    cap = c.limits()["signers"]
    if len(_active(lines)) >= cap:
        raise ValueError(f"허용 키가 이미 {cap}개라서 더 등록할 수 없습니다.")
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    lines.append(f'{name} namespaces="git" {ktype} {key} signet:{name} {c.now()[:10]}\n')
    rewrite(ALLOWED, lines, 0o644)


def token_devices():
    """조회 토큰을 가진 기기 이름들."""
    return {l.split()[1] for l in _lines(TOKENS) if len(l.split()) >= 2 and not l.startswith("#")}


def _set_token(name, tok, account=None, fp=None):
    """조회 토큰: 같은 기기 이름의 예전 것은 바꾼다. tok 가 None 이면 지우기만 한다.

    셋째 칸은 등록한 계정이다. API 서버가 그 계정에 보이는 저장소만 내보내는 데 쓴다(없으면 전부 보인다).
    넷째 칸은 그 토큰을 받은 키의 지문이다. 이름이 같은 키가 둘일 때 어느 키를 빼면 토큰도 없앨지 정한다.
    """
    tl = [l for l in _lines(TOKENS) if not (len(l.split()) >= 2 and l.split()[1] == name)]
    if tok:
        tl.append(" ".join([tok, name] + ([account] + ([fp] if fp else []) if account else [])) + "\n")
    rewrite(TOKENS, tl, 0o640, os.stat(TOKENS).st_gid if os.path.exists(TOKENS) else None)


def drop_account_tokens(account):
    """지운 계정이 등록한 기기의 조회 토큰을 없앤다. 남겨 두면 그 기기는 계정 없이 계속 조회한다."""
    gone = [l.split()[1] for l in _lines(TOKENS) if len(l.split()) >= 3 and l.split()[2] == account]
    for dev in gone:
        _set_token(dev, None)
    if gone:
        c.emit("token_revoked", "warning", "조회 토큰 폐기", f"지운 {account} 계정으로 등록한 기기 "
               f"{len(gone)}대의 조회 토큰을 없앴습니다.", account=account)
    return gone


def drop_account_pending(account):
    """지운 계정이 보낸 등록 요청을 버린다. 두면 같은 이름의 새 계정을 만든 뒤 승인했을 때 옛 기기가 그 계정의 범위로 조회한다."""
    items = pending()
    gone = [p for p in items if p.get("account") == account]
    if gone:
        _save_pending([p for p in items if p not in gone])
        _note_declined(gone)
        publish(declined=gone)
        for p in gone:
            c.emit("signer_declined", "warning", f"서명 키 요청 취소: {p.get('principal')}",
                   f"요청한 {account} 계정이 없어져 요청을 버렸습니다. 지문은 {p.get('fingerprint')}입니다.",
                   principal=p.get("principal"), fingerprint=p.get("fingerprint"))
    return [str(p.get("principal")) for p in gone]


def waiting_path():
    return f"{c.STATE}/.signer-tokens.json"


def note_declined(items):
    """거부했거나 버린 요청의 조회 토큰(해시)을 적어 둔다. 그 PC 가 조회하면 API 서버가 거부됐다고 답한다. 30일, 64건까지."""
    old = (c.read_json(waiting_path(), {}) or {}).get("declined") or {}
    cut = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 30 * 86400))
    keep = {k: v for k, v in old.items() if isinstance(v, str) and v >= cut}
    for p in items:
        if isinstance(p.get("token_sha256"), str) and HEX64.match(p["token_sha256"]):
            keep[p["token_sha256"]] = c.now()
    keep = dict(sorted(keep.items(), key=lambda kv: kv[1])[-64:])
    return keep


def publish(declined=()):
    """API 서버가 내보내는 목록을 다시 쓴다(지문만. 대기 중인 키도 같이 보인다).

    대기 중이거나 거부된 요청의 조회 토큰 해시는 따로 적는다(API 서버만 읽고 내보내지 않는다).
    그 토큰으로 조회하면 API 서버가 401 의 error 로 signer_pending·signer_declined 를 알려 준다.
    """
    dec = note_declined(declined)
    wait = [p["token_sha256"] for p in pending() if isinstance(p.get("token_sha256"), str)]
    for h in wait:                         # 다시 요청해 대기 중이면 거부 기록은 지운다
        dec.pop(h, None)
    c.write_json(waiting_path(), {"pending": wait, "declined": dec})
    data = collect.signers()
    used = token_devices()
    data["pending"] = [{"principal": p.get("principal"), "fingerprint": p.get("fingerprint"),
                        "requested_at": p.get("at"), "account": p.get("account"), "ip": p.get("ip"),
                        "replaces": p.get("principal") in used} for p in pending()]
    c.write_json(f"{c.STATE}/signers.json", data)


def apply(req):
    """서명 키 등록 요청.

    - 이 서버의 첫 키(허용된 키도 폐기한 키도 없고, admin 계정이 보낸 것)만 바로 허용한다.
    - 그 밖의 새 키는 항상 대기 목록에 둔다. 이미 허용된 키로 서명한 승인(앱) 또는
      서버의 `signet approve-signer <이름>` 으로 허용해야 그 키로 서명한 커밋이 배포된다.
    - 이미 허용된 키로 조회 토큰을 다시 받으려면 그 키로 서명한 token_renew 승인이 있어야 하고,
      이름도 그 키가 허용된 이름이어야 한다(공개 키는 비밀이 아니므로 키를 가졌다는 증명을 받는다).
    """
    name, ktype, key = req.get("principal"), req.get("key_type"), req.get("key")
    tok = req.get("token_sha256")
    if not (isinstance(name, str) and NAME_RE.match(name)):
        raise ValueError("이름 형식이 올바르지 않습니다.")
    if ktype not in KEY_TYPES or not (isinstance(key, str) and KEY_RE.match(key)):
        raise ValueError("키 형식이 올바르지 않습니다.")
    if not (isinstance(tok, str) and HEX64.match(tok)):
        raise ValueError("토큰 형식이 올바르지 않습니다.")
    ip = req.get("ip") if isinstance(req.get("ip"), str) and IP_RE.match(req["ip"]) else "?"
    fp = fingerprint(ktype, key)
    if is_revoked(key):
        raise ValueError(f"폐기한 키라서 등록할 수 없습니다. 지문은 {fp}입니다.")

    who = req.get("account") if isinstance(req.get("account"), str) and NAME_RE.match(req["account"]) else None
    asked = c.actor(who) if who else "알 수 없는 계정이"
    owner = next((k[0] for k in (_key_of(l) for l in _active(_lines(ALLOWED))) if k and k[2] == key), None)
    if owner is not None:
        # 이미 허용된 키: 조회 토큰만 다시 준다. 공개 키는 커밋 서명에 그대로 들어 있어 누구나 가질 수 있으므로,
        # 그 키로 서명한 승인(token_renew)이 있어야 하고 이름도 그 키의 이름이어야 한다.
        if name != owner:
            raise ValueError(f"이 키는 {owner} 이름으로 허용돼 있습니다. 같은 이름으로 등록해 주세요.")
        check_approval(req, "token_renew", fp, only_key=(ktype, key))
        _set_token(name, tok, who, fp)
        publish()
        c.emit("signer_token_renewed", "warning", f"조회 토큰 재발급: {name}",
               f"{asked} 조회 토큰을 다시 받았습니다. 지문은 {fp}입니다.", principal=name, fingerprint=fp, ip=ip, account=who)
        return

    # 새 키는 이미 허용된 키의 서명 승인(signer_approve)으로만 들어간다. 요청은 대기 목록에 둔다.
    why = "새 서명 키는 이미 허용된 키로 서명해 승인한다"
    # 첫 키: 허용된 키도 기다리는 키도 없는 서버에서 admin 계정이 보낸 요청은 승인 없이 넣는다.
    # 승인에 서명할 키가 아직 없기 때문이다. 둘째 키부터는 이미 있는 키의 서명이 필요하다.
    # 한 번이라도 키를 폐기한 서버는 처음이 아니다. 키를 모두 지워 이 길을 다시 여는 일을 막는다
    # (그때는 서버에서 signet add-signer 로 넣는다).
    first = (not _active(_lines(ALLOWED)) and not pending() and not _active(_lines(REVOKED)) and who is not None
             and accts.role_of(accts.load().get(who) or {"role": "viewer"}) == "admin")
    if first:
        why = None
    # 같은 이름의 기기가 이미 있으면, 이 키가 허용될 때 그 기기의 조회 토큰이 새것으로 바뀐다
    dup = name in token_devices()
    if why is None:
        _allow(name, ktype, key)
        _set_token(name, tok, who, fp)
        publish()
        c.emit("signer_added", "critical", f"서명 키 등록: {name}",
               f"{asked} 등록했습니다. " + ("이 서버의 첫 키라서 승인 없이 넣었습니다. " if first else "")
               + f"지문은 {fp}입니다." + (DUP_DONE if dup else ""), principal=name, fingerprint=fp, ip=ip,
               account=who, replaced=dup or None)
        return
    # 기다리는 키의 이름이나 계정을 바꾸는 요청은 받지 않는다. 승인은 지문에 하므로, 관리자가 이름을 보고 승인하는 사이에
    # 다른 이름(어느 스택의 허용 서명자 등)으로 바뀌면 보지 않은 것을 허용하게 된다. 남의 요청의 토큰을 밀어내지도 못한다.
    if any(p.get("key") == key and (p.get("principal"), p.get("account")) != (name, who) for p in pending()):
        raise ValueError(f"이 키는 다른 이름이나 계정으로 이미 승인을 기다리고 있습니다. 그 요청을 거부한 뒤 다시 등록해 주세요. 지문은 {fp}입니다.")
    # 방금 버린 요청도 같다. 그 요청에 낸 승인이 아직 쓰이지 않은 채 남아 있을 수 있다(_note_declined)
    was = _declined().get(key)
    if was and (was[0], was[1]) != (name, who):
        raise ValueError(f"이 키는 방금 다른 이름이나 계정으로 요청했다가 거부됐습니다. {max(1, round((was[2] - time.time()) / 60))}분 뒤에 "
                         f"다시 등록하거나 같은 이름으로 등록해 주세요. 지문은 {fp}입니다.")
    if any(p.get("key") == key for p in pending()):
        # 이미 기다리는 요청을 같은 이름과 계정으로 다시 보낸 것. API 서버가 새로 발급한 조회 토큰으로만 바꾼다.
        # 긴급 이벤트를 다시 내지 않는다. 같은 요청을 반복해 진짜 경보를 기록과 알림에서 밀어낼 수 있었다.
        _save_pending([dict(p, token_sha256=tok, ip=ip) if p.get("key") == key else p for p in pending()])
        publish()
        if noisy("pending", "같은 서명 키를 다시 등록하는 요청이"):
            c.emit("signer_pending", "warning", f"서명 키 승인 대기: {name}",
                   f"{asked} 승인을 기다리는 키를 다시 요청했습니다. 그 기기의 조회 토큰만 바뀝니다. 지문은 {fp}입니다.",
                   principal=name, fingerprint=fp, ip=ip, account=who, repeated=True)
        return
    items = [p for p in pending() if p.get("key") != key]
    cap = c.limits()["pending_signers"]
    if len(items) >= cap:
        raise ValueError(f"승인을 기다리는 키가 이미 {cap}개 있습니다.")
    items.append({"principal": name, "key_type": ktype, "key": key, "fingerprint": fp,
                  "token_sha256": tok, "account": who, "ip": ip, "at": c.now()})
    _save_pending(items)
    publish()
    c.emit("signer_pending", "critical", f"서명 키 승인 대기: {name}",
           f"{asked} 요청했습니다. 지문은 {fp}입니다." + (DUP_WARN if dup else ""),
           principal=name, fingerprint=fp, ip=ip, account=who, replaces=dup or None)


def _match(item_name, item_fp, who):
    return who == item_name or who == item_fp


DUP_WARN = " 같은 이름의 기기가 이미 있어서, 승인하면 그 기기는 다시 등록해야 합니다."
DUP_DONE = " 같은 이름을 쓰던 기존 기기는 다시 등록해야 합니다."


def reject(fp, by, account=None):
    """대기 중인 키의 요청을 버린다. 허용 목록은 건드리지 않는다."""
    items = pending()
    hit = [p for p in items if p.get("fingerprint") == fp]
    if not hit:
        raise ValueError("승인을 기다리는 키가 없습니다.")
    _save_pending([p for p in items if p not in hit])
    _note_declined(hit)
    publish(declined=hit)
    c.emit("signer_declined", "warning", f"서명 키 요청 거부: {hit[0].get('principal')}", f"{c.actor(by)} 요청을 거부했습니다. 지문은 {fp}입니다.",
           principal=hit[0].get("principal"), fingerprint=fp, account=account)
    return "요청 거부"


def approve(who, by="서버 명령", signed=None, account=None):
    """대기 중인 키를 허용한다. who: 이름 또는 지문. by: 누가(서버 명령, 또는 승인한 계정). account: 그 계정의 이름."""
    items = pending()
    hit = [p for p in items if _match(p.get("principal"), p.get("fingerprint"), who)]
    if not hit:
        raise ValueError(f"승인을 기다리는 키가 없습니다: {who}")
    if len(hit) > 1:
        raise ValueError("같은 이름으로 기다리는 키가 여럿입니다. 지문(SHA256:…)으로 골라 주세요.")
    p = hit[0]
    if p.get("key_type") not in KEY_TYPES or not KEY_RE.match(str(p.get("key"))) \
            or not NAME_RE.match(str(p.get("principal"))):
        raise ValueError("대기 목록의 내용이 올바르지 않습니다.")
    if is_revoked(p["key"]):
        raise ValueError("폐기한 키입니다.")
    fp = fingerprint(p["key_type"], p["key"])
    dup = p["principal"] in token_devices() and bool(p.get("token_sha256"))
    _allow(p["principal"], p["key_type"], p["key"])
    if isinstance(p.get("token_sha256"), str) and HEX64.match(p["token_sha256"]):
        _set_token(p["principal"], p["token_sha256"], p.get("account"), fp)
    _save_pending([x for x in items if x is not p])
    publish()
    c.emit("signer_added", "critical", f"서명 키 등록: {p['principal']}",
           f"{c.actor(by)} 승인했습니다. " + (f"{signed} 키로 서명한 승인입니다. " if signed else "")
           + f"지문은 {fp}입니다." + (DUP_DONE if dup else ""), principal=p["principal"], fingerprint=fp,
           replaced=dup or None, signed_by=signed, account=account)
    return (f"{p['principal']} ({fp}) 키를 허용했습니다. 이제 이 키로 서명한 커밋이 배포됩니다."
            + (f"\n같은 이름({p['principal']})의 기존 기기는 조회 토큰이 바뀌어 다시 등록해야 합니다." if dup else ""))


def token_key(name):
    """그 기기의 조회 토큰을 받은 키의 지문. 적혀 있지 않으면(0.15.7 전에 받은 것) None."""
    return next((l.split()[3] for l in _lines(TOKENS) if len(l.split()) >= 4 and l.split()[1] == name), None)


def remove_signer(who, by="서버 명령", account=None, name=None):
    """키 하나를 뺀다. who: 이름 또는 지문. 허용 목록에 있던 키는 폐기 목록으로 옮긴다. by, account: 누가 뺐는지(approve 와 같다)

    PC 를 바꾸며 같은 이름으로 새로 등록하면 이름이 같은 키가 둘이 된다. 폐기는 되돌릴 수 없으므로 이름만으로는
    고르지 않는다. name: 지문으로 고를 때 그 키의 이름이 이것이어야 한다.
    """
    lines, keep, gone, same = _lines(ALLOWED), [], [], {}
    for l in lines:
        k = _key_of(l) if l.strip() and not l.startswith("#") else None
        fp = None
        if k:
            try:
                fp = fingerprint(k[1], k[2])
            except ValueError:
                pass
            same.setdefault(k[0], []).append(fp)
        if k and _match(k[0], fp, who):
            gone.append((k, fp))
        else:
            keep.append(l)
    if len({fp for _, fp in gone}) > 1:
        raise ValueError("같은 이름의 키가 여럿입니다. 지문으로 골라 주세요: " + ", ".join(str(fp) for _, fp in gone))
    if name is not None and any(k[0] != name for k, _ in gone):
        raise ValueError(f"그 지문의 키는 {name} 이름이 아닙니다.")
    items = pending()
    # 허용된 키를 뺄 때는 같은 이름으로 기다리는 새 키의 요청을 건드리지 않는다
    drop_p = [] if gone else [p for p in items if _match(p.get("principal"), p.get("fingerprint"), who)]
    if not gone and not drop_p:
        raise ValueError(f"그런 키가 없습니다: {who}")
    out = []
    if gone:
        rev = _lines(REVOKED)
        if rev and not rev[-1].endswith("\n"):
            rev[-1] += "\n"
        rev += [f"{k[1]} {k[2]} {k[0]} {c.now()[:10]}\n" for k, _ in gone]
        rewrite(REVOKED, rev, 0o644)          # 먼저 폐기 목록에 올리고, 그다음 허용 목록에서 뺀다
        rewrite(ALLOWED, keep, 0o644)
        for k, fp in gone:
            # 그 키로 받은 조회 토큰도 뺀다. 어느 키의 것인지 적혀 있지 않으면 마지막에 허용한 키의 것으로 본다
            if set(same[k[0]]) == {fp} or (token_key(k[0]) or same[k[0]][-1]) == fp:
                _set_token(k[0], None)
            c.emit("signer_removed", "critical", f"서명 키 폐기: {k[0]}",
                   f"{c.actor(by)} 폐기했습니다. 이 키로 서명한 커밋은 더 배포되지 않습니다. 지문은 {fp}입니다.",
                   principal=k[0], fingerprint=fp, account=account)
            out.append(f"{k[0]} ({fp}) 키를 폐기했습니다.")
    if drop_p:
        _save_pending([p for p in items if p not in drop_p])
        _note_declined(drop_p)
        for p in drop_p:
            c.emit("signer_declined", "warning", f"서명 키 요청 거부: {p.get('principal')}",
                   f"{c.actor(by)} 요청을 거부했습니다. 지문은 {p.get('fingerprint')}입니다.",
                   principal=p.get("principal"), fingerprint=p.get("fingerprint"), account=account)
            out.append(f"{p.get('principal')} ({p.get('fingerprint')}) 의 등록 요청을 버렸습니다.")
    publish(declined=drop_p)
    return "\n".join(out)


def revoke_token(device):
    if not any(len(l.split()) >= 2 and l.split()[1] == device for l in _lines(TOKENS)):
        raise ValueError(f"그런 기기의 조회 토큰이 없습니다: {device}")
    _set_token(device, None)
    c.emit("token_revoked", "warning", f"조회 토큰 폐기: {device}", "서버에서 폐기했습니다. 그 기기는 다시 등록해야 합니다.", principal=device)
    return f"{device} 의 조회 토큰을 폐기했습니다. 그 기기의 앱은 다시 등록해야 합니다."


def list_signers():
    out = []
    for l in _active(_lines(ALLOWED)):
        k = _key_of(l)
        if k:
            try:
                fp = fingerprint(k[1], k[2])
            except ValueError:
                fp = "?"
            out.append(f"허용   {k[0]:<20} {fp}")
    for p in pending():
        out.append(f"대기   {str(p.get('principal')):<20} {p.get('fingerprint')}   "
                   f"{str(p.get('at'))[:10]} {p.get('ip')} 계정 {p.get('account') or '?'}")
    out.append(f"폐기한 키 {len(_active(_lines(REVOKED)))}개 · 조회 토큰 "
               f"{', '.join(l.split()[1] for l in _lines(TOKENS) if len(l.split()) >= 2 and not l.startswith('#')) or '없음'}")
    return "\n".join(out)


NOISE_WINDOW, NOISE_MAX = 600, 30


def noisy(kind="", what="거부하거나 실패한 요청이"):
    """거부·로그인 실패 이벤트를 낼 수 있는가(kind 마다 10분에 30건까지). 넘으면 세기만 하고, 그 창에 한 번 긴급 이벤트를 낸다.

    API 서버가 뚫리면 요청 파일을 얼마든지 내려놓을 수 있다. 그 하나하나가 이벤트가 되면 이벤트 기록이 넘쳐
    키 등록 같은 경보가 알림으로 나가기 전에 밀려난다. OTP 실패("otp")는 따로 센다. 로그인 실패를 잔뜩 내서
    비밀번호가 샌 것을 알리는 경보를 묻지 못하게 하려는 것이다. 기다리는 키를 다시 등록하는 요청("pending")도
    따로 센다. 받아들이는 요청이지만 반복하면 똑같이 기록이 넘친다.
    """
    now = time.time()
    noise = f"{c.STATE}/.enroll-noise{'-' + kind if kind else ''}.json"          # 부를 때 정한다(테스트가 c.STATE 를 옮긴다)
    st = c.read_json(noise, {}) or {}
    if not isinstance(st, dict) or not isinstance(st.get("start"), (int, float)) or now - st["start"] >= NOISE_WINDOW:
        st = {"start": now, "n": 0, "told": False}
    st["n"] = int(st.get("n", 0)) + 1
    ok = st["n"] <= NOISE_MAX
    if not ok and not st.get("told"):
        st["told"] = True
        c.emit("requests_flood", "critical", "거부한 요청이 쏟아짐",
               f"10분 동안 {what} {NOISE_MAX}건을 넘었습니다. API 서버가 뚫렸을 수 있습니다. "
               "이 창이 끝날 때까지 나머지는 이벤트로 남기지 않습니다.")
    c.write_json(noise, st, 0o600)
    return ok


def auth_report(req):
    """API 서버가 알린 로그인 실패. 값은 표시에만 쓴다."""
    kind = req.get("kind")
    who = req.get("account") if isinstance(req.get("account"), str) and accts.NAME_RE.match(req["account"]) else None
    ip = req.get("ip") if isinstance(req.get("ip"), str) and IP_RE.match(req["ip"]) else "?"
    n = req.get("count") if isinstance(req.get("count"), int) and 0 < req["count"] < 10000 else "?"
    if kind == "login":
        c.emit("login_failed", "warning", "로그인 실패 반복",
               f"{ip}에서 {who + ' 계정' if who else '없는 계정'}으로 10분 동안 {n}번 틀렸습니다.", account=who, ip=ip)
    elif kind in ("otp", "otp_locked"):
        c.emit("otp_failed", "critical", f"OTP 실패: {who or '?'}" + (" (잠금)" if kind == "otp_locked" else ""),
               f"{ip}에서 비밀번호는 맞히고 OTP를 {n}번 틀렸습니다.", account=who, ip=ip)
    else:
        raise ValueError("알 수 없는 알림입니다.")


def authorize(req, what):
    """요청한 계정이 지금도 있고 그 일을 할 역할인지 다시 본다. API 서버가 한 번 확인했더라도 여기서 직접 읽는다.

    계정 이름이 없는 요청은 받지 않는다(API 서버는 항상 실어 보낸다). 반환: 계정 이름
    """
    who = req.get("account")
    if not (isinstance(who, str) and accts.NAME_RE.match(who)):
        raise ValueError("계정을 알 수 없는 요청입니다.")
    rec = accts.load().get(who)
    if rec is None:
        raise ValueError(f"{who} 계정이 없습니다.")
    role = accts.role_of(rec)
    if not accts.can(role, what):
        raise ValueError(f"{who} 계정({role})에는 권한이 없습니다. {accts.NEEDS[what]} 이상이어야 합니다.")
    # admin 계정과 OTP 필수인 서버: API 서버가 OTP 를 확인한 세션의 요청만 받는다(API 서버가 뚫려도 OTP 없이 일하지 못하게)
    if req.get("otp") is not True:
        if accts.otp_due(role, False):
            raise ValueError(f"{who} 계정이 OTP를 확인하지 않은 요청입니다. 관리 계정은 OTP가 필수입니다.")
        if accts.require_otp(c.ETC):
            raise ValueError(f"{who} 계정이 OTP를 확인하지 않은 요청입니다. 이 서버는 OTP가 필수입니다.")
    return who


FP_RE = re.compile(r"^SHA256:[A-Za-z0-9+/]{43}\Z")


APPROVE_NS = "signet-approve"                  # 승인 서명의 용도(ssh-keygen -Y sign -n). 커밋 서명(git)과 섞이지 않는다
USED = f"{c.STATE}/.approvals.json"            # 이미 쓴 승인(다시 쓰지 못하게). root 600
APPROVE_TTL = 600                              # 서명한 승인은 10분 안에 써야 한다


def approval_text(server, action, target, nonce, expires):
    """서명하는 문장. 앱이 같은 글자를 만들어 서명한다(명세 6.14)."""
    return f"signet-approve v1\nserver: {server}\naction: {action}\ntarget: {target}\nnonce: {nonce}\nexpires: {expires}\n"


def check_approval(req, action, target, only_key=None):
    """믿는 범위를 넓히는 요청에 붙은 승인 서명을 확인한다. 통과하면 서명한 키의 이름을 돌려준다.

    API 서버는 계정과 세션을 확인하지만, API 서버가 뚫리면 그 확인도 꾸며낼 수 있다. 이 서명은 PC 에만 있는
    서명 키로 만든 것이라 API 서버가 만들어 낼 수 없다. 허용된(폐기하지 않은) 키의 서명이어야 하고,
    이 서버, 이 일, 이 대상을 가리켜야 하며, 한 번만 쓸 수 있다.
    only_key=(종류, 키) 면 바로 그 키의 서명이어야 한다(키를 가졌다는 증명).
    """
    a = req.get("approval")
    if not (isinstance(a, dict) and isinstance(a.get("payload"), str) and isinstance(a.get("signature"), str)):
        raise ValueError("서명 키로 서명한 승인이 필요합니다. 앱에서 승인해 주세요.")
    m = re.fullmatch(r"signet-approve v1\nserver: ([0-9a-f]{32})\naction: ([a-z_]{1,32})\ntarget: ([^\n]{1,300})\n"
                     r"nonce: ([0-9a-f]{32})\nexpires: (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)\n", a["payload"])
    if not m:
        raise ValueError("승인의 형식이 올바르지 않습니다.")
    server, act, tgt, nonce, exp = m.groups()
    if not c.server_id() or server != c.server_id():
        raise ValueError("다른 서버에 낸 승인입니다.")
    if act != action or tgt != target:
        raise ValueError("승인한 내용이 요청과 다릅니다.")
    now = c.now()
    far = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + APPROVE_TTL + 120))
    if exp < now or exp > far:
        raise ValueError("승인의 기한이 지났거나 너무 깁니다. 다시 승인해 주세요.")
    used = c.read_json(USED, {}) or {}
    used = {k: v for k, v in used.items() if isinstance(v, str) and v >= now} if isinstance(used, dict) else {}
    if nonce in used:
        raise ValueError("이미 쓴 승인입니다.")
    keys = [k for k in (_key_of(l) for l in _active(_lines(ALLOWED))) if k and not is_revoked(k[2])]
    if only_key:
        keys = [k for k in keys if (k[1], k[2]) == tuple(only_key)]
    if not keys:
        raise ValueError("허용된 서명 키가 없습니다. 첫 키는 앱에서 등록하거나 서버에서 signet add-signer 로 넣습니다.")
    d = tempfile.mkdtemp(prefix="signet-approve-")
    try:
        with open(f"{d}/allowed", "w", encoding="utf-8") as f:
            f.writelines(f'{n} namespaces="{APPROVE_NS}" {t} {k}\n' for n, t, k in keys)
        with open(f"{d}/sig", "w", encoding="ascii", errors="replace") as f:
            f.write(a["signature"] if a["signature"].endswith("\n") else a["signature"] + "\n")
        env = {"PATH": c.GIT_ENV["PATH"]}
        rc, out, _ = c.run(["ssh-keygen", "-Y", "find-principals", "-f", f"{d}/allowed", "-s", f"{d}/sig"], env=env, timeout=10)
        who = out.split()[0] if rc == 0 and out.split() else None
        if not (who and NAME_RE.match(who)):
            raise ValueError("허용된 서명 키의 서명이 아닙니다.")
        rc, _, _ = c.run(["ssh-keygen", "-Y", "verify", "-f", f"{d}/allowed", "-I", who, "-n", APPROVE_NS, "-s", f"{d}/sig"],
                         env=env, timeout=10, input=a["payload"])
        if rc != 0:
            raise ValueError("승인의 서명이 맞지 않습니다.")
    finally:
        shutil.rmtree(d, ignore_errors=True)
    used[nonce] = exp
    c.write_json(USED, used, 0o600)
    return who


PROOF_DIR = "/run/signet-ops"                  # API 서버가 현재 비밀번호를 담은 임시 파일을 두는 곳(메모리의 폴더, serve.leave_proof)
PROOF_RE = re.compile(r"^proof-[0-9a-f]{32}\Z")


def check_self(req, rec):
    """자기 비밀번호·OTP 를 바꾸는 요청: 현재 비밀번호를 여기서 직접 맞춰 본다.

    계정 이름은 API 서버가 적어 넘긴 값이다. 이름이 같다는 것만 보면, API 서버가 뚫렸을 때 관리자의 것을 "자기 것"이라며
    서명한 승인 없이 바꿀 수 있다. API 서버는 해시만 읽을 수 있고 비밀번호는 모른다.
    """
    pid = req.get("proof")
    if not (isinstance(pid, str) and PROOF_RE.match(pid)):
        raise ValueError("현재 비밀번호를 확인할 수 없는 요청입니다.")
    path = f"{PROOF_DIR}/{pid}"
    try:
        password = c.read_untrusted(path, 2048)
    except OSError:
        raise ValueError("현재 비밀번호를 확인할 수 없는 요청입니다.") from None
    finally:
        c.discard(path)
    if not accts.check_password({"me": rec}, "me", password):
        raise ValueError("현재 비밀번호가 맞지 않습니다.")


def reset_target(op, name, pw):
    """account_reset 승인의 대상. passwd 는 새 비밀번호 해시의 앞 16자까지 묶는다(API 서버가 바꿔 넣지 못하게)."""
    if op == "passwd":
        h = pw.get("hash") if isinstance(pw, dict) and isinstance(pw.get("hash"), str) else ""
        return f"passwd:{name}:{h[:16]}"
    return f"clear_otp:{name}"


def is_approver(name):
    """어느 스택의 배포 승인자로 적힌 계정인가(서버 설정을 직접 읽는다)."""
    try:
        cfg = c.load_config()
    except Exception:
        return True                     # 설정을 못 읽으면 조심하는 쪽으로
    return any(isinstance(st.get("approvers"), list) and name in st["approvers"] for st in cfg["stacks"].values())


def add_signer(name, pubkey):
    """서버에서 서명 키를 바로 넣는다(signet add-signer). pubkey: 공개 키 한 줄, 또는 그 파일의 경로.

    조회 토큰은 만들지 않는다. 그 PC 의 앱에서 같은 키로 등록하면 토큰만 받는다(이미 허용된 키라 승인이 없다).
    """
    if not (isinstance(name, str) and NAME_RE.match(name)):
        raise ValueError("이름 형식이 올바르지 않습니다.")
    text = pubkey
    if os.path.isfile(pubkey):
        with open(pubkey, encoding="utf-8", errors="replace") as f:
            text = f.read(4096)
    parts = text.split()
    i = next((n for n, p in enumerate(parts) if p in KEY_TYPES), None)
    if i is None or i + 1 >= len(parts) or not KEY_RE.match(parts[i + 1]):
        raise ValueError("공개 키를 읽을 수 없습니다. ssh-ed25519 로 시작하는 한 줄이나 .pub 파일을 주세요.")
    ktype, key = parts[i], parts[i + 1]
    fp = fingerprint(ktype, key)
    if is_revoked(key):
        raise ValueError(f"폐기한 키라서 넣을 수 없습니다. 지문은 {fp}입니다.")
    have = [k for k in (_key_of(l) for l in _active(_lines(ALLOWED))) if k]
    if any(k[2] == key for k in have):
        raise ValueError(f"이미 허용된 키입니다. 지문은 {fp}입니다.")
    if any(k[0] == name for k in have):
        raise ValueError(f"{name} 이름의 키가 이미 있습니다. 다른 이름을 쓰거나 먼저 remove-signer 로 지워 주세요.")
    _allow(name, ktype, key)
    gone = [p for p in pending() if p.get("key") == key]
    if gone:                                   # 같은 키가 승인을 기다리고 있었으면 그 요청으로 토큰까지 잇는다
        p = gone[0]
        if isinstance(p.get("token_sha256"), str) and HEX64.match(p["token_sha256"]):
            _set_token(name, p["token_sha256"], p.get("account"), fp)
        _save_pending([x for x in pending() if x.get("key") != key])
    publish()
    c.emit("signer_added", "critical", f"서명 키 등록: {name}", f"서버에서 넣었습니다. 지문은 {fp}입니다.",
           principal=name, fingerprint=fp)
    return f"{name} ({fp}) 키를 넣었습니다. 이제 이 키로 서명한 커밋이 배포됩니다."


def in_scope(req):
    """그 계정에 보이는 저장소의 스택인가(admin 은 전부). API 서버가 봤더라도 여기서 다시 본다."""
    st = c.load_config()["stacks"].get(req.get("name")) if isinstance(req.get("name"), str) else None
    rec = accts.load().get(req.get("account")) if isinstance(req.get("account"), str) else None
    # 없는 계정은 범위가 정해지지 않은 계정(전부 보임)과 다르다. 앞에서 authorize 가 막지만 여기서도 받지 않는다
    if st and (rec is None or not accts.sees(rec, st.get("repo"))):
        raise ValueError("이 계정에 허용되지 않은 저장소입니다.")


def manage(req):
    """앱의 관리 요청. 요청한 계정이 지금도 admin 인지 여기서 다시 본다(자기 비밀번호·OTP 만 예외).

    계정을 지우거나 역할을 내려 admin 이 하나도 남지 않게 되는 요청은 받지 않는다.
    원격 관리를 꺼 둔 서버에서는 API 서버가 내려놓았더라도 반영하지 않는다(API 서버가 뚫려도 꺼 둔 것은 꺼진 채다).
    믿는 범위를 넓히는 세 가지(서명 키 승인, 저장소 소유자 추가, 보안 설정 끄기)는 서명한 승인을 확인한다.
    """
    op, name = req.get("op"), req.get("name")
    who = req.get("account")
    _, admin_on = c.web_opts()
    mine = op in ("passwd", "set_otp") and name == who      # 자기 비밀번호·OTP: 역할과 무관
    if not admin_on and not mine:
        raise ValueError("원격 관리가 꺼져 있습니다.")
    if mine:
        if who not in accts.load():
            raise ValueError(f"{who} 계정이 없습니다.")
        check_self(req, accts.load()[who])
    else:
        who = authorize(req, "accounts")
    by = f"계정 {who}"
    acc = accts.load()

    def last_admin(n):
        return accts.role_of(acc.get(n)) == "admin" and not any(
            accts.role_of(v) == "admin" for k, v in acc.items() if k != n)

    if op == "set_otp":
        if name != who:
            raise ValueError("OTP는 자기 계정에만 켤 수 있습니다.")
        # API 서버가 코드를 확인했더라도 여기서 다시 맞춰 본다
        return admin.set_otp(name, code=req.get("code") if isinstance(req.get("code"), str) else "",
                             secret=req.get("secret") if isinstance(req.get("secret"), str) else "x", by=by)
    if op == "clear_otp" and name == who:
        raise ValueError("자기 OTP는 지울 수 없습니다.")
    # 자기 비밀번호와 OTP 는 위의 check_self 가 현재 비밀번호를 직접 확인했다.
    # 서명한 승인은 그 일 하나에 묶는다: 비밀번호는 새 해시의 앞 16자까지, OTP 지우기는 그 일만
    if op in ("passwd", "clear_otp") and name != who and (accts.role_of(acc.get(name)) == "admin" or is_approver(name)):
        check_approval(req, "account_reset", reset_target(op, name, req.get("pw")))
    if op in ("add", "passwd"):
        if not accts.valid_pw_record(req.get("pw")):
            raise ValueError("비밀번호 형식이 올바르지 않습니다.")
        pw = {k: req["pw"][k] for k in ("salt", "hash", "n", "r", "p")}
        if op == "add":
            # 계정을 만드는 일(발급)은 서명한 승인으로만 한다. 역할도 승인에 묶는다.
            role = req.get("role")
            if role not in accts.ROLES:
                raise ValueError("역할을 정해 주세요.")
            check_approval(req, "account_add", f"{name}:{role}:{pw['hash'][:16]}")
            return admin.add_account(name, pw=pw, by=by, role=role)
        return admin.passwd(name, pw=pw, by=by)
    if op == "role":
        if name == who or (req.get("role") != "admin" and last_admin(name)):
            raise ValueError("마지막 admin 계정의 역할은 바꿀 수 없습니다." if name != who else "자기 역할은 바꿀 수 없습니다.")
        if req.get("role") == "admin":           # admin 으로 올리는 일은 서명한 승인으로만
            check_approval(req, "account_admin", name)
        return admin.set_role(name, req.get("role"), by=by)
    if op == "clear_otp":
        return admin.clear_otp(name, by=by)
    if op == "remove":
        if name == who or last_admin(name):
            raise ValueError("마지막 admin 계정은 지울 수 없습니다." if name != who else "자기 계정은 지울 수 없습니다.")
        return admin.remove_account(name, by=by)
    if op == "setting":
        key, val = req.get("key"), req.get("value")
        if key == "signer_approval" and val is True:
            return "설정 변경 없음"            # 새 키는 항상 서명 승인을 받는다(0.13). 끌 수 없다
        if key != "require_otp" or not isinstance(val, bool):
            raise ValueError("처리할 수 없는 요청입니다." if key != "signer_approval" else
                             "새 서명 키는 항상 서명한 승인으로 넣습니다. 이 설정은 끌 수 없습니다.")
        if val is False:                       # 느슨하게 바꾸는 일은 서명한 승인이 있어야 한다
            check_approval(req, "setting_off", key)
        cur = accts.site_settings(c.ETC)
        cur["require_otp"] = val
        what = "OTP를 필수로" if val else "OTP를 선택으로"
        c.write_json(f"{c.ETC}/settings.json", cur, 0o644)
        c.emit("settings_changed", "warning", "설정 변경", f"{c.actor(by)} {what} 바꿨습니다.", account=who)
        return "설정 변경"
    if op in ("signer_approve", "signer_reject"):
        fp = req.get("fingerprint")
        if not (isinstance(fp, str) and FP_RE.match(fp)):
            raise ValueError("지문 형식이 올바르지 않습니다.")
        if op == "signer_reject":
            return reject(fp, by, account=who)
        # 서명 키를 늘리는 일이다. 이미 허용된 키로 서명한 승인이 있어야 한다.
        signed = check_approval(req, "signer_approve", fp)
        return approve(fp, by=by, signed=signed, account=who)
    if op == "repos":
        if accts.role_of(acc.get(name)) == "admin" and req.get("repos") is not None:
            raise ValueError("admin 계정은 항상 전체 저장소를 봅니다.")
        return admin.set_repos(name, req.get("repos"), by=by)
    if op == "signer_remove":
        if not (isinstance(name, str) and c.SIGNER_NAME_RE.match(name)):
            raise ValueError("키 이름 형식이 올바르지 않습니다.")
        fp = req.get("fingerprint")            # 0.15.7 앱부터 보낸다. 없으면 이름으로 고른다
        if fp is None:
            return remove_signer(name, by=by, account=who)
        if not (isinstance(fp, str) and FP_RE.match(fp)):
            raise ValueError("지문 형식이 올바르지 않습니다.")
        return remove_signer(fp, by=by, account=who, name=name)
    if op == "gh_token":
        tok = req.get("token")
        if not (isinstance(tok, str) and re.fullmatch(r"(?:ghp_|gho_|ghs_|github_pat_)[A-Za-z0-9_]{20,250}", tok)):
            raise ValueError("토큰 형식이 올바르지 않습니다.")
        tmp = f"{c.GH_TOKEN_FILE}.tmp.{os.getpid()}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(tok + "\n")
        os.replace(tmp, c.GH_TOKEN_FILE)
        fd = os.open(f"{c.STATE}/.repos-refresh", os.O_WRONLY | os.O_CREAT, 0o640)
        os.close(fd)
        c.emit("gh_token_changed", "warning", "GitHub 토큰 교체", f"{c.actor(by)} 토큰을 바꿨습니다.", account=who)
        return "토큰 교체"
    if op in ("owner_add", "owner_remove"):
        o = req.get("owner")
        if not (isinstance(o, str) and c.OWNER_RE.match(o)):
            raise ValueError("소유자 이름 형식이 올바르지 않습니다.")
        cur = c.added_owners()
        low = [x.lower() for x in cur]
        if op == "owner_add":
            check_approval(req, "owner_add", o)
            if o.lower() in [x.lower() for x in c.owners(c.load_config())]:
                raise ValueError(f"{o} 소유자는 이미 있습니다.")
            if len(cur) >= 16:
                raise ValueError("소유자는 16개까지 둘 수 있습니다.")
            cur.append(o)
        else:
            if o.lower() not in low:
                raise ValueError(f"{o} 소유자는 앱에서 추가한 것이 아니라서 여기서 지울 수 없습니다.")
            cur = [x for x in cur if x.lower() != o.lower()]
        c.write_json(f"{c.ETC}/{c.OWNERS_FILE}", cur)
        os.chmod(f"{c.ETC}/{c.OWNERS_FILE}", 0o644)
        fd = os.open(f"{c.STATE}/.repos-refresh", os.O_WRONLY | os.O_CREAT, 0o640)
        os.close(fd)
        c.emit("owners_changed", "warning", "저장소 소유자 " + ("추가" if op == "owner_add" else "삭제"), f"{c.actor(by)} 소유자 {o} 항목을 {'추가' if op == 'owner_add' else '삭제'}했습니다.", account=who)
        return "소유자 변경"
    raise ValueError("처리할 수 없는 요청입니다.")


def main():
    rc_all = 0
    with c.Lock("enroll"):
        try:
            stacks.forget_gone()
        except Exception as e:
            print(f"지운 스택의 정의를 정리하지 못함: {type(e).__name__}: {e}", file=sys.stderr)
        for fn in sorted(os.listdir(ENROLL)) if os.path.isdir(ENROLL) else []:
            if not fn.endswith(".json") or fn.startswith("."):
                continue
            path = os.path.join(ENROLL, fn)
            action = req = None
            try:
                req = read_request(path)
                action = req.get("action") if isinstance(req, dict) else None
                if action == "stack_add":
                    authorize(req, "stacks")
                    check_approval(req, "stack_add", stacks.add_target(req))
                    stacks.add(req)
                elif action == "stack_remove":
                    authorize(req, "stacks")
                    check_approval(req, "stack_remove", stacks.remove_target(req))
                    stacks.remove(req)
                elif action == "stack_redeploy":
                    authorize(req, "redeploy")
                    in_scope(req)
                    stacks.redeploy(req)
                elif action == "stack_pause":
                    authorize(req, "redeploy")
                    in_scope(req)
                    stacks.pause(req)
                elif action == "stack_resume":
                    authorize(req, "redeploy")
                    in_scope(req)
                    stacks.resume(req)
                elif action == "deploy_approve":
                    authorize(req, "redeploy")     # 그 스택의 승인자인지는 approve 가 본다
                    in_scope(req)
                    stacks.approve(req)
                elif action == "stack_rollback":
                    authorize(req, "stacks")
                    stacks.rollback(req)
                elif action == "history_accept":
                    authorize(req, "redeploy")
                    in_scope(req)
                    stacks.accept_history(req, lambda target: check_approval(req, "history_accept", target))
                elif action == "manage":
                    manage(req)
                elif action == "repos_refresh":
                    # 로그인한 앱이 저장소 목록을 새로 달라고 한 것. 조회는 네트워크가 있는 프로세스가 한다.
                    fd = os.open(f"{c.STATE}/.repos-refresh", os.O_WRONLY | os.O_CREAT, 0o640)
                    os.close(fd)
                elif action == "auth_report":
                    if noisy("otp" if req.get("kind") in ("otp", "otp_locked") else ""):
                        auth_report(req)
                elif action is None:
                    authorize(req, "signer")
                    apply(req)
                else:
                    raise ValueError("알 수 없는 요청입니다.")
                print(f"[{fn}] 처리: {action or 'signer'}")
            except Exception as e:
                rc_all = 1
                print(f"[{fn}] 거부: {type(e).__name__}: {e}", file=sys.stderr)
                if action is None and isinstance(req, dict):
                    # API 서버는 이미 조회 토큰을 내줬다. 거부한 것으로 적어 두어야 그 PC 가 승인을 마냥 기다리지 않는다
                    try:
                        publish(declined=[req])
                    except Exception as e2:
                        print(f"[{fn}] 거부를 적지 못함: {type(e2).__name__}: {e2}", file=sys.stderr)
                # 어느 스택의 요청이었는지 실어 준다(앱과 웹 화면이 자기 요청의 답을 가려낸다)
                nm = req.get("name") if isinstance(req, dict) else None
                on = nm if isinstance(nm, str) and c.NAME_RE.match(nm) else None
                who = req.get("account") if isinstance(req, dict) else None
                who = who if isinstance(who, str) and accts.NAME_RE.match(who) else None
                if not noisy():
                    pass                          # 거부가 쏟아지는 중: 세기만 하고 이벤트는 내지 않는다
                elif action == "manage":
                    c.emit("admin_rejected", "warning", "관리 요청 거부", str(e)[:200], account=who)
                elif action == "deploy_approve":
                    c.emit("approval_rejected", "warning", "승인 요청 거부", str(e)[:200], stack=on, account=who)
                elif action in ("stack_add", "stack_remove", "stack_redeploy", "stack_pause", "stack_resume",
                                "stack_rollback", "history_accept"):
                    c.emit("stack_rejected", "warning", "스택 요청 거부", str(e)[:200], stack=on, account=who)
                elif action is None:
                    pc = req.get("principal") if isinstance(req, dict) else None
                    pc = pc if isinstance(pc, str) and NAME_RE.match(pc) else None
                    c.emit("signer_rejected", "warning", "서명 키 등록 거부" + (f": {pc}" if pc else ""), str(e)[:200],
                           principal=pc, account=who)
            finally:
                c.discard(path)
    return rc_all


if __name__ == "__main__":
    sys.exit(main())
