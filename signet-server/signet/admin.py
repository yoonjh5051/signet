"""관리 명령: 서버에서 root 가 계정을 다룬다.

    signet add-account <이름>      계정을 만든다(비밀번호를 두 번 묻는다)
    signet passwd <이름>           비밀번호를 바꾼다
    signet set-otp <이름>          OTP 를 켠다(코드를 한 번 확인한 뒤 저장한다). 다시 하면 새 것으로 바꾼다
    signet clear-otp <이름>        OTP 를 끈다
    signet remove-account <이름>   계정을 지운다
    signet list-accounts           계정 목록
    signet setup-edge --check      도메인 연결에 쓸 Caddy 가 있는지 살펴본다
    signet setup-edge <도메인>     Caddy 를 띄우고 도메인 연결을 준비한다

같은 일을 관리 화면(직접 만든 웹 앱)에 맡길 수도 있다. 그 화면은 요청을
/var/lib/signet/accounts/requests/ 에 내려놓고, 목록은 /var/lib/signet/accounts/list.json 에서 읽는다.

비밀번호를 표준 입력으로 주면(터미널이 아니면) 한 줄을 읽어 쓴다:  echo '…' | signet add-account alice
계정이 하나라도 있으면 창구가 앱의 등록·로그인 요청을 직접 받는다. 스택 관리는 OTP 를 켠 계정만 할 수 있다.
"""
import getpass
import grp
import os
import shutil
import subprocess
import sys

from . import accounts as a
from . import common as c

USAGE = __doc__.split("\n\n")[1]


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
CLI = "서버에서 명령으로"         # 누가 했는지: 사건 설명의 주어
WEB = "관리자가"


def write_list(result=None, path=None):
    """계정 이름과 OTP 상태, 최근 요청의 결과를 적어 둔다. 폴더가 없으면 하지 않는다."""
    if not os.path.isdir(os.path.dirname(LIST)):
        return
    old = c.read_json(LIST, {}) or {}
    recent = [r for r in old.get("recent", []) if isinstance(r, dict)][-19:]
    if result:
        recent.append(result)
    acc = a.load(path)
    c.write_json(LIST, {"updated_at": c.now(), "max": a.MAX_ACCOUNTS, "accounts": [
        {"name": n, "otp": bool((v.get("otp") or {}).get("secret")),
         "otp_enabled_at": (v.get("otp") or {}).get("enabled_at"), "created_at": v.get("created_at")}
        for n, v in sorted(acc.items())], "recent": recent}, mode=0o644)


def _commit(acc, path):
    a.save(acc, path, _gid())
    write_list(path=path)


def add_account(name, password=None, path=None, pw=None, by=CLI):
    if not isinstance(name, str) or not a.NAME_RE.match(name):
        raise ValueError("아이디는 영문 소문자로 시작하고, 소문자·숫자·마침표·밑줄·하이픈만 쓸 수 있습니다(32자까지).")
    acc = a.load(path)
    if name in acc:
        raise ValueError(f"{name} 계정이 이미 있습니다.")
    if len(acc) >= a.MAX_ACCOUNTS:
        raise ValueError(f"계정은 {a.MAX_ACCOUNTS}개까지 만들 수 있습니다.")
    if pw is None:
        pw = a.hash_password(_password() if password is None else password)
    acc[name] = {"pw": pw, "otp": None, "created_at": c.now()}
    _commit(acc, path)
    c.emit("account_added", "critical", f"새 계정: {name}", f"{by} {name} 계정을 만들었습니다.", account=name)
    return f"{name} 계정을 만들었습니다.\nOTP 를 켜려면: signet set-otp {name}"


def passwd(name, password=None, path=None, pw=None, by=CLI):
    acc = a.load(path)
    _need(acc, name)
    acc[name]["pw"] = pw if pw is not None else a.hash_password(_password() if password is None else password)
    _commit(acc, path)
    c.emit("account_changed", "warning", f"비밀번호 변경: {name}", f"{by} {name} 계정의 비밀번호를 바꿨습니다.", account=name)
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
    _commit(acc, path)
    c.emit("account_changed", "warning", f"OTP 켜짐: {name}", f"{by} {name} 계정의 OTP 를 켰습니다.", account=name)
    return f"{name} 계정의 OTP 를 켰습니다."


def clear_otp(name, path=None, by=CLI):
    acc = a.load(path)
    _need(acc, name)
    acc[name]["otp"] = None
    _commit(acc, path)
    c.emit("account_changed", "warning", f"OTP 꺼짐: {name}", f"{by} {name} 계정의 OTP 를 껐습니다.", account=name)
    return f"{name} 계정의 OTP 를 껐습니다. 이제 비밀번호만으로 로그인됩니다."


def remove_account(name, path=None, by=CLI):
    acc = a.load(path)
    _need(acc, name)
    del acc[name]
    _commit(acc, path)
    c.emit("account_removed", "warning", f"계정 삭제: {name}", f"{by} {name} 계정을 삭제했습니다.", account=name)
    return f"{name} 계정을 삭제했습니다." + ("" if acc else "\n남은 계정이 없습니다. 앱에서는 로그인과 키 등록을 할 수 없습니다.")


def list_accounts(path=None):
    acc = a.load(path)
    if not acc:
        return "계정이 없습니다. 만들려면: signet add-account <이름>"
    return "\n".join(f"{n:<20} OTP {'켜짐' if (v.get('otp') or {}).get('secret') else '꺼짐'}"
                     f"   만든 날 {str(v.get('created_at', ''))[:10]}" for n, v in sorted(acc.items()))


REQUEST_ACTIONS = ("account_add", "account_passwd", "account_set_otp", "account_clear_otp", "account_remove")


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
        return (add_account if action == "account_add" else passwd)(name, pw=pw, by=by)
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
    cmds = {"add-account": add_account, "passwd": passwd, "set-otp": set_otp,
            "clear-otp": clear_otp, "remove-account": remove_account}
    if argv[:1] == ["setup-edge"]:
        from . import setup_edge
        return setup_edge.main(argv[1:])
    if argv == ["list-accounts"]:
        print(list_accounts())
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
