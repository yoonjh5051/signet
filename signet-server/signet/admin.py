"""관리 명령: 서버에서 root 가 계정을 다룬다.

    signet add-account <이름> [--role <역할>]   계정을 만든다(비밀번호를 두 번 묻는다)
    signet set-role <이름> <역할>  역할을 바꾼다: viewer(조회) · deployer(+키 등록·재배포) · admin(+스택 추가·제외)
    signet set-repos <이름> <소유자/저장소>…   그 계정에 보일 저장소를 정한다(admin 은 늘 전부). --all 이면 전부
    signet passwd <이름>           비밀번호를 바꾼다
    signet set-otp <이름>          OTP 를 켠다(코드를 한 번 확인한 뒤 저장한다). 다시 하면 새 것으로 바꾼다
    signet clear-otp <이름>        OTP 를 끈다
    signet remove-account <이름>   계정을 지운다
    signet list-accounts           계정 목록
    signet confirm-account <이름>  관리 화면에서 만들거나 바꾼 계정을 확인한다(그래야 그 계정으로 새 서명 키가 바로 등록된다)
    signet list-signers            서명 키(허용·대기)와 조회 토큰 목록
    signet add-signer <이름> <공개 키|.pub 파일>   서명 키를 바로 넣는다(첫 키, 또는 앱 없이 넣을 때)
    signet approve-signer <이름|지문>   승인을 기다리는 서명 키를 허락한다
    signet remove-signer <이름|지문>    서명 키를 폐기한다(대기 중인 요청이면 버린다)
    signet revoke-token <기기>     그 기기의 조회 토큰을 폐기한다

    signet init                    서버를 한 번 준비한다(전용 계정, 창구 주소, 프록시에 넣을 설정 안내)
    signet add-stack <이름> <소유자/저장소>   스택을 더한다(배포 키·폴더·설정 파일)
    signet remove-stack <이름>     스택을 설정에서 뺀다
    signet check <이름>            배포하지 않고 미리 본다(권한·서명·compose 정책·.env)
    signet doctor                  서버 상태를 한 번에 점검한다
    signet version                 설치된 버전

같은 일을 관리 화면(직접 만든 웹 앱)에 맡길 수도 있다. 그 화면은 요청을
/var/lib/signet/accounts/requests/ 에 내려놓고, 목록은 /var/lib/signet/accounts/list.json 에서 읽는다.

비밀번호를 표준 입력으로 주면(터미널이 아니면) 한 줄을 읽어 쓴다:  echo '…' | signet add-account alice
계정이 하나라도 있으면 창구가 앱의 등록·로그인 요청을 직접 받는다. 무엇을 할 수 있는지는 계정의 역할이 정한다.
"""
import getpass
import grp
import os
import shutil
import subprocess
import sys

from . import accounts as a
from . import common as c

USAGE = "\n\n".join(__doc__.split("\n\n")[1:3])


def _gid():
    try:
        return grp.getgrnam("signet-ops").gr_gid
    except KeyError:
        return None


def _password():
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    p1 = getpass.getpass("비밀번호: ")
    if p1 != getpass.getpass("비밀번호 확인: "):
        raise ValueError("두 번 입력한 비밀번호가 서로 다릅니다.")
    return p1


def _need(acc, name):
    if name not in acc:
        raise ValueError(f"{name} 계정이 없습니다.")


LIST = f"{c.VAR}/accounts/list.json"        # 관리 화면이 읽는 목록(비밀 값 없음). root 가 쓴다
CLI = "서버 명령"         # 누가 했는지: 사건 설명 끝에 붙는다
WEB = "관리 화면"


def write_list(result=None, path=None):
    """계정 이름과 OTP 상태, 최근 요청의 결과를 적어 둔다. 폴더가 없으면 하지 않는다."""
    if not os.path.isdir(os.path.dirname(LIST)):
        return
    old = c.read_json(LIST, {}) or {}
    recent = [r for r in old.get("recent", []) if isinstance(r, dict)][-19:]
    if result:
        recent.append(result)
    acc = a.load(path)
    c.write_json(LIST, {"updated_at": c.now(), "max": c.limits()["accounts"], "accounts": [
        {"name": n, "role": a.role_of(v), "repos": v.get("repos") if isinstance(v.get("repos"), list) else None, "otp": bool((v.get("otp") or {}).get("secret")),
         "unconfirmed": bool(v.get("unconfirmed")),
         "otp_enabled_at": (v.get("otp") or {}).get("enabled_at"), "created_at": v.get("created_at")}
        for n, v in sorted(acc.items())], "recent": recent}, mode=0o644)


def _commit(acc, path):
    a.save(acc, path, _gid())
    write_list(path=path)


def _mark(rec, by):
    """관리 화면이 만들거나 바꾼 계정은 서버에서 확인하기 전까지 새 서명 키를 바로 등록하지 못한다.

    그 화면이 뚫려도 계정을 만들어 곧바로 서명 키를 넣을 수는 없게 하려는 것이다.
    서버에서 명령으로 한 변경은 확인된 것으로 본다.
    """
    if by == WEB:
        rec["unconfirmed"] = True
    else:
        rec.pop("unconfirmed", None)


def confirm_account(name, path=None):
    acc = a.load(path)
    _need(acc, name)
    if not acc[name].pop("unconfirmed", None):
        return f"{name} 계정은 이미 확인돼 있습니다."
    _commit(acc, path)
    c.emit("account_changed", "warning", f"계정 확인: {name}", "서버에서 확인했습니다.", account=name)
    return f"{name} 계정을 확인했습니다. 이제 이 계정으로 등록하는 서명 키는 OTP 를 확인하면 바로 허락됩니다."


def _role(role):
    if role not in a.ROLES:
        raise ValueError(f"역할은 {', '.join(a.ROLES)} 가운데 하나입니다.")
    return role


def set_role(name, role, path=None, by=CLI, ask=None):
    """ask: 마지막 admin 을 내릴 때 한 번 더 묻는 함수(True 면 진행). 없으면 묻지 않는다."""
    acc = a.load(path)
    _need(acc, name)
    _role(role)
    old = a.role_of(acc[name])
    if old == role and "role" in acc[name]:
        return f"{name} 계정은 이미 {role} 입니다."
    if old == "admin" and role != "admin" and not any(
            a.role_of(v) == "admin" for n, v in acc.items() if n != name):
        if ask and not ask(f"{name} 은 마지막 admin 계정입니다. 내리면 앱에서 스택을 추가·제외할 수 없습니다 "
                           f"(서버에서 signet set-role 로 언제든 되돌릴 수 있습니다). 계속할까요? [y/N] "):
            raise ValueError("취소했습니다.")
    acc[name]["role"] = role
    _mark(acc[name], by)
    _commit(acc, path)
    c.emit("account_changed", "warning", f"역할 변경: {name}", f"{c.actor(by)} 역할을 바꿨습니다({old} → {role}).",
           account=name, role=role)
    return f"{name} 계정의 역할을 {role} 로 바꿨습니다. 로그인해 있던 세션에도 바로 반영됩니다."


def set_repos(name, repos, path=None, by=CLI):
    """이 계정에 보일 저장소를 정한다. repos: "소유자/저장소" 목록, None 이면 전부."""
    acc = a.load(path)
    _need(acc, name)
    if repos is not None:
        if not (isinstance(repos, list) and len(repos) <= 64 and all(isinstance(x, str) and a.REPO_RE.match(x) for x in repos)):
            raise ValueError("저장소 목록 형식 오류")
        repos = sorted({x.lower() for x in repos})
    if repos is None:
        acc[name].pop("repos", None)
    else:
        acc[name]["repos"] = repos
    _commit(acc, path)
    what = "전체" if repos is None else (", ".join(repos) or "없음")
    c.emit("account_changed", "warning", f"저장소 범위 변경: {name}", f"{c.actor(by)} 보이는 저장소를 바꿨습니다({what[:160]}).", account=name)
    return f"{name} 계정에 보이는 저장소: {what}"


def add_account(name, password=None, path=None, pw=None, by=CLI, role=None):
    role = _role(role) if role is not None else a.settings(c.ETC)["default_role"]
    if not isinstance(name, str) or not a.NAME_RE.match(name):
        raise ValueError("아이디는 영문 소문자로 시작하고, 소문자·숫자·마침표·밑줄·하이픈만 쓸 수 있습니다(32자까지).")
    acc = a.load(path)
    if name in acc:
        raise ValueError(f"{name} 계정이 이미 있습니다.")
    cap = c.limits()["accounts"]
    if len(acc) >= cap:
        raise ValueError(f"계정은 {cap}개까지 만들 수 있습니다 (늘리려면 [limits] accounts).")
    if pw is None:
        pw = a.hash_password(_password() if password is None else password)
    acc[name] = {"pw": pw, "otp": None, "role": role, "created_at": c.now()}
    _mark(acc[name], by)
    _commit(acc, path)
    c.emit("account_added", "critical", f"새 계정: {name}", f"{c.actor(by)} 만들었습니다. 역할은 {role}입니다.",
           account=name, role=role)
    return f"{name} 계정을 만들었습니다 (역할 {role}).\nOTP 를 켜려면: signet set-otp {name}"


def passwd(name, password=None, path=None, pw=None, by=CLI):
    acc = a.load(path)
    _need(acc, name)
    acc[name]["pw"] = pw if pw is not None else a.hash_password(_password() if password is None else password)
    _mark(acc[name], by)
    _commit(acc, path)
    c.emit("account_changed", "warning", f"비밀번호 변경: {name}", f"{c.actor(by)} 비밀번호를 바꿨습니다.", account=name)
    return f"{name} 계정의 비밀번호를 바꿨습니다."


def set_otp(name, issuer="signet", code=None, secret=None, path=None, verified=False, by=CLI):
    """verified: 코드 확인을 이미 한 쪽(관리 화면)이 넘긴 키."""
    acc = a.load(path)
    _need(acc, name)
    secret = secret or a.new_secret()
    if not a.SECRET_RE.match(secret):
        raise ValueError("OTP 키 형식이 맞지 않습니다.")
    if not verified:
        if code is None:
            uri = a.otp_uri(name, secret, issuer)
            print(f"인증 앱에 아래 값을 등록해 주세요. 이 화면을 닫으면 다시 볼 수 없습니다.\n  키: {secret}\n  주소: {uri}\n")
            if shutil.which("qrencode"):
                subprocess.run(["qrencode", "-t", "ANSIUTF8", uri], check=False)
            code = input("인증 앱에 표시된 6자리 숫자: ").strip()
        if not a.totp_match(secret, code):
            raise ValueError("코드가 맞지 않아 저장하지 않았습니다. 서버 시각이 맞는지 확인해 주세요.")
    acc[name]["otp"] = {"secret": secret, "enabled_at": c.now()}
    if by == CLI or by == WEB:      # 앱에서 자기 OTP 를 켠 것은 확인 표시를 건드리지 않는다
        _mark(acc[name], by)
    _commit(acc, path)
    c.emit("account_changed", "warning", f"OTP 켜짐: {name}", f"{c.actor(by)} OTP를 켰습니다.", account=name)
    return f"{name} 계정의 OTP 를 켰습니다."


def clear_otp(name, path=None, by=CLI):
    acc = a.load(path)
    _need(acc, name)
    acc[name]["otp"] = None
    _mark(acc[name], by)
    _commit(acc, path)
    c.emit("account_changed", "warning", f"OTP 꺼짐: {name}", f"{c.actor(by)} OTP를 껐습니다.", account=name)
    return f"{name} 계정의 OTP 를 껐습니다. 이제 비밀번호만으로 로그인됩니다."


def remove_account(name, path=None, by=CLI):
    acc = a.load(path)
    _need(acc, name)
    del acc[name]
    _commit(acc, path)
    c.emit("account_removed", "warning", f"계정 삭제: {name}", f"{c.actor(by)} 계정을 삭제했습니다.", account=name)
    return f"{name} 계정을 삭제했습니다." + ("" if acc else "\n남은 계정이 없습니다. 앱에서는 로그인과 키 등록을 할 수 없습니다.")


def list_accounts(path=None):
    acc = a.load(path)
    if not acc:
        return "계정이 없습니다. 만들려면: signet add-account <이름>"
    return "\n".join(f"{n:<20} {a.role_of(v):<9} OTP {'켜짐' if (v.get('otp') or {}).get('secret') else '꺼짐'}"
                     f"   만든 날 {str(v.get('created_at', ''))[:10]}" for n, v in sorted(acc.items()))


REQUEST_ACTIONS = ("account_add", "account_passwd", "account_set_otp", "account_clear_otp", "account_remove",
                   "account_set_role")


def apply_request(req):
    """관리 화면이 내려놓은 요청. 그 화면이 로그인한 사람을 확인했다고 보고, 값만 다시 검사한다.

    비밀번호는 화면 쪽이 scrypt 로 계산한 해시로 받는다(원문은 이 서버의 파일에 닿지 않는다).
    OTP 키는 화면 쪽이 코드로 확인을 마친 것을 받는다.
    """
    action, name = req.get("action"), req.get("name")
    if not isinstance(name, str) or not a.NAME_RE.match(name):
        raise ValueError("아이디 형식이 맞지 않습니다.")
    by = WEB
    if action in ("account_add", "account_passwd"):
        if not a.valid_pw_record(req.get("pw")):
            raise ValueError("비밀번호를 받지 못했습니다. 다시 시도해 주세요.")
        pw = {k: req["pw"][k] for k in ("salt", "hash", "n", "r", "p")}
        if action == "account_passwd":
            return passwd(name, pw=pw, by=by)
        # 화면이 실어 보낸 역할은 서버가 [accounts] web_roles = true 를 적었을 때만 쓴다. 아니면 default_role.
        # 그 화면이 뚫려도 admin 계정을 만들지는 못하게 하려는 것이다.
        role = req.get("role") if a.settings(c.ETC)["web_roles"] and req.get("role") in a.ROLES else None
        return add_account(name, pw=pw, by=by, role=role)
    if action == "account_set_role":
        if not a.settings(c.ETC)["web_roles"]:
            raise ValueError("관리 화면에서 역할을 바꾸는 것은 꺼져 있습니다. 켜려면 projects.toml 에 [accounts] web_roles = true")
        return set_role(name, req.get("role"), by=by)
    if action == "account_set_otp":
        if not isinstance(req.get("secret"), str):
            raise ValueError("OTP 키 형식이 맞지 않습니다.")
        return set_otp(name, secret=req["secret"], verified=True, by=by)
    if action == "account_clear_otp":
        return clear_otp(name, by=by)
    if action == "account_remove":
        return remove_account(name, by=by)
    raise ValueError("처리할 수 없는 요청입니다.")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    from . import enroll, setup   # enroll 이 이 모듈을 쓰므로 여기서 들인다
    cmds = {"add-account": add_account, "passwd": passwd, "set-otp": set_otp,
            "clear-otp": clear_otp, "remove-account": remove_account, "confirm-account": confirm_account,
            "approve-signer": enroll.approve, "remove-signer": enroll.remove_signer,
            "revoke-token": enroll.revoke_token}
    if argv and argv[0] in setup.COMMANDS:
        if os.geteuid() != 0:
            print("root 로 실행해 주세요. (sudo signet …)", file=sys.stderr)
            return 1
        try:
            return setup.run(argv[0], argv[1:])
        except (ValueError, OSError, EOFError, KeyboardInterrupt) as e:
            print(str(e) if str(e) else "\n취소했습니다.", file=sys.stderr)
            return 1
    if argv == ["version"]:
        ver = c.read_json("/usr/local/lib/signet/VERSION.json", {}) or {}
        print(f"signet {ver.get('version') or '?'} ({(ver.get('commit') or '?')[:12]}"
              f"{', 커밋하지 않은 변경 포함' if ver.get('dirty') else ''})")
        return 0
    if argv == ["list-accounts"]:
        print(list_accounts())
        return 0
    if argv == ["list-signers"]:
        print(enroll.list_signers())
        return 0
    if argv[:1] == ["add-signer"] and len(argv) >= 3:
        if os.geteuid() != 0:
            print("root 로 실행해 주세요. (sudo signet …)", file=sys.stderr)
            return 1
        try:
            print(enroll.add_signer(argv[1], " ".join(argv[2:])))    # 공개 키 한 줄을 따옴표 없이 줘도 받는다
        except (ValueError, OSError) as e:
            print(str(e), file=sys.stderr)
            return 1
        return 0
    if argv[:1] == ["set-repos"] and len(argv) >= 3:
        if os.geteuid() != 0:
            print("root 로 실행해 주세요. (sudo signet …)", file=sys.stderr)
            return 1
        try:
            print(set_repos(argv[1], None if argv[2:] == ["--all"] else argv[2:]))
        except (ValueError, OSError) as e:
            print(str(e), file=sys.stderr)
            return 1
        return 0
    if argv[:1] == ["set-role"] or (argv[:1] == ["add-account"] and len(argv) > 2):
        if os.geteuid() != 0:
            print("root 로 실행해 주세요. (sudo signet …)", file=sys.stderr)
            return 1
        try:
            if argv[0] == "set-role" and len(argv) == 3:
                ask = (lambda q: input(q).strip().lower() == "y") if sys.stdin.isatty() else None
                print(set_role(argv[1], argv[2], ask=ask))
            elif argv[0] == "add-account" and len(argv) == 4 and argv[2] == "--role":
                print(add_account(argv[1], role=_role(argv[3])))
            else:
                print("사용법:\n" + USAGE, file=sys.stderr)
                return 2
        except (ValueError, OSError, EOFError, KeyboardInterrupt) as e:
            print(str(e) if str(e) else "\n취소했습니다.", file=sys.stderr)
            return 1
        return 0
    if len(argv) != 2 or argv[0] not in cmds:
        print("사용법:\n" + USAGE, file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("root 로 실행해 주세요. (sudo signet …)", file=sys.stderr)
        return 1
    try:
        print(cmds[argv[0]](argv[1]))
    except (ValueError, OSError, EOFError, KeyboardInterrupt) as e:
        print(str(e) if str(e) else "\n취소했습니다.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
