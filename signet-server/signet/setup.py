"""서버 준비와 스택 관리: 설치 뒤에 손으로 하던 일을 명령으로 묶는다. 관리 명령(admin)이 부른다(root).

    signet init [--proxy host|container|none] [--proxy-ip <주소>] [--listen <주소:포트>] [--domain <이름>]
        서버를 한 번 준비한다. 배포 전용 계정(signet-deploy)을 만들고, API 서버가 듣는 주소와 믿을 프록시,
        systemd 의 허용 주소를 맞춰 적고, 프록시에 붙여 넣을 설정을 보여 준다. 프록시는 건드리지 않는다.
    signet add-stack <이름> <소유자/저장소> [--branch main] [--dir <폴더>] [--url <주소>] [--ci <워크플로>] [--enforce]
                     [--host <호스트[:SSH 포트]>] [--proxy-network <네트워크>]
        스택을 더한다. 배포 키, 배포 폴더(전용 계정 소유), 빈 .env, /etc/signet/stacks.d/<이름>.toml 을 만든다.
        --host 는 저장소가 GitHub 밖(Gitea, Forgejo, GitLab 등)에 있을 때 적는다. --ci 와 같이 쓸 수 없다.
        --proxy-network 는 프록시가 docker 컨테이너일 때, 함께 쓸 네트워크를 그 스택에 허용한다.
    signet remove-stack <이름> [--down | --purge]
        스택을 설정에서 뺀다(감시·배포를 멈춘다). 폴더와 컨테이너는 그대로다.
    signet check <이름>
        배포하지 않고 미리 본다: 설정·권한·서명·compose 정책·.env 에 빠진 변수. 정책에 걸리면 고칠 줄과 허용하는 명령을 보여 준다.
    signet allow <이름> [<항목> <값>…] [--remove]
        compose 정책에서 그 스택에 허용할 것을 더하거나 뺀다. 항목을 적지 않으면 지금 허용한 것을 보여 준다.
    signet doctor
        서버의 상태를 한 번에 점검한다(유닛, API 서버 주소, 배포 키, GitHub 토큰, docker, 계정, 스택별 권한).

프록시 설정·방화벽·GitHub 은 건드리지 않는다. 무엇을 해야 하는지만 보여 준다.
"""
import argparse
import ipaddress
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import time
import tomllib

from . import common as c

DEPLOY_USER = "signet-deploy"
DROPIN = "/etc/systemd/system/signet-ops.service.d/local.conf"
UNITS = ("signet-watch.timer", "signet-verify.path", "signet-deploy.timer", "signet-collect.timer",
         "signet-enroll.path", "signet-repos.path", "signet-ops.service", "signet-notify.timer")
ENV_NAME = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
ENV_OFF = re.compile(r"^\s*#+\s*(?:export\s+)?([A-Z_][A-Z0-9_]*)\s*=")          # 예시에서 # 으로 꺼 둔 이름(설명 텍스트와 섞이지 않게 대문자만)
ENV_BLANK = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:''|\"\")?(?:\s+#.*|\s*)$")
PATH_ENV = {"PATH": c.GIT_ENV["PATH"]}


class Fail(ValueError):
    pass


# ── 설정 파일 고치기 ─────────────────────────────────────────────

def value_end(lines, i):
    """i 번째 줄에서 시작한 `키 = 값` 이 끝나는 줄. 배열과 여러 줄 문자열은 여러 줄에 걸친다."""
    for j in range(i, len(lines)):
        try:
            tomllib.loads("\n".join(lines[i:j + 1]))
            return j
        except tomllib.TOMLDecodeError:
            pass
    return i


def set_key(text, table, key, literal):
    """TOML 글에서 [table] 의 key 를 literal 로 바꾼다(없으면 표 헤더 바로 아래에 넣는다, 표가 없으면 끝에 더한다).

    주석과 나머지 줄은 그대로 둔다. 여러 줄에 걸친 값은 통째로 바꾼다(그 안의 주석은 사라진다).
    """
    lines = text.split("\n")
    head = next((i for i, ln in enumerate(lines) if re.match(rf"^\s*\[\s*{re.escape(table)}\s*\]\s*(#.*)?$", ln)), None)
    if head is None:
        return text.rstrip("\n") + f"\n\n[{table}]\n{key} = {literal}\n"
    i = head + 1
    while i < len(lines) and not re.match(r"^\s*\[", lines[i]):
        last = value_end(lines, i)
        if re.match(rf"^\s*{re.escape(key)}\s*=", lines[i]):
            m = re.search(r"\s+#.*$", lines[i]) if last == i else None      # 같은 줄의 주석은 남긴다
            lines[i:last + 1] = [f"{key} = {literal}" + (m.group(0) if m and '"' not in m.group(0) else "")]
            return "\n".join(lines)
        i = last + 1
    lines.insert(head + 1, f"{key} = {literal}")
    return "\n".join(lines)


def write_text(path, text):
    """설정 파일을 통째로 바꿔 쓴다. 감시(signet 계정)가 읽어야 하므로 644 다."""
    tmp = path + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def write_config(text):
    tomllib.loads(text)                                    # 깨진 설정은 쓰지 않는다
    path = f"{c.ETC}/projects.toml"
    if os.path.exists(path):
        shutil.copy2(path, f"{path}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    write_text(path, text)


def tq(s):
    return json.dumps(s, ensure_ascii=False)               # TOML 의 기본 문자열은 JSON 문자열과 같은 형식이다


# ── init ─────────────────────────────────────────────────────────

def ensure_user(name=DEPLOY_USER):
    try:
        pwd.getpwnam(name)
        return False
    except KeyError:
        pass
    rc, _, err = c.run(["useradd", "--system", "--shell", "/usr/sbin/nologin", "--home-dir", "/nonexistent",
                        "--no-create-home", name], env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}, timeout=30)
    if rc != 0:
        raise Fail(f"계정 {name} 을 만들지 못했습니다: {err.strip()[:200]}")
    return True


def docker_gateway(ip):
    """그 주소가 속한 docker 네트워크의 게이트웨이(호스트 쪽 주소). 찾지 못하면 None"""
    rc, out, _ = c.run(["docker", "network", "ls", "-q"], env=PATH_ENV, timeout=20)
    if rc != 0:
        return None
    rc, out, _ = c.run(["docker", "network", "inspect", *out.split()], env=PATH_ENV, timeout=20)
    try:
        nets = json.loads(out) if rc == 0 else []
        addr = ipaddress.ip_address(ip)
        for n in nets:
            for conf in (n.get("IPAM") or {}).get("Config") or []:
                if conf.get("Gateway") and addr in ipaddress.ip_network(conf.get("Subnet", ""), strict=False):
                    return conf["Gateway"]
    except ValueError:
        pass
    return None


def proxy_help(listen, domain):
    host = domain or "signet.example.com"
    return f"""프록시에 붙여 넣을 설정 (signet 은 프록시를 건드리지 않습니다)

  Caddy:
    {host} {{
        handle /ops/* {{
            reverse_proxy {listen}
        }}
    }}

  nginx:
    location /ops/ {{
        proxy_pass http://{listen};
        proxy_set_header X-Forwarded-For $remote_addr;
    }}

  프록시는 X-Forwarded-For 를 받은 값에 덧붙이지 말고 접속한 주소로 덮어써야 합니다(Caddy 는 기본이 그렇습니다).

  프록시에서 경로를 골라서만 넘긴다면, 조회(GET /ops/v1/*) 말고도 쓰는 기능에 맞춰 아래를 넘겨야 합니다.
    앱의 서명 키 등록   POST /ops/v1/signers, /ops/v1/signers/check
    앱의 로그인         POST /ops/v1/session, /ops/v1/session/end   (아래 요청은 모두 이것이 먼저입니다)
    스택 추가·제외      POST /ops/v1/stacks, /ops/v1/stacks/remove
    재배포             POST /ops/v1/stacks/redeploy
    일시정지·재개      POST /ops/v1/stacks/pause, /ops/v1/stacks/resume
    웹 화면([ops] web)  GET /ops/ui/*,  POST /ops/v1/web/login, /ops/v1/web/logout
    승인·되돌리기      POST /ops/v1/deploys/approve, /ops/v1/stacks/rollback
    이력 이어 받기      POST /ops/v1/stacks/accept-history
    앱의 관리          GET·POST /ops/v1/manage/*
  웹 화면은 HTTPS 로만 쓸 수 있습니다(세션 쿠키가 Secure 입니다)."""


def valid_listen(v):
    host, _, port = v.rpartition(":")
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return bool(re.fullmatch(r"[0-9]{1,5}", port)) and 0 < int(port) < 65536


def init(argv):
    ap = argparse.ArgumentParser(prog="signet init")
    ap.add_argument("--proxy", choices=("host", "container", "none"))
    ap.add_argument("--proxy-ip")
    ap.add_argument("--listen")
    ap.add_argument("--domain")
    ap.add_argument("--admin", help="첫 관리자 계정의 아이디(물어볼 수 없을 때. 기본 admin)")
    a = ap.parse_args(argv)
    tty = sys.stdin.isatty()
    out = []
    if not a.proxy:
        if not tty:
            raise Fail("--proxy host|container|none 을 적어 주세요.\n"
                       "  host: 이 서버에서 직접 도는 프록시 · container: docker 컨테이너인 프록시 · none: 프록시 없음(서버 안에서만 조회)")
        ans = input("리버스 프록시는 어디에 있습니까? [1] 이 서버에서 직접  [2] docker 컨테이너  [3] 없음 : ").strip()
        a.proxy = {"1": "host", "2": "container", "3": "none"}.get(ans)
        if not a.proxy:
            raise Fail("1, 2, 3 중에서 골라 주세요.")
    if a.proxy == "container":
        if not a.proxy_ip and tty:
            a.proxy_ip = input("프록시 컨테이너의 고정 주소(예: 172.20.0.5): ").strip()
        try:
            ipaddress.IPv4Address(a.proxy_ip or "")        # API 서버는 IPv4 로만 듣는다
        except ValueError:
            raise Fail("--proxy-ip 에 프록시 컨테이너의 고정 IPv4 주소를 적어 주세요. 주소가 재시작마다 바뀌면 "
                       "compose 의 networks.<이름>.ipv4_address 로 고정합니다.") from None
        if not a.listen:
            gw = docker_gateway(a.proxy_ip)
            if not gw:
                raise Fail(f"{a.proxy_ip} 가 속한 docker 네트워크를 찾지 못했습니다. --listen <게이트웨이 주소>:3300 을 적어 주세요.")
            a.listen = f"{gw}:3300"
    else:
        a.listen = a.listen or "127.0.0.1:3300"
    if not valid_listen(a.listen):
        raise Fail("--listen 은 <IPv4 주소>:<포트> 형식입니다(예: 127.0.0.1:3300). API 서버는 IPv6 로 듣지 않습니다.")

    if ensure_user():
        out.append(f"배포 전용 계정 {DEPLOY_USER} 을 만들었습니다(로그인할 수 없음).")

    path = f"{c.ETC}/projects.toml"
    with open(path, encoding="utf-8") as f:
        old = f.read()
    text = set_key(old, "ops", "listen", tq(a.listen))
    proxies = [a.proxy_ip] if a.proxy == "container" else []
    if proxies or "trusted_proxies" in (tomllib.loads(old).get("ops") or {}):
        text = set_key(text, "ops", "trusted_proxies", json.dumps(proxies))
    if tomllib.loads(text) != tomllib.loads(old):
        write_config(text)
        out.append(f"API 서버 주소 {a.listen}" + (f", 믿을 프록시 {a.proxy_ip}" if proxies else "") + f" 를 {path} 에 적었습니다.")

    if a.proxy == "container":                             # API 서버는 기본으로 이 서버 안에서 오는 요청만 받는다
        want = f"IPAddressAllow={a.proxy_ip}"
        try:
            with open(DROPIN, encoding="utf-8") as f:
                cur = f.read()
        except OSError:
            cur = ""
        if want not in cur.split("\n"):
            keep = [ln for ln in cur.split("\n") if ln and not ln.startswith("IPAddressAllow=") and ln != "[Service]"]
            os.makedirs(os.path.dirname(DROPIN), mode=0o755, exist_ok=True)
            with open(DROPIN, "w", encoding="utf-8") as f:
                f.write("\n".join(["[Service]", want, *keep]) + "\n")
            c.run(["systemctl", "daemon-reload"], env=PATH_ENV, timeout=60)
            out.append(f"API 서버가 {a.proxy_ip} 에서 오는 요청만 받도록 했습니다 ({DROPIN}).")
        if shutil.which("ufw"):
            host, port = a.listen.rsplit(":", 1)
            out.append(f"방화벽(ufw)을 쓰면 이 규칙이 필요합니다:\n"
                       f"  sudo ufw allow from {a.proxy_ip} to {host} port {port} proto tcp")
    c.run(["systemctl", "try-restart", "signet-ops.service"], env=PATH_ENV, timeout=60)

    if a.proxy != "none":
        out.append(proxy_help(a.listen, a.domain))
    from . import accounts as acc
    try:
        have = acc.load()
    except Exception:
        have = {}
    if not have:
        # 첫 관리자 계정. 이 계정으로 앱에 로그인해 나머지(OTP·서명 키·계정·GitHub·스택)를 한다.
        import secrets
        from . import admin
        if tty:
            print("\n첫 관리자 계정을 만듭니다. 앱에서 이 계정으로 로그인합니다.")
            name = input("아이디 [admin]: ").strip() or "admin"
            admin.locked(admin.ask_account(name, "admin"))     # 비밀번호는 두 번 물어 받는다
            out.append(f"관리자 계정 {name} 을 만들었습니다.")
        else:
            name, pw = a.admin or "admin", secrets.token_urlsafe(12)
            admin.locked(lambda: admin.add_account(name, pw, role="admin"))
            out.append("관리자 계정을 만들었습니다. 비밀번호는 지금만 보입니다.\n"
                       f"  아이디    {name}\n  비밀번호  {pw}")
        out.append("앱에서 이 계정으로 로그인해 OTP 를 켜고 이 PC 의 서명 키를 등록하세요. 첫 키는 승인 없이 들어갑니다.\n"
                   "계정, GitHub 토큰, 스택, 설정도 앱에서 합니다. 웹 화면([ops] web = true)은 보기만 합니다.\n"
                   "  앱 없이 키를 넣으려면: sudo signet add-signer <이름> <공개 키>")
    elif not any(v.get("otp") for v in have.values() if isinstance(v, dict)):
        out.append("OTP 를 켠 계정이 없습니다:  sudo signet set-otp <이름>")
    out.append("이어서:  sudo signet add-stack <이름> <소유자/저장소>   ·   점검은  sudo signet doctor")
    return "\n\n".join(out)


# ── add-stack / remove-stack ─────────────────────────────────────

def add_stack(argv):
    from . import collect, stacks
    ap = argparse.ArgumentParser(prog="signet add-stack")
    ap.add_argument("name")
    ap.add_argument("repo")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--dir")
    ap.add_argument("--url")
    ap.add_argument("--ci")
    ap.add_argument("--host")
    ap.add_argument("--proxy-network")
    ap.add_argument("--enforce", action="store_true")
    a = ap.parse_args(argv)
    if not stacks.NAME_RE.match(a.name):
        raise Fail("스택 이름은 영문 소문자·숫자·하이픈 32자 이내입니다.")
    if not stacks.REPO_RE.match(a.repo) or a.repo.endswith(".git") or ".." in a.repo:
        raise Fail("저장소는 <소유자>/<저장소> 형식입니다.")
    if not stacks.BRANCH_RE.match(a.branch) or ".." in a.branch:
        raise Fail("브랜치 이름이 올바르지 않습니다.")
    if a.url and not collect.URL_RE.match(a.url):        # 수집 프로세스가 이 형식만 앱과 웹 화면에 내보낸다
        raise Fail("--url 은 https:// 로 시작하는 주소입니다.")
    if a.ci and not re.match(r"^[A-Za-z0-9._-]{1,100}\Z", a.ci):
        raise Fail("--ci 는 워크플로 파일 이름입니다(예: ci.yml).")
    if a.host == c.GIT_HOST:
        a.host = None
    if a.host and not (c.HOST_RE.match(a.host) and (":" not in a.host or int(a.host.rsplit(":", 1)[1]) < 65536)):
        raise Fail("--host 는 저장소가 있는 호스트 이름입니다(예: git.example.com, SSH 포트가 다르면 git.example.com:2222).")
    if a.host and a.ci:
        raise Fail("--ci 는 GitHub 저장소에서만 됩니다. --host 와 같이 쓸 수 없습니다.")
    if a.proxy_network is not None:
        allow_value("networks", a.proxy_network)
    cfg = c.load_config(include_removed=True)
    rs = cfg.get("remote_stacks") or {}
    dd = (a.dir or f"{(rs.get('deploy_root') or '/srv').rstrip('/')}/{a.name}").rstrip("/")
    if not dd.startswith("/") or ".." in dd.split("/") or dd in ("", "/etc", "/usr", "/var", "/home", "/root"):
        raise Fail(f"배포 폴더로 쓸 수 없는 경로: {dd}")
    if a.name in cfg["stacks"] or os.path.exists(f"{c.STACKS_D}/{a.name}.toml"):
        raise Fail(f"이미 있는 스택 이름: {a.name}")
    for n, st in cfg["stacks"].items():
        if st["repo"].lower() == a.repo.lower() and st["branch"] == a.branch and not st.get("removed"):
            raise Fail(f"이미 등록된 저장소·브랜치: {n}")
        if st["repo"].lower() == a.repo.lower() and c.stack_host(st) != (a.host or c.GIT_HOST):
            raise Fail(f"{n} 스택이 같은 이름의 저장소를 다른 호스트({c.stack_host(st)})에서 읽고 있습니다.")
        if (st.get("deploy_dir") or "").rstrip("/") == dd:
            raise Fail(f"다른 스택의 배포 폴더와 겹칩니다: {n}")
    user = rs.get("deploy_user") if isinstance(rs.get("deploy_user"), str) else DEPLOY_USER
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        raise Fail(f"배포 전용 계정 {user} 이 없습니다. 먼저  sudo signet init  을 실행해 주세요.") from None

    notes = []
    if not os.path.lexists(dd):
        if not os.path.isdir(os.path.dirname(dd)):
            raise Fail(f"상위 폴더가 없습니다: {os.path.dirname(dd)}")
        os.mkdir(dd, 0o755)
        os.chown(dd, pw.pw_uid, pw.pw_gid)
        os.chmod(dd, 0o755)
    elif os.path.islink(dd) or not os.path.isdir(dd):
        raise Fail(f"배포 폴더가 폴더가 아닙니다: {dd}")
    elif any(fn != ".env" for fn in os.listdir(dd)):
        notes.append(f"배포 폴더 {dd} 에 이미 파일이 있습니다. 첫 배포는 서버에서 한 번 손으로 해야 합니다:\n"
                     f"  sudo /usr/bin/python3 -I -B /usr/local/lib/signet/run.py deploy --stack {a.name} --force")
    env = f"{dd}/.env"
    if not os.path.lexists(env):
        fd = os.open(env, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        os.chown(env, 0, 0)
    try:
        pub = stacks.ensure_watch_key(a.repo)
    except stacks.Rejected as e:
        raise Fail(str(e)) from None

    body = [f"# {a.name}: signet add-stack 으로 만듦 ({c.now()[:10]}). 스택의 항목을 헤더 없이 적는다.",
            f"repo = {tq(a.repo)}", f"branch = {tq(a.branch)}", f"deploy_dir = {tq(dd)}",
            'template = "compose"          # 정해진 절차: 빌드 → 올리기 → 헬스체크 대기',
            f'mode = "{"enforce" if a.enforce else "observe"}"' + ("" if a.enforce else
                                                                    '             # 판정만 기록한다. 배포까지 맡기려면 "enforce"'),
            'require = [".env"]            # 배포 전에 있어야 하는 파일·폴더']
    if a.host:
        body.insert(2, f"host = {tq(a.host)}")
    if a.url:
        body.append(f"url = {tq(a.url)}")
    if a.ci:
        body.append(f"ci_workflow = {tq(a.ci)}")
    body += ["# require_signed = \"all\"      # 마지막 커밋만이 아니라 모든 커밋에 서명을 요구한다",
             "# accept_merges = false       # GitHub 병합 버튼으로 만든 병합 커밋을 받지 않는다(기본은 다시 계산해 같으면 받는다)",
             "# approval = \"merges\"         # GitHub 병합으로 받은 배포만 승인을 기다린다(\"required\" 면 모든 배포)",
             "# rollback = true             # 배포가 실패하면 컨테이너도 이전 이미지로 되돌린다", "",
             "# compose 정책 검사에서 허용한 것.  sudo signet allow " + a.name + " <항목> <값>  으로 더한다."]
    body += ["[allow]", f"networks = [{tq(a.proxy_network)}]", ""] if a.proxy_network else \
            ["# [allow]", '# binds = ["/srv/' + a.name + '-data"]', ""]
    if a.proxy_network and c.run(["docker", "network", "inspect", a.proxy_network], env=PATH_ENV, timeout=20)[0] != 0:
        notes.append(f"docker 네트워크 {a.proxy_network} 를 찾지 못했습니다. 이름을 확인하세요:  docker network ls")
    os.makedirs(c.STACKS_D, mode=0o755, exist_ok=True)
    path = f"{c.STACKS_D}/{a.name}.toml"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        os.chmod(path, 0o644)             # umask 와 상관없이. 감시 프로세스가 읽지 못하면 모든 스택의 감시가 멈춘다
        f.write("\n".join(body))
    stacks.clear_removed(a.name)          # 새 파일을 만든 뒤에 지운다. 앱에서 제외한 스택이면 위에서 실패하고 제외는 그대로다
    try:
        c.load_config()
    except Exception as e:
        os.unlink(path)
        raise Fail(f"설정을 읽지 못해 되돌렸습니다: {e}") from None
    c.emit("stack_added", "critical", f"{a.name} 스택 추가", f"서버에서 {a.repo}의 {a.branch} 브랜치를 추가했습니다.",
           stack=a.name, repo=a.repo, ip="local", deploy_key=pub)
    steps = [f"1. GitHub 에 배포 키를 등록합니다(읽기 전용, 'Allow write access' 는 끕니다).\n"
             f"   https://github.com/{a.repo}/settings/keys/new\n   {pub}",
             f"2. 비밀 값을 적습니다:  sudoedit {env}",
             f"3. 주소를 열려면 프록시 설정에 이 스택의 블록을 직접 적습니다(signet 은 프록시를 건드리지 않습니다).",
             f"4. 미리 확인합니다:  sudo signet check {a.name}"]
    if a.host:      # GitHub 밖의 저장소: 배포 키를 등록할 곳과 호스트 키를 직접 챙긴다
        hn, _, port = a.host.partition(":")
        scan = f"ssh-keyscan {'-p ' + port + ' ' if port else ''}{hn}"
        steps[0] = (f"1. {a.host} 의 {a.repo} 저장소에 이 키를 읽기 전용 배포 키로 등록합니다.\n   {pub}\n"
                    f"   그리고 그 호스트의 SSH 호스트 키를 확인해 더합니다(지문을 그 호스트의 관리 화면이나 관리자에게서 받은 값과 맞춰 봅니다):\n"
                    f"   {scan} | sudo tee -a {c.ETC}/watch/known_hosts\n"
                    f"   ssh-keygen -lf {c.ETC}/watch/known_hosts")
    if not a.enforce:
        steps.append(f'5. 배포를 맡기려면 {path} 의 mode 를 "enforce" 로 바꿉니다.')
    return (f"스택 {a.name} 을 더했습니다.\n  설정  {path}\n  폴더  {dd} (소유자 {user})\n\n남은 일\n" + "\n".join(steps)
            + ("\n\n" + "\n".join(notes) if notes else ""))


def remove_stack(argv):
    from . import stacks
    flags, names = [a for a in argv if a.startswith("--")], [a for a in argv if not a.startswith("--")]
    if len(names) != 1 or not c.NAME_RE.match(names[0]) or len(flags) > 1 or any(f not in ("--down", "--purge") for f in flags):
        raise Fail("사용법: signet remove-stack <이름> [--down | --purge]\n"
                   "  --down   컨테이너도 내립니다(폴더는 둡니다)\n  --purge  컨테이너를 내리고 배포 폴더까지 지웁니다")
    name = names[0]
    cleanup = {"--down": "containers", "--purge": "all"}.get(flags[0] if flags else "", "none")
    cfg = c.load_config(include_removed=True)
    st = cfg["stacks"].get(name)
    path = f"{c.STACKS_D}/{name}.toml"
    if not st or st.get("removed"):
        # 이미 뺀 스택: 정리만 이어서 한다(앱에서 제외했는데 정리가 실패했을 때 등)
        if not st and os.path.exists(path + ".off"):
            with open(path + ".off", "rb") as f:
                st = tomllib.load(f)
        if not st or cleanup == "none":
            raise Fail(f"없는 스택: {name}" if not st else f"{name} 은 이미 뺀 스택입니다. 마무리하려면 --down 이나 --purge 를 붙입니다.")
        stacks.request_cleanup(name, st, cleanup, "서버 명령")
        return f"스택 {name} 의 정리를 맡겼습니다. {stacks.cleanup_words(cleanup)}\n배포 프로세스가 다음 주기(30초 안)에 하고, 결과는 이벤트로 남습니다."
    if os.path.exists(path):
        os.replace(path, path + ".off")
        how = f"{path}.off 로 옮겼습니다(되살리려면 이름을 되돌립니다)."
    elif st.get("managed"):
        with open(f"{c.STACKS_D}/{name}.removed", "w", encoding="utf-8") as f:
            f.write(f"{c.now()} local\n")
        how = "제외 표시를 남겼습니다."
    else:
        raise Fail(f"{name} 은 {c.ETC}/projects.toml 에 적혀 있습니다. 그 파일에서 [stacks.{name}] 을 지워 주세요.")
    stacks.request_cleanup(name, st, cleanup, "서버 명령")
    c.emit("stack_removed", "critical", f"{name} 스택 제외",
           f"서버에서 자동 배포에서 뺐습니다. {stacks.cleanup_words(cleanup)}",
           stack=name, repo=st["repo"], ip="local", cleanup=cleanup)
    tail = (f"폴더 {st.get('deploy_dir')} 와 컨테이너는 그대로입니다." if cleanup == "none"
            else f"{stacks.cleanup_words(cleanup)} 배포 프로세스가 다음 주기(30초 안)에 하고, 결과는 이벤트로 남습니다.")
    return f"스택 {name} 을 뺐습니다. {how}\n{tail}"


# ── check ────────────────────────────────────────────────────────

def env_names(text):
    return {m.group(1) for ln in text.split("\n") if not ln.lstrip().startswith("#") for m in [ENV_NAME.match(ln)] if m}


def env_off(text):
    """예시에서 # 으로 꺼 둔 이름. 켜 둔 줄도 있으면 뺀다."""
    return {m.group(1) for ln in text.split("\n") for m in [ENV_OFF.match(ln)] if m} - env_names(text)


def env_blank(text):
    """값을 비워 둔 이름. 같은 이름이 여럿이면 compose 처럼 마지막 줄을 본다."""
    last = {m.group(1): bool(ENV_BLANK.match(ln)) for ln in text.split("\n") for m in [ENV_NAME.match(ln)] if m}
    return {k for k, blank in last.items() if blank}


def used_ports(projects):
    """이 서버에서 이미 쓰는 포트 번호. projects(이 스택의 compose 프로젝트 이름들)의 컨테이너가 연 것은 뺀다: 다시 만들 때 비워진다."""
    used, mine = set(), set()
    for fn in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(fn, encoding="ascii") as f:
                rows = [ln.split() for ln in f.read().splitlines()[1:]]
        except OSError:
            continue
        used |= {int(r[1].rsplit(":", 1)[1], 16) for r in rows if len(r) > 3 and r[3] == "0A"}      # 0A: 접속을 기다리는 소켓
    rc, out, _ = c.run(["docker", "ps", "--format", '{{.Label "com.docker.compose.project"}}\t{{.Ports}}'], env=PATH_ENV, timeout=20)
    for ln in out.splitlines() if rc == 0 else []:
        who, _, ports = ln.partition("\t")
        (mine if who in projects else used).update(
            n for a, b in re.findall(r":(\d+)(?:-(\d+))?->", ports) for n in range(int(a), int(b or a) + 1))
    return used - mine


def own_projects(name, st, conf):
    """이 스택의 compose 프로젝트 이름들. compose 파일에 name 이 없으면 폴더 이름이 프로젝트 이름이 된다. 새 커밋은 임시
    폴더에서 보므로 conf 의 이름은 지금 도는 것과 다르다. 배포할 때 쓴 이름도 넣는다."""
    from . import deploy
    folder = re.sub(r"[^a-z0-9_-]", "", os.path.basename((st.get("deploy_dir") or "").rstrip("/")).lower()).lstrip("_-")
    return {conf.get("name"), deploy.checked_project(name) or folder} - {None, ""}


def check_policy(name, st, conf, found, allow):
    """정책에 걸린 것마다 고칠 줄을, 끝에는 고칠 수 없을 때 허용하는 명령을 적는다. 반환: 줄들"""
    from . import policy
    taken = used_ports(own_projects(name, st, conf))
    for sv in conf["services"].values():         # 이 compose 가 이미 주소를 정해 연 포트
        for p in (sv.get("ports") or []) if isinstance(sv, dict) else []:
            if isinstance(p, dict) and policy._private_ip(p.get("host_ip")) and str(p.get("published") or "").isdigit():
                taken.add(int(p["published"]))
    out = []
    for f in found:
        out.append("        " + (f.split(" — ")[0] if "허용하려면 allow." in f else f))
        out += ["          " + ln for ln in policy.advice(f, conf, taken)]
    need = {k: [v for v in vals if v not in allow[k]] for k, vals in policy.suggest(found, allow).items()}
    if any(need.values()):
        out.append("      compose 파일을 고칠 수 없을 때만 서버에서 허용합니다")
        out += [f"        sudo signet allow {name} {k} " + " ".join(shlex.quote(v) for v in vals) for k, vals in need.items() if vals]
    return out


# ── allow ────────────────────────────────────────────────────────

ALLOW_HELP = {
    "binds": "배포 폴더 밖의 경로(그 아래 포함)", "ports": '모든 주소에 여는 포트("*" 는 전부)', "networks": "외부 네트워크의 이름",
    "gpus": "GPU 를 쓸 서비스", "cap_add": "더할 권한", "devices": "호스트의 장치", "security_opt": "보안 옵션",
    "host": "호스트의 네트워크·pid 등을 쓸 서비스", "privileged": "호스트의 모든 권한을 줄 서비스"}
ALLOW_FORM = {
    "binds": r"/[^\0\n]*", "devices": r"/dev/[^\0\n]+", "ports": r"\*|[1-9][0-9]{0,4}", "networks": r"[A-Za-z0-9][A-Za-z0-9_.-]*",
    "cap_add": r"[A-Za-z_]+", "security_opt": r"[^\s\0]+", "gpus": r"[A-Za-z0-9._-]+", "host": r"[A-Za-z0-9._-]+",
    "privileged": r"[A-Za-z0-9._-]+"}


def allow_value(key, v):
    if not re.fullmatch(ALLOW_FORM[key], v) or (key in ("binds", "devices") and ".." in v.split("/")) or (key == "ports" and v != "*" and int(v) > 65535):
        raise Fail(f"{key} 에 쓸 수 없는 값: {v}  ({ALLOW_HELP[key]})")


def allow_cmd(argv):
    """스택의 허용 목록을 고친다. 스택이 적힌 파일에 쓰고, 앱에서 추가한 스택은 stacks.d/<이름>.allow 에 따로 쓴다."""
    from . import policy
    drop, args = "--remove" in argv, [a for a in argv if a != "--remove"]
    if not args or len(args) == 2 or (drop and len(args) < 3) or any(a.startswith("--") for a in args):
        raise Fail("사용법: signet allow <이름> [<항목> <값>…] [--remove]\n"
                   + "\n".join(f"  {k:<13} {ALLOW_HELP[k]}" for k in ALLOW_HELP)
                   + "\n항목을 적지 않으면 지금 허용한 것을 보여 줍니다.")
    name = args[0]
    st = c.load_config()["stacks"].get(name)
    if not st:
        raise Fail(f"없는 스택: {name}")
    if len(args) == 1:
        have = {k: v for k, v in policy.read_allow(st).items() if v}
        return "\n".join(f"{k}: {', '.join(v)}" for k, v in have.items()) or f"{name} 에 허용한 것이 없습니다."
    key, vals = args[1], args[2:]
    if key not in ALLOW_HELP:
        raise Fail(f"모르는 항목: {key}  (쓸 수 있는 것: {', '.join(ALLOW_HELP)})")
    if not drop:
        for v in vals:
            allow_value(key, v)
    table = "allow"
    if st.get("managed"):
        path = c.app_allow_path(name)
    elif os.path.exists(f"{c.STACKS_D}/{name}.toml"):
        path = f"{c.STACKS_D}/{name}.toml"
    else:
        path, table = f"{c.ETC}/projects.toml", f"stacks.{name}.allow"
    try:
        with open(path, encoding="utf-8") as f:
            old = f.read()
    except FileNotFoundError:
        old = None
    if old is None or (st.get("managed") and not isinstance(st.get("allow"), dict)):      # 없거나, 전에 다른 저장소에 허용한 것
        text = f"# signet allow 로 만듦. 앱에서 추가한 스택 {name} 에 허용한 것\nrepo = {tq(st['repo'])}\n"
    else:
        text = old
    now = (st.get("allow") or {}).get(key) or []
    if not isinstance(now, list):
        raise Fail(f"{path} 의 allow.{key} 가 목록이 아닙니다. 파일을 직접 고쳐 주세요.")
    new = [x for x in now if str(x) not in vals] if drop else now + [v for v in dict.fromkeys(vals) if v not in map(str, now)]
    if new == now:
        return f"{name} 의 {key} 는 바뀐 것이 없습니다."
    want = tomllib.loads(text)
    at = want
    for part in table.split("."):
        at = at.setdefault(part, {})
    at[key] = new
    text = set_key(text, table, key, "[" + ", ".join(tq(x) if isinstance(x, str) else str(x) for x in new) + "]")
    try:
        same = tomllib.loads(text) == want
    except tomllib.TOMLDecodeError:
        same = False
    if not same:                                 # allow = {…} 처럼 한 줄로 적은 표 등, 줄 단위로 고칠 수 없는 모양
        raise Fail(f"{path} 를 자동으로 고치지 못했습니다. [{table}] 의 {key} 를 직접 고쳐 주세요.")
    if table == "allow":
        write_text(path, text)
    else:
        write_config(text)
    try:
        c.load_config()
    except Exception as e:
        c.discard(path) if old is None else write_text(path, old)
        raise Fail(f"설정을 읽지 못해 되돌렸습니다: {e}") from None
    left = [v for v in vals if drop and v not in map(str, now)]
    wide = {"privileged": "이 서비스는 서버의 모든 권한을 갖습니다.", "host": "이 서비스는 서버의 네트워크나 프로세스에 직접 접근합니다."}.get(key)
    if key == "binds" and any(v == "/" or v.startswith(("/etc", "/root", "/var/run", "/run", "/var/lib/docker")) for v in vals):
        wide = "이 경로를 쓰는 컨테이너는 서버 전체를 다룰 수 있습니다."
    return (f"{name} 의 {key}: {', '.join(map(str, new)) or '없음'}\n  설정  {path}"
            + (f"\n  주의  {wide}" if wide and not drop else "") + (f"\n  목록에 없던 값: {', '.join(left)}" if left else "")
            + f"\n확인은  sudo signet check {name}  ·  실패한 커밋은 앱의 \"재배포…\"로 다시 시도합니다.")


def check(argv):
    """반환: (텍스트, 문제 수)"""
    from . import deploy, policy, project
    from . import verify as v
    if len(argv) != 1:
        raise Fail("사용법: signet check <이름>")
    name = argv[0]
    cfg = c.load_config()
    st = cfg["stacks"].get(name)
    if not st:
        raise Fail(f"없는 스택: {name}  (있는 것: {', '.join(cfg['stacks']) or '없음'})")
    out, bad = [], 0

    def line(ok, what, detail=""):
        nonlocal bad
        bad += 0 if ok in (True, None) else 1
        out.append(f"  {'확인' if ok is True else '참고' if ok is None else '문제'}  {what}" + (f": {detail}" if detail else ""))

    mode = c.stack_mode(cfg, st)
    out.append(f"{name}  ({st['repo']}@{st['branch']} → {st.get('deploy_dir')}, {mode})")
    s = c.read_json(f"{c.STATE}/stacks/{name}.json", {}) or {}
    d = c.read_json(deploy.dstate_path(name), {}) or {}
    tip = s.get("tip") if c.SHA_RE.match(s.get("tip") or "") else None
    old = deploy.current_deployed(st, d)
    first = not old and (bool(st.get("managed")) or deploy.fresh_dir(st))
    err = deploy.precheck(name, st, first)
    line(not err, "설정·권한", err or "")
    repo_dir = f"{c.INTAKE}/{c.repo_key(st['repo'])}.git"
    key = f"{c.ETC}/watch/{c.repo_key(st['repo'])}_ed25519"
    if not os.path.exists(key):
        line(False, "배포 키", f"{key} 없음")
    if st.get("signers") is not None:
        known = _signer_names()
        gone = [x for x in st["signers"] if x not in known]
        line(not gone, "허용된 서명자", ", ".join(st["signers"]) + (f"  (허용 키 목록에 없는 이름: {', '.join(gone)})" if gone else ""))
    if v.accepts_merges(st):
        ver = v._git_version()
        line(True if ver >= v.MERGE_TREE_GIT else None, "GitHub 병합 받기", "켜짐" if ver >= v.MERGE_TREE_GIT
             else f"git {ver[0]}.{ver[1]} 이라 병합 커밋은 받지 못합니다. git 2.38 이상이 필요합니다")
    else:
        line(None, "GitHub 병합 받기", "꺼짐 (accept_merges = false)")
    if c.approval_on(st):
        from . import accounts as acc
        try:
            have = acc.load()
        except Exception:
            have = {}
        who = st.get("approvers") or sorted(n for n, r in have.items() if acc.role_of(r) == "admin")
        cannot = [n for n in who if n not in have or not c.can_approve(st, n, acc.role_of(have[n]))]
        line(bool(who) and not cannot or None, "관리자 승인",
             ("GitHub 병합으로 받은 배포만 · " if st["approval"] == "merges" else "") + "승인자: " + (", ".join(who) or "없음 (서버 명령으로만 승인)")
             + (f"  (승인할 수 없는 계정: {', '.join(cannot)} · deployer 이상이어야 함)" if cannot else ""))
    sig_ok = False
    if not tip:
        line(None, "마지막 커밋", "아직 받은 커밋이 없습니다(배포 키를 GitHub 에 등록했는지, 감시가 도는지 확인)")
    else:
        sig = v.stack_signature(repo_dir, tip, st, old)
        sig_ok = sig["status"] == "valid"
        what = f"유효 ({sig['principal']})" if sig_ok else v.reject_reason(sig)
        if sig_ok and sig.get("via") == "merge":
            what += f", GitHub 병합 {((sig.get('merge') or {}).get('head') or '')[:7]}을 다시 계산해 확인"
        line(sig_ok, f"마지막 커밋 {tip[:7]} 의 서명", what)
        if old and old != tip:
            rc, _, _ = v.git(repo_dir, "merge-base", "--is-ancestor", old, tip)
            line(rc == 0, "이력", "" if rc == 0 else f"배포본({old[:7]})의 후속 커밋이 아님")
        elif not old and not first:
            line(False, "이력", "지금 배포본을 알 수 없고 폴더가 비어 있지 않음 · 서버에서 --force 로 한 번 배포해야 함")
        elif old == tip:
            line(None, "이력", "마지막 커밋이 이미 배포돼 있습니다")

    # compose: 서명이 유효한 마지막 커밋이 있으면 그것을, 아니면 지금 배포 폴더를 본다
    dd = (st.get("deploy_dir") or "").rstrip("/")
    tmp = None
    look, src = dd, "지금 배포 폴더"
    missing = []                        # compose 파일이 쓰는데 서버의 .env 에 없는 이름(이대로면 배포되지 않는다)
    if st.get("template") != "compose":
        line(None, "compose 정책", "서버 스크립트로 배포하는 스택은 검사하지 않습니다")
        look = None
    elif tip and sig_ok and tip != old:
        tmp = deploy.stage_commit(repo_dir, f"zcheck-{os.getpid()}-{name}", tip, None, _Quiet())
        if tmp:
            gaps = deploy.unfetched(repo_dir, tip, tmp)
            why = "커밋의 파일 목록을 읽지 못함" if gaps is None else deploy.unfetched_words(*gaps)
            if why:
                line(False, "저장소의 파일", f"{why}. 배포에 필요 없는 경로면 .gitattributes 에 `경로 export-ignore` 를 적습니다")
            for fn in deploy.PROTECT:                      # 커밋에 든 같은 이름은 배포되지 않는다(링크일 수도 있다)
                p = f"{tmp}/{fn}"
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p)
                elif os.path.lexists(p):
                    os.unlink(p)
                if os.path.isfile(f"{dd}/{fn}") and not os.path.islink(f"{dd}/{fn}"):
                    shutil.copy2(f"{dd}/{fn}", f"{tmp}/{fn}")
                elif fn == ".env" and os.path.islink(f"{dd}/{fn}"):      # 배포에서 막힌다. 링크째 두어 여기서도 걸리게 한다
                    os.symlink(os.readlink(f"{dd}/{fn}"), f"{tmp}/{fn}")
            look, src = tmp, f"마지막 커밋 {tip[:7]}"
    try:
        if look and not any(os.path.exists(f"{look}/{fn}") for fn in project.COMPOSE_FILES) and not deploy.named_files(look):
            line(None if look == dd and not tip else False, "compose 파일", f"{src} 에 없음")
        elif look:
            seen = dict(st, deploy_dir=look)
            if tmp:                     # 배포 폴더의 절대 경로는 배포할 때 안쪽이다. 임시 폴더를 보는 지금만 외부로 보인다
                seen["allow"] = {**policy.read_allow(st), "binds": [*policy.read_allow(st)["binds"], dd]}
            conf, err = deploy.compose_config(name, seen)
            if conf is None:
                line(False, f"compose 설정 ({src})", err)
            else:
                conf.pop(deploy.RAW, None)
                missing, eaten = deploy.unset_names(conf.pop(deploy.UNSET, ()), conf.pop(deploy.ENV_RAW, None) or b"")
                if conf.pop(deploy.ENV_FILE_UNSEEN, None):
                    line(None, "env_file", "이 서버의 docker compose 는 env_file 이 읽는 경로를 알려 주지 않아 그 항목은 검사하지 못합니다")
                allow = policy.read_allow(st)
                held = deploy.held_writes(name, st)
                if held is None:
                    line(False, "지금 있는 컨테이너", "docker 가 답하지 않아 무엇을 마운트했는지 보지 못했습니다")
                held = [(who, look + src[len(dd):] if (src + "/").startswith(dd + "/") else src) for who, src in held or ()]
                found = policy.violations(conf, look, allow, held)
                if tmp:                                    # 임시 폴더의 경로를 배포 폴더의 것으로 바꿔 보여 준다
                    found = [f.replace(tmp, dd) for f in found]
                line(not found, f"compose 정책 ({src})", f"{len(found)}건" if found else "")
                if found:
                    out += check_policy(name, st, conf, found, allow)
                unh = [n for n, sv in conf["services"].items() if isinstance(sv, dict) and not sv.get("healthcheck")]
                if unh:
                    line(None, "헬스체크", f"compose 에 healthcheck 가 없는 서비스: {', '.join(sorted(unh))} "
                                         "(이미지에 들어 있으면 괜찮습니다. 어디에도 없으면 뜨기만 해도 성공으로 봅니다)")
                for svc, img in deploy.stale_images(conf):
                    line(None, "이미지", f"{svc} 의 {img} 은 서버에 이미 있으면 새로 받지 않습니다. "
                                       "새 이미지를 올려 배포한다면 compose 파일에 pull_policy: always 를 적습니다")
                if missing:
                    line(False, ".env", f"compose 파일이 쓰는데 서버의 .env 에 없는 이름: {', '.join(missing)}. "
                                        "값을 적습니다. 비워도 되면 `이름=` 으로 적습니다")
                if eaten:
                    line(None, ".env 의 값", f"compose 가 ${', $'.join(eaten)} 을 변수로 읽어 지웁니다. 글자 그대로 쓰려면 그 값을 작은따옴표로 감쌉니다")
            ex = next((f"{look}/{fn}" for fn in (".env.example", ".env.sample", ".env.template") if os.path.isfile(f"{look}/{fn}")), None)
            if ex:
                with open(ex, encoding="utf-8", errors="replace") as f:
                    sample = f.read()
                want, base = env_names(sample), os.path.basename(ex)
                try:
                    with open(f"{dd}/.env", encoding="utf-8", errors="replace") as f:
                        mine = f.read()
                except OSError:
                    mine = ""
                have = env_names(mine)
                miss, blank = sorted(want - have - set(missing)), sorted(want & env_blank(mine))
                off = sorted(env_off(sample) - have - set(missing))
                if want and not (miss or blank or want & set(missing)):
                    line(True, f".env ({base} 와 비교)")
                if miss:
                    line(None, f".env ({base} 와 비교)", "서버의 .env 에 없는 이름: " + ", ".join(miss))
                if blank:
                    line(None, f".env ({base} 와 비교)", "서버의 .env 에서 값이 비어 있는 이름: " + ", ".join(blank))
                if off:                 # 없어도 되는 것인지는 프로젝트가 안다. 빠뜨린 것이면 알아챌 수 있게 이름만 보인다
                    line(None, f".env ({base} 에서 # 으로 꺼 둔 이름)", "서버의 .env 에 없음: " + ", ".join(off) + ". 필요한 것이 있는지 보세요")
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    if mode != "enforce":
        line(None, "모드", 'observe: 판정만 기록합니다. 배포하려면 mode = "enforce"')
    out.append("문제 없음" if not bad else f"문제 {bad}건")
    return "\n".join(out), bad


def _signer_names():
    try:
        with open(f"{c.ETC}/allowed_signers", encoding="utf-8") as f:
            return {ln.split()[0] for ln in f if ln.strip() and not ln.startswith("#")}
    except OSError:
        return set()


class _Quiet:
    def w(self, *_a, **_k):
        pass


# ── doctor ───────────────────────────────────────────────────────

def doctor(argv):
    """반환: (텍스트, 문제 수)"""
    from . import deploy
    out, bad = [], 0

    def line(ok, what, detail=""):
        nonlocal bad
        bad += 0 if ok in (True, None) else 1
        out.append(f"  {'확인' if ok is True else '참고' if ok is None else '문제'}  {what}" + (f": {detail}" if detail else ""))

    ver = c.read_json("/usr/local/lib/signet/VERSION.json", {}) or {}
    out.append(f"signet {ver.get('version') or '?'}  ({(ver.get('commit') or '?')[:7]}"
               f"{', 커밋하지 않은 변경 포함' if ver.get('dirty') else ''}, 설치 {ver.get('installed_at') or '?'})")
    try:
        cfg = c.load_config()
        line(True, "설정", f"스택 {len(cfg['stacks'])}개")
    except Exception as e:
        line(False, "설정", str(e)[:300])
        return "\n".join(out + ["문제 1건"]), 1
    from . import verify as v
    merges = [n for n, st in cfg["stacks"].items() if v.accepts_merges(st)]
    if merges and v._git_version() < v.MERGE_TREE_GIT:
        gv = v._git_version()
        line(None, "GitHub 병합 받기", f"git {gv[0]}.{gv[1]} 이라 병합 커밋은 받지 못합니다. 쓰려면 git 2.38 이상으로 올리세요")

    off = []
    for u in UNITS:
        rc, o, _ = c.run(["systemctl", "is-active", u], env=PATH_ENV, timeout=20)
        if o.strip() not in ("active", "waiting"):
            off.append(f"{u}({o.strip() or '?'})")
    line(not off, "유닛", ("꺼져 있음: " + ", ".join(off)) if off else f"{len(UNITS)}개 동작 중")

    ops = cfg.get("ops") or {}
    listen = ops.get("listen", "127.0.0.1:3300")
    host = listen.rsplit(":", 1)[0].strip("[]")
    proxies = [p for p in ops.get("trusted_proxies") or [] if isinstance(p, str)]
    allow = []
    try:
        dn = os.path.dirname(DROPIN)
        for fn in sorted(os.listdir(dn)):
            with open(f"{dn}/{fn}", encoding="utf-8") as f:
                allow += [x for ln in f for x in ln.strip().removeprefix("IPAddressAllow=").split()
                          if ln.startswith("IPAddressAllow=")]
    except OSError:
        pass
    local = host.startswith("127.") or host == "::1"
    if local:
        line(True, "API 서버", f"{listen} (이 서버 안에서만)")
    else:
        line(bool(allow), "API 서버", f"{listen}" + ("" if allow else f" 에서 듣지만 허용 주소가 없어 요청이 버려집니다 ({DROPIN} 에 IPAddressAllow)"))
        wide = [x for x in allow if "/" in x and not x.endswith(("/32", "/128"))]
        if wide:
            line(None, "API 서버 허용 주소", f"대역 전체가 열려 있습니다({', '.join(wide)}). 프록시 주소 하나로 좁히는 것이 안전합니다")
        if not proxies:
            line(False, "믿을 프록시", "[ops] trusted_proxies 가 비어 있어 모든 요청이 프록시 주소 하나로 세어집니다")
        else:
            out_of = [p for p in proxies if allow and p not in allow and not any(_in(p, x) for x in allow)]
            line(not out_of, "믿을 프록시", ", ".join(proxies) + (f"  ({', '.join(out_of)} 은 허용 주소 밖이라 닿지 못합니다)" if out_of else ""))

    rc, o, _ = c.run(["docker", "compose", "version", "--short"], env=PATH_ENV, timeout=20)
    line(rc == 0 or None, "docker compose", o.strip() if rc == 0 else "없음 (관찰 모드는 되지만 배포에는 필요)")

    try:
        pw = pwd.getpwnam(DEPLOY_USER)
        line(os.path.basename(pw.pw_shell) in ("nologin", "false"), f"배포 전용 계정 {DEPLOY_USER}",
             "" if os.path.basename(pw.pw_shell) in ("nologin", "false") else "로그인할 수 있는 셸입니다")
    except KeyError:
        line(None, f"배포 전용 계정 {DEPLOY_USER}", "없음 (sudo signet init)")

    need_token = [n for n, st in cfg["stacks"].items() if st.get("ci_workflow")]
    gh = c.gh_status()
    if gh is None and os.path.exists(c.GH_TOKEN_FILE):
        line(None, "GitHub 토큰", "있음 (아직 써 본 적이 없어 유효한지 모릅니다)")
    elif gh is None:
        line(not need_token, "GitHub 토큰", "없음" + (f" (CI 를 기다리는 스택: {', '.join(need_token)})" if need_token else " (CI 확인·앱에서 스택 추가를 쓰지 않으면 필요 없음)"))
    else:
        line(gh["token"] == "ok", "GitHub 토큰", "유효" if gh["token"] == "ok" else f"{gh['token']} (새 토큰으로 바꿔야 합니다)")

    lim_bad = []
    c.limits(lim_bad)
    if lim_bad:
        line(False, "[limits]", "모르는 이름이거나 범위를 벗어난 값이라 기본값을 씁니다: " + ", ".join(sorted(lim_bad)))

    paused = [n for n in cfg["stacks"] if c.paused(n)]
    if paused:
        line(None, "일시정지한 스택", ", ".join(paused) + " (sudo signet resume-stack <이름>)")

    from . import notify as nt
    if os.path.exists(f"{c.ETC}/notify-url"):
        ns = nt.settings()
        try:
            h = json.loads(c.read_untrusted(f"{c.VAR}/notify/health.json", 65536))
        except (OSError, ValueError):
            h = {}
        h = h if isinstance(h, dict) else {}
        if ns is None:
            line(False, "앱 밖 알림", f"{c.ETC}/notify-url 의 주소를 쓸 수 없습니다 (https:// 로 시작하는 한 줄이어야 합니다)")
        elif h.get("ok") is False:
            line(False, "앱 밖 알림", f"보내지 못함: {h.get('error') or '?'} (sudo signet notify-test)")
        else:
            line(True, "앱 밖 알림", f"{ns['format']} · {ns['min_severity']} 이상 · 마지막 전송 {h.get('last_sent_at') or '아직 없음'}")

    if ops.get("web") is True:
        missing = [f for f in ("index.html", "app.js", "app.css") if not os.path.exists(f"/usr/local/lib/signet/web/{f}")]
        line(not missing, "웹 화면", ("파일이 없습니다: " + ", ".join(missing)) if missing else
             f"/ops/ui/ · 세션 {ops.get('web_session_minutes', 60)}분" + (" · OTP 를 켠 계정만" if ops.get("web_require_otp") is True else ""))

    from . import accounts as acc
    try:
        have = acc.load()
    except Exception:
        have = {}
    if not have:
        line(None, "계정", "없음 (앱에서 로그인·등록을 쓰려면 sudo signet add-account <이름>)")
    else:
        no = sorted(n for n, r in have.items() if isinstance(r, dict) and not r.get("otp"))
        boss = [n for n in no if acc.role_of(have[n]) == "admin"]
        line(None if no else True, "계정", f"{len(have)}개" + (f", OTP 꺼짐: {', '.join(no)} (sudo signet set-otp)" if no else ""))
        if boss and acc.ADMIN_OTP:
            line(False, "관리 계정 OTP", f"{', '.join(boss)} 은 OTP 를 켜기 전에는 앱에서 관리 일을 하지 못합니다 "
                                         f"(앱의 내 계정 탭이나 sudo signet set-otp <이름>)")
    try:
        with open(f"{c.ETC}/allowed_signers", encoding="utf-8") as f:
            n = sum(1 for ln in f if ln.strip() and not ln.startswith("#"))
    except OSError:
        n = 0
    pend = (c.read_json(f"{c.ETC}/pending_signers.json", {}) or {})
    pend = pend.get("pending") if isinstance(pend, dict) and isinstance(pend.get("pending"), list) else []
    line(n > 0 or None, "서명 키", f"{n}개" + (f", 승인 대기 {len(pend)}개 (signet list-signers)" if pend else "")
         + ("" if n else " — 허용한 키가 없어 어떤 커밋도 배포되지 않습니다"))

    seen = set()
    for name, st in cfg["stacks"].items():
        probs = []
        key = f"{c.ETC}/watch/{c.repo_key(st['repo'])}_ed25519"
        if not os.path.exists(key):
            probs.append("배포 키 없음")
        elif st["repo"] not in seen and "--offline" not in argv:
            seen.add(st["repo"])
            if not _reach(st, key):
                probs.append("GitHub 저장소에 닿지 못함(배포 키 등록 확인)" if c.stack_host(st) == c.GIT_HOST else
                             f"{c.stack_host(st)} 의 저장소에 닿지 못함(배포 키 등록과 known_hosts 확인)")
        mode = c.stack_mode(cfg, st)
        if mode == "enforce":
            d = c.read_json(deploy.dstate_path(name), {}) or {}
            old = deploy.current_deployed(st, d)
            err = deploy.precheck(name, st, not old and (bool(st.get("managed")) or deploy.fresh_dir(st)))
            if err:
                probs.append(err)
        s = c.read_json(f"{c.STATE}/stacks/{name}.json", {}) or {}
        sig = (s.get("signature") or {}).get("status")
        note = f"{mode}" + (f", 마지막 커밋 서명 {sig}" if sig else ", 받은 커밋 없음")
        line(not probs, f"스택 {name}", "; ".join(probs) if probs else note)
    out.append("문제 없음" if not bad else f"문제 {bad}건  ·  스택 하나를 자세히 보려면  sudo signet check <이름>")
    return "\n".join(out), bad


def _in(ip, net):
    try:
        return ipaddress.ip_address(ip) in ipaddress.ip_network(net, strict=False)
    except ValueError:
        return False


def _reach(st, key):
    """감시 계정(signet)의 권한으로 저장소를 조회해 본다."""
    cmd = ["git", "ls-remote", "--heads", c.git_url(st)]
    env = dict(c.GIT_ENV, HOME=c.VAR, GIT_SSH_COMMAND=(
        f"ssh -i {key} -o IdentitiesOnly=yes -o BatchMode=yes -o UserKnownHostsFile={c.ETC}/watch/known_hosts "
        f"-o StrictHostKeyChecking=yes -o ConnectTimeout=10"))
    try:
        pw = pwd.getpwnam("signet")
        r = subprocess.run(cmd, env=env, capture_output=True, timeout=30, user=pw.pw_uid, group=pw.pw_gid,
                           extra_groups=[], cwd="/")
        return r.returncode == 0
    except (KeyError, OSError, subprocess.SubprocessError):
        return False


def pause_stack(argv):
    from . import stacks
    if not argv:
        raise Fail("사용법: signet pause-stack <이름> [사유]")
    stacks.pause({"name": argv[0], "reason": " ".join(argv[1:])}, by="서버 명령")
    return f"{argv[0]} 의 배포를 멈췄습니다. 서명 판정과 알림은 계속 나옵니다. 다시 켜려면: sudo signet resume-stack {argv[0]}"


def resume_stack(argv):
    from . import stacks
    if len(argv) != 1:
        raise Fail("사용법: signet resume-stack <이름>")
    stacks.resume({"name": argv[0]}, by="서버 명령")
    return f"{argv[0]} 의 배포를 다시 켰습니다. 다음 주기에 마지막 커밋을 판정합니다."


def list_approvals(argv):
    cfg = c.load_config()
    out = []
    for name, st in cfg["stacks"].items():
        if not c.approval_on(st):
            continue
        w = (c.read_json(f"{c.STATE}/deploy/{name}.json", {}) or {}).get("waiting") or {}
        who = ", ".join(st["approvers"]) if st.get("approvers") else "admin 계정"
        out.append(f"  {name}: " + (f"승인 대기 {w.get('commit', '')[:7]}" if w.get("approval") == "pending" else "대기 없음")
                   + f"  (승인자: {who}" + (", GitHub 병합으로 받은 배포만)" if st["approval"] == "merges" else ")"))
    return "\n".join(out) if out else ("승인을 받는 스택이 없습니다. 스택 설정에 approval = \"required\"(모든 배포)나 "
                                        "\"merges\"(GitHub 병합으로 받은 배포만)를 적으면 켜집니다.")


def approve_deploy(argv, decision="approve"):
    from . import stacks
    if not 1 <= len(argv) <= 2:
        raise Fail(f"사용법: signet {'approve' if decision == 'approve' else 'reject'}-deploy <스택> [커밋]")
    tip = (c.read_json(f"{c.STATE}/stacks/{argv[0]}.json", {}) or {}).get("tip") or ""
    commit = argv[1] if len(argv) == 2 else tip
    if len(argv) == 2 and len(commit) >= 7 and tip.startswith(commit):
        commit = tip
    stacks.approve({"name": argv[0], "commit": commit, "decision": decision}, by="서버 명령")
    return f"{argv[0]} {commit[:7]} " + ("승인됨. 다음 주기에 배포합니다." if decision == "approve" else "거부됨.")


def reject_deploy(argv):
    return approve_deploy(argv, "reject")


def rollback_stack(argv):
    from . import stacks
    if len(argv) > 2 or not argv:
        raise Fail("사용법: signet rollback-stack <스택> [커밋]   (커밋을 적지 않으면 되돌릴 수 있는 배포본을 보여 줍니다)")
    cfg = c.load_config()
    if argv[0] not in cfg["stacks"]:
        raise Fail(f"없는 스택: {argv[0]}")
    now = (c.read_json(f"{c.STATE}/deploy/{argv[0]}.json", {}) or {}).get("deployed_commit")
    cands = c.rollback_candidates(argv[0], c.rollback_opts(cfg)[1], now)      # 지금 배포본은 뺀다
    if len(argv) == 1:
        return "\n".join(f"  {x['commit'][:12]}  {x.get('finished_at') or ''}  {(x.get('subject') or '')[:60]}" for x in cands) \
            or "되돌릴 수 있는 배포본이 없습니다."
    hit = [x["commit"] for x in cands if x["commit"].startswith(argv[1]) and len(argv[1]) >= 7]
    if len(hit) != 1:
        raise Fail(f"되돌릴 수 있는 배포본이 아님: {argv[1]}  (목록: signet rollback-stack {argv[0]})")
    stacks.rollback({"name": argv[0], "commit": hit[0]}, by="서버 명령")
    return (f"{argv[0]} 를 {hit[0][:7]} 로 되돌립니다(다음 주기, 서명을 다시 확인). 되돌린 뒤 일시정지됩니다. "
            f"마지막 커밋으로 돌아가려면: sudo signet resume-stack {argv[0]}")


def notify_test(argv):
    from . import notify
    return notify.test()


COMMANDS = {"init": init, "add-stack": add_stack, "remove-stack": remove_stack, "check": check, "doctor": doctor, "allow": allow_cmd,
            "pause-stack": pause_stack, "resume-stack": resume_stack, "notify-test": notify_test,
            "list-approvals": list_approvals, "approve-deploy": approve_deploy, "reject-deploy": reject_deploy,
            "rollback-stack": rollback_stack}
READ_ONLY = ("check", "doctor")


def run(cmd, argv):
    """관리 명령에서 부른다. 반환: 종료 코드"""
    res = COMMANDS[cmd](argv)
    if isinstance(res, tuple):
        print(res[0])
        return 1 if res[1] else 0
    print(res)
    return 0
