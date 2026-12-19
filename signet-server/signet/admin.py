"""관리 명령: 서버에서 root 가 계정을 다룬다.

    signet add-account <이름>      계정을 만든다(비밀번호를 두 번 묻는다)
    signet passwd <이름>           비밀번호를 바꾼다
    signet set-otp <이름>          OTP 를 켠다(코드를 한 번 확인한 뒤 저장한다). 다시 하면 새 것으로 바꾼다
    signet clear-otp <이름>        OTP 를 끈다
    signet remove-account <이름>   계정을 지운다
    signet list-accounts           계정 목록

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
        raise ValueError("두 번 입력한 비밀번호가 다르다")
    return p1


def _need(acc, name):
    if name not in acc:
        raise ValueError(f"그런 계정이 없다: {name}")


def add_account(name, password=None, path=None):
    if not a.NAME_RE.match(name):
        raise ValueError("이름은 소문자로 시작하고 소문자·숫자·._- 만, 32자까지")
    acc = a.load(path)
    if name in acc:
        raise ValueError(f"이미 있는 계정: {name} (비밀번호는 signet passwd {name})")
    acc[name] = {"pw": a.hash_password(_password() if password is None else password),
                 "otp": None, "created_at": c.now()}
    a.save(acc, path, _gid())
    c.emit("account_added", "critical", f"계정 추가: {name}", "서버에서 명령으로 만듦", account=name)
    return f"계정을 만들었다: {name}\nOTP 를 켜려면: signet set-otp {name}"


def passwd(name, password=None, path=None):
    acc = a.load(path)
    _need(acc, name)
    acc[name]["pw"] = a.hash_password(_password() if password is None else password)
    a.save(acc, path, _gid())
    c.emit("account_changed", "warning", f"비밀번호 변경: {name}", "서버에서 명령으로 바꿈", account=name)
    return f"비밀번호를 바꿨다: {name}"


def set_otp(name, issuer="signet", code=None, secret=None, path=None):
    acc = a.load(path)
    _need(acc, name)
    secret = secret or a.new_secret()
    if code is None:
        uri = a.otp_uri(name, secret, issuer)
        print(f"인증 앱에 등록할 값 (이 화면을 닫으면 다시 볼 수 없다)\n  키: {secret}\n  주소: {uri}\n")
        if shutil.which("qrencode"):
            subprocess.run(["qrencode", "-t", "ANSIUTF8", uri], check=False)
        code = input("인증 앱에 나온 6자리 코드: ").strip()
    if not a.totp_match(secret, code):
        raise ValueError("코드가 맞지 않다. 저장하지 않았다 (서버 시각이 맞는지 확인)")
    acc[name]["otp"] = {"secret": secret, "enabled_at": c.now()}
    a.save(acc, path, _gid())
    c.emit("account_changed", "warning", f"OTP 등록: {name}", "서버에서 명령으로 켬", account=name)
    return f"OTP 를 켰다: {name}"


def clear_otp(name, path=None):
    acc = a.load(path)
    _need(acc, name)
    acc[name]["otp"] = None
    a.save(acc, path, _gid())
    c.emit("account_changed", "warning", f"OTP 해제: {name}", "서버에서 명령으로 끔", account=name)
    return f"OTP 를 껐다: {name} (이 계정으로는 스택을 관리할 수 없다)"


def remove_account(name, path=None):
    acc = a.load(path)
    _need(acc, name)
    del acc[name]
    a.save(acc, path, _gid())
    c.emit("account_removed", "warning", f"계정 삭제: {name}", "서버에서 명령으로 지움", account=name)
    return f"계정을 지웠다: {name}" + ("" if acc else "\n계정이 없으므로 창구는 조회만 받는다.")


def list_accounts(path=None):
    acc = a.load(path)
    if not acc:
        return "계정이 없다. 만들려면: signet add-account <이름>"
    return "\n".join(f"{n:<20} OTP {'켜짐' if (v.get('otp') or {}).get('secret') else '꺼짐'}"
                     f"   만든 날 {str(v.get('created_at', ''))[:10]}" for n, v in sorted(acc.items()))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmds = {"add-account": add_account, "passwd": passwd, "set-otp": set_otp,
            "clear-otp": clear_otp, "remove-account": remove_account}
    if argv == ["list-accounts"]:
        print(list_accounts())
        return 0
    if len(argv) != 2 or argv[0] not in cmds:
        print("사용법:\n" + USAGE, file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("root 로 실행해야 한다", file=sys.stderr)
        return 1
    try:
        print(cmds[argv[0]](argv[1]))
    except (ValueError, OSError, EOFError, KeyboardInterrupt) as e:
        print(f"실패: {e}" if str(e) else "\n취소", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
