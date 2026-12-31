"""signet-server 공통 모듈. 표준 라이브러리만 쓴다."""
import fcntl
import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import tomllib
from datetime import datetime, timezone

ETC = "/etc/signet"
VAR = "/var/lib/signet"
MIRROR = f"{VAR}/mirror"      # signet 계정: GitHub 에서 받은 원본
PENDING = f"{VAR}/pending"    # signet 계정이 쓰고 root 가 읽는다 (신뢰하지 않는 입력)
PUB = f"{VAR}/pub"            # root 가 쓰고 signet 이 읽는다 (마지막으로 처리한 마지막 커밋)
INTAKE = f"{VAR}/intake"      # root: 묶음(bundle)에서 꺼낸 커밋 보관
STATE = f"{VAR}/state"        # root 가 쓰고 signet-ops 가 읽는다

# API 서버가 받는 POST 경로(PREFIX 뒤). API 서버와, signet 이 써 주는 엣지 블록이 같은 목록을 쓴다.
OPS_PREFIX = "/ops/v1"
OPS_POST = ("/signers", "/signers/check", "/session", "/session/end", "/stacks", "/stacks/remove", "/stacks/redeploy",
            "/stacks/pause", "/stacks/resume", "/stacks/rollback", "/stacks/accept-history", "/deploys/approve", "/web/login", "/web/logout",
            # 관리(앱의 관리 세션으로만 받는다. 웹 화면은 보기만 한다)
            "/manage/password", "/manage/otp", "/manage/accounts", "/manage/github", "/manage/signers/remove",
            "/manage/signers/approve", "/manage/settings")

ALLOW_KEYS = {"binds", "cap_add", "devices", "security_opt", "gpus", "privileged", "host", "ports", "networks"}
# 끝은 $ 가 아니라 \Z 로 적는다. $ 는 맨 끝 줄바꿈 앞에서도 맞아서, "이름\n" 이 줄 단위 파일(allowed_signers 등)에 들어간다
SHA_RE = re.compile(r"^[0-9a-f]{40}\Z")
TS_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")          # 이벤트·상태의 UTC 시각
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")

# root 가 git 을 부를 때는 남의 설정을 읽지 않는다.
GIT_ENV = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin",   # snap 으로 깐 docker
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "LC_ALL": "C",
    "HOME": "/nonexistent",
}


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


STACKS_D = f"{ETC}/stacks.d"         # 원격으로 추가한 스택(<이름>.json)과 제외 표시(<이름>.removed)
GH_OWNER_FILE = f"{ETC}/gh-owner"    # gh-token 소유자의 계정 이름(조회해 저장해 둔 값)과, 믿기로 한 소유자(trusted 줄)
OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\Z")


def gh_owner(refresh=False):
    """원격 스택 추가를 허용할 저장소 소유자 = gh-token 의 소유자.

    조회 결과를 파일에 저장해 두고 쓴다. refresh=True 면 토큰이 저장값보다 새로울 때만
    GitHub 에 다시 묻는다(네트워크가 있는 수집 프로세스가 부른다).
    """
    cur = _owner_file()[0]
    if not refresh:
        return cur
    try:
        t = os.stat(GH_TOKEN_FILE).st_mtime
    except OSError:
        return cur
    try:
        fresh = cur and os.stat(GH_OWNER_FILE).st_mtime >= t
    except OSError:
        fresh = False
    if fresh:
        return cur
    login = (gh_get("user") or {}).get("login")
    if isinstance(login, str) and OWNER_RE.match(login):
        trusted = _owner_file()[1] or login      # 처음 받은 토큰의 소유자는 믿는다(서버에서 넣은 것)
        try:
            with open(GH_OWNER_FILE, "w", encoding="ascii") as f:   # 같은 파일에 덮어쓴다
                f.write(f"{login}\ntrusted {trusted}\n")
        except OSError:
            return cur
        if login.lower() != trusted.lower() and (cur or "").lower() != login.lower():
            emit("gh_token_owner_changed", "critical", "GitHub 토큰 소유자 바뀜",
                 f"새 토큰의 소유자는 {login}입니다. 이 계정의 저장소는 서명한 승인으로 소유자를 추가하기 전에는 "
                 f"스택으로 넣을 수 없습니다.", owner=login)
        return login
    return cur


def _owner_file():
    """gh-owner 파일: (토큰 소유자, 믿기로 한 소유자). 예전 형식(한 줄)이면 그 소유자를 믿는다."""
    try:
        with open(GH_OWNER_FILE, encoding="ascii") as f:
            rows = f.read(512).split("\n")
    except (OSError, ValueError):
        return None, None
    login = rows[0].strip() if rows and OWNER_RE.match(rows[0].strip()) else None
    trusted = login
    for r in rows[1:]:
        if r.startswith("trusted "):
            t = r[8:].strip()
            trusted = t if OWNER_RE.match(t) else None
    return login, trusted


def trusted_gh_owner():
    """토큰 소유자 중 저장소 소유자로 믿는 이름. 토큰을 다른 계정의 것으로 바꾸면 믿지 않는다.

    원격으로 토큰을 바꾸는 데는 서명한 승인이 없다. 토큰 소유자를 그대로 믿으면 토큰 교체가 서명 없는
    소유자 추가가 된다. 새 소유자를 믿으려면 서명한 승인으로 소유자를 추가하거나(owner_add), 서버에서
    gh-owner 파일을 비운다(다음 수집이 그 토큰의 소유자를 처음 것으로 믿는다). 지우면 안 된다: 수집 유닛은
    /etc/signet 에서 이미 있는 이 파일에만 쓸 수 있어 다시 만들지 못한다.
    """
    login, trusted = _owner_file()
    return login if login and trusted and login.lower() == trusted.lower() else None


LIMITS = {"signers": 8, "pending_signers": 8, "accounts": 16, "remote_stacks": 16, "sessions": 8,
          "web_sessions": 16}
SIGNER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}\Z")     # allowed_signers 의 이름(서명자)
OWNER_KEYS = ("signers", "group", "approval", "approvers")           # 서버 설정에서만 정하는 스택 항목(원격 요청이 정하지 못한다)


def limits(bad=None):
    """projects.toml 의 [limits]. 1~256 을 벗어나거나 숫자가 아니면 기본값을 쓴다(bad 를 주면 그 이름을 담는다)."""
    out = dict(LIMITS)
    try:
        with open(f"{ETC}/projects.toml", "rb") as f:
            lim = tomllib.load(f).get("limits")
    except (OSError, ValueError):
        lim = None
    for k, v in (lim if isinstance(lim, dict) else {}).items():
        if k in out and isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 256:
            out[k] = v
        elif bad is not None:
            bad.append(k)
    return out


def paused(name):
    """일시정지한 스택이면 {"by", "at", "reason"}, 아니면 None. 표시 파일은 state/deploy/<스택>.paused"""
    p = read_json(f"{STATE}/deploy/{name}.paused")
    return p if isinstance(p, dict) else None


def approval_path(name):
    return f"{STATE}/deploy/{name}.approval.json"


def approval_hours(cfg):
    """[approval] timeout_hours (1~720, 기본 72): 승인을 이만큼 기다리다 건너뛴다."""
    a = cfg.get("approval") if isinstance(cfg.get("approval"), dict) else {}
    h = a.get("timeout_hours")
    return h if isinstance(h, int) and not isinstance(h, bool) and 1 <= h <= 720 else 72


APPROVAL_MODES = ("required", "merges")


def approval_on(st):
    """배포 승인을 받는 스택인가. approval = "required"(모든 배포) 또는 "merges"(GitHub 병합으로 받은 배포만)."""
    return isinstance(st, dict) and st.get("approval") in APPROVAL_MODES


def approval_needed(st, sig):
    """이 판정(sig)을 받은 커밋을 올리려면 승인이 필요한가."""
    if not approval_on(st):
        return False
    return st["approval"] == "required" or (isinstance(sig, dict) and sig.get("via") == "merge")


def can_approve(st, account, role):
    """그 스택의 배포를 승인할 수 있는 계정인가. approvers 를 적었으면 거기 있는 계정, 아니면 admin. viewer 는 못 한다."""
    if role not in ("deployer", "admin") or not isinstance(account, str):
        return False
    ap = st.get("approvers")
    return account in ap if ap else role == "admin"


def web_opts():
    """projects.toml 의 [ops] web, web_admin. 반환: (웹 화면을 켰는가, 웹에서 관리를 받는가).

    root 프로세스가 API 서버가 본 설정을 다시 볼 때 쓴다. 파일이 없으면 기본값, 읽지 못하면 둘 다 꺼진 것으로 본다
    (꺼 둔 관리가 오타 하나로 다시 켜지지 않게).
    """
    try:
        with open(f"{ETC}/projects.toml", "rb") as f:
            ops = tomllib.load(f).get("ops")
    except FileNotFoundError:
        ops = None
    except (OSError, ValueError):
        return False, False
    ops = ops if isinstance(ops, dict) else {}
    # 관리(계정·GitHub·키·설정)는 앱이 한다. [ops] remote_admin = false 로 끈다(예전 이름 web_admin 도 읽는다).
    return ops.get("web") is True, ops.get("remote_admin", ops.get("web_admin")) is not False


def rollback_opts(cfg):
    """반환: (원격 되돌리기를 받는가, 되돌릴 수 있는 배포본 개수). [ops] remote_rollback, rollback_depth(1~20, 기본 5)"""
    ops = cfg.get("ops") if isinstance(cfg.get("ops"), dict) else {}
    n = ops.get("rollback_depth")
    return ops.get("remote_rollback") is True, n if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 20 else 5


def rollback_candidates(name, depth, current=None):
    """그 스택에서 성공으로 끝난 적이 있는 커밋을 최근 것부터 depth 개. 지금 배포본은 뺀다."""
    out, seen = [], {current}
    try:
        with open(f"{STATE}/deploys.jsonl", encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return out
    for ln in reversed(lines):
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        cm = r.get("commit") if isinstance(r, dict) else None
        if r.get("stack") != name or r.get("result") != "succeeded" or not isinstance(cm, str) or not SHA_RE.match(cm):
            continue
        if cm in seen:
            continue
        seen.add(cm)
        out.append({"commit": cm, "subject": r.get("subject"), "finished_at": r.get("finished_at")})
        if len(out) >= depth:
            break
    return out


def server_id():
    """이 서버의 무작위 식별자(설치할 때 만든다). 없으면 None"""
    try:
        with open(f"{ETC}/server-id", encoding="ascii") as f:
            v = f.read().strip()
        return v if re.fullmatch(r"[0-9a-f]{32}", v) else None
    except OSError:
        return None


OWNERS_FILE = "owners.json"      # 웹 화면에서 더한 소유자(root 가 쓴다). 설정 파일의 owners 에 더해진다


def added_owners():
    v = read_json(f"{ETC}/{OWNERS_FILE}", [])
    return [o for o in v if isinstance(o, str) and OWNER_RE.match(o)] if isinstance(v, list) else []


def owners(cfg):
    """원격으로 추가할 수 있는 저장소의 소유자: 믿는 gh-token 소유자와 [remote_stacks] owners, 서명해 더한 소유자.
    설정에 적힌 표기 그대로."""
    out = []
    me = trusted_gh_owner()
    if me:
        out.append(me)
    for o in ((cfg.get("remote_stacks") or {}).get("owners") or []) + added_owners():
        if isinstance(o, str) and OWNER_RE.match(o) and o.lower() not in [x.lower() for x in out]:
            out.append(o)
    return out


def app_allow_path(name):
    """앱에서 추가한 스택의 허용 목록. 서버에서 root 가 `signet allow` 로 적는다."""
    return f"{STACKS_D}/{name}.allow"


def app_allow(name, st):
    """앱에서 추가한 스택에 서버가 허용한 것. 없으면 None. 다른 저장소에 허용한 것이 같은 이름의 새 스택에 쓰이지 않게 저장소를 맞춰 본다."""
    try:
        with open(app_allow_path(name), "rb") as f:
            d = tomllib.load(f)
    except FileNotFoundError:
        return None
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"stacks.d/{name}.allow: {e}") from None
    return d.get("allow") if str(d.get("repo")).lower() == str(st.get("repo")).lower() else None


def load_config(include_removed=False):
    with open(f"{ETC}/projects.toml", "rb") as f:
        cfg = tomllib.load(f)
    cfg.setdefault("stacks", {})         # 스택이 하나도 없는 새 서버
    try:
        names = sorted(os.listdir(STACKS_D))
    except OSError:
        names = []
    for fn in names:                     # 스택마다 파일 하나(<이름>.toml). 서버에서 root 가 적은 것이라 projects.toml 과 똑같이 믿는다
        if fn.endswith(".toml") and not fn.startswith("."):
            name = fn[:-5]
            if name in cfg["stacks"]:
                raise ValueError(f"스택 {name}: projects.toml 과 stacks.d/{fn} 양쪽에 있다 (한쪽만 남긴다)")
            with open(f"{STACKS_D}/{fn}", "rb") as f:
                try:
                    st = tomllib.load(f)
                except tomllib.TOMLDecodeError as e:
                    raise ValueError(f"stacks.d/{fn}: {e}") from None
            unknown = sorted(k for k, v in st.items() if isinstance(v, dict) and k != "allow")
            if unknown:                  # [stacks.x] 헤더를 그대로 옮겨 적은 경우 등
                raise ValueError(f"stacks.d/{fn}: 표 [{unknown[0]}] 를 둘 수 없다 "
                                 f"(이 파일에는 스택의 항목을 헤더 없이 적고, 표는 [allow] 뿐이다)")
            cfg["stacks"][name] = st
    for fn in names:                     # 원격으로 추가한 스택. projects.toml 의 것을 덮지 않는다
        if fn.endswith(".json") and not fn.startswith("."):
            st = read_json(f"{STACKS_D}/{fn}")
            if isinstance(st, dict) and fn[:-5] not in cfg["stacks"]:
                st["managed"] = True
                # 요청으로 만든 스택이 정할 수 없는 것들. 서버 설정에서만 온다.
                for k in ("allow", "trust_deploy_owner", "deploy_user", "rollback", "require_signed", "host",
                          "accept_merges") + OWNER_KEYS:
                    st.pop(k, None)
                du = (cfg.get("remote_stacks") or {}).get("deploy_user")
                if isinstance(du, str) and NAME_RE.match(du):
                    st["deploy_user"] = du
                rsig = (cfg.get("remote_stacks") or {}).get("signers")
                if rsig is not None:               # 원격 스택에 두루 적용할 서명자
                    st["signers"] = rsig
                for k in ("approval", "approvers"):    # 원격 스택에 두루 적용할 승인 설정
                    rv = (cfg.get("remote_stacks") or {}).get(k)
                    if rv is not None:
                        st[k] = rv
                al = app_allow(fn[:-5], st)
                if al is not None:
                    st["allow"] = al
                cfg["stacks"][fn[:-5]] = st
    for name in list(cfg["stacks"]):
        if os.path.exists(f"{STACKS_D}/{name}.removed"):
            if include_removed:
                cfg["stacks"][name]["removed"] = True
            else:
                del cfg["stacks"][name]
    for name, st in cfg.get("stacks", {}).items():
        if not NAME_RE.match(name):
            raise ValueError(f"스택 이름이 올바르지 않다: {name!r}")
        if not isinstance(st, dict) or not isinstance(st.get("repo"), str):
            raise ValueError(f"스택 {name}: repo 가 없다 (\"소유자/저장소\")")
        st.setdefault("branch", "main")
        if not isinstance(st["branch"], str):
            raise ValueError(f"스택 {name}: branch 형식이 올바르지 않다")
        if not re.match(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\Z", st["repo"]):
            raise ValueError(f"저장소 이름이 올바르지 않다: {st['repo']!r}")
        if not re.match(r"^[A-Za-z0-9._/-]+\Z", st["branch"]):
            raise ValueError(f"브랜치 이름이 올바르지 않다: {st['branch']!r}")
        host = st.get("host")
        if host is not None:        # 저장소가 GitHub 밖에 있는 스택(서버 설정에서만 정한다)
            if not (isinstance(host, str) and HOST_RE.match(host)
                    and (":" not in host or int(host.rsplit(":", 1)[1]) < 65536)):
                raise ValueError(f"스택 {name}: host 형식이 올바르지 않다 "
                                 f"(예: \"git.example.com\", SSH 포트가 다르면 \"git.example.com:2222\")")
            if host == GIT_HOST:
                del st["host"]
            elif st.get("ci_workflow"):
                raise ValueError(f"스택 {name}: ci_workflow 는 GitHub 저장소에서만 쓸 수 있다 (host = \"{host}\")")
        sg = st.get("signers")
        if sg is not None and not (isinstance(sg, list) and sg and all(
                isinstance(x, str) and SIGNER_NAME_RE.match(x) for x in sg)):
            raise ValueError(f"스택 {name}: signers 는 서명자 이름의 목록이다 (예: [\"alice\", \"build-pc\"]). 비워 둘 수 없다")
        if st.get("accept_merges") not in (None, True, False):
            raise ValueError(f"스택 {name}: accept_merges 는 true 나 false 만 적을 수 있다")
        if st.get("approval") not in (None,) + APPROVAL_MODES:
            raise ValueError(f"스택 {name}: approval 은 \"required\"(모든 배포)나 \"merges\"(GitHub 병합으로 받은 배포만)만 적을 수 있다")
        ap = st.get("approvers")
        if ap is not None and not (isinstance(ap, list) and ap and all(isinstance(x, str) and SIGNER_NAME_RE.match(x) for x in ap)):
            raise ValueError(f"스택 {name}: approvers 는 계정 이름의 목록이어야 한다")
        if st.get("group") is not None and not (isinstance(st["group"], str) and NAME_RE.match(st["group"])):
            raise ValueError(f"스택 {name}: group 형식이 올바르지 않다")
        al = st.get("allow")
        if al is not None:
            # TOML 에서는 [stacks.x.allow] 아래에 적은 줄이 전부 allow 의 것이 된다. 스택의 다른 항목(mode,
            # ci_workflow …)을 그 아래에 적으면 아무 알림 없이 빠지므로, 모르는 이름이 있으면 여기서 멈춘다.
            extra = sorted(set(al) - ALLOW_KEYS) if isinstance(al, dict) else ["?"]
            if extra:
                raise ValueError(f"스택 {name}: [stacks.{name}.allow] 에 둘 수 없는 항목 {', '.join(extra)} "
                                 f"(스택의 다른 항목은 allow 표보다 위에 적는다)")
    # 보관소와 배포 키는 저장소 이름(소유자/저장소)으로 나뉜다. 같은 이름을 두 호스트에서 읽으면 섞인다.
    where = {}
    for name, st in cfg["stacks"].items():
        first = where.setdefault(repo_key(st["repo"]).lower(), (stack_host(st), name))
        if first[0] != stack_host(st):
            raise ValueError(f"스택 {name}: {st['repo']} 를 {first[1]} 스택과 다른 host 에서 읽을 수 없다 "
                             f"(같은 이름의 저장소는 한 호스트에서만 읽는다)")
    hn = (cfg.get("host") or {}).get("name")
    if hn is not None and not (isinstance(hn, str) and NAME_RE.match(hn)):
        raise ValueError("[host] name 형식이 올바르지 않다 (영문·숫자·._- 64자까지)")
    return cfg


def stack_mode(cfg, st):
    """스택에 mode 가 있으면 그것, 없으면 전체 mode. "observe" | "enforce"."""
    m = st.get("mode", cfg.get("mode", "observe"))
    return m if m in ("observe", "enforce") else "observe"


def repo_key(repo):
    """'owner/Name' → 파일 이름으로 쓸 수 있는 키."""
    return repo.replace("/", "__")


GIT_HOST = "github.com"     # 스택에 host 를 적지 않았을 때 저장소를 읽는 곳
HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*(?::[1-9][0-9]{0,4})?\Z")


def stack_host(st):
    """스택의 저장소가 있는 곳: "git.example.com" 이나 "git.example.com:2222"(SSH 포트). 적지 않았으면 GitHub."""
    return st.get("host") or GIT_HOST


def git_url(st):
    """감시가 저장소를 읽는 주소(SSH, 읽기 전용 배포 키). 서명 확인과 배포는 어느 호스트든 똑같이 한다.

    GitHub 에 기대는 것은 따로 있다: CI 기다리기(ci_workflow), 앱의 스택 추가(저장소 목록), 토큰 점검.
    그것들은 GitHub 저장소에서만 된다.
    """
    host = stack_host(st)
    if ":" in host:
        name, port = host.rsplit(":", 1)
        return f"ssh://git@{name}:{port}/{st['repo']}.git"
    return f"git@{host}:{st['repo']}.git"


def run(cmd, *, env=None, timeout=120, cwd=None, input=None):
    try:
        p = subprocess.run(cmd, env=env, cwd=cwd, input=input, timeout=timeout,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                           errors="replace")
    except FileNotFoundError:      # 이 서버에 없는 도구(upsc, fail2ban-client, docker …)
        return 127, "", f"{cmd[0]}: not found"
    return p.returncode, p.stdout, p.stderr


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, obj, mode=0o640):
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
            f.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:           # 디스크가 찼을 때 반복할 때마다 조각이 하나씩 쌓이지 않게
        discard(tmp)
        raise


def clear_stale_git(repo, older=1800):
    """도중에 죽은 git 이 저장소에 남긴 잠금과 받다 만 묶음을 정리한다. 두면 다음 git 이 끝없이 실패하거나 디스크가 찬다.

    older 초보다 오래된 것만 지운다. git 의 시간 한도(watch·verify)보다 길어서 지금 도는 것은 건드리지 않는다.
    """
    def old(path):
        try:
            return time.time() - os.lstat(path).st_mtime > older
        except OSError:
            return False
    found = []
    for top, dirs, files in os.walk(f"{repo}/refs"):
        found += [f"{top}/{fn}" for fn in files if fn.endswith(".lock")]
    for sub, hit in (("", lambda fn: fn.endswith(".lock")), ("/objects/pack", lambda fn: fn.startswith(("tmp_", ".tmp-")))):
        try:
            found += [f"{repo}{sub}/{fn}" for fn in os.listdir(f"{repo}{sub}") if hit(fn)]
        except OSError:
            pass
    for path in found:
        if old(path):
            discard(path)


def note_failure(path, name, err, names):
    """스택마다 마지막 실패를 적어 둔다: {이름: {"error", "since"(처음 실패한 때), "at"(마지막 실패)}}. err 가 없으면 지운다.

    감시와 검증 프로세스는 이벤트를 낼 형편이 아니다(감시는 권한이 없고, 한 번의 끊김은 흔하다). 수집 프로세스가 이것을 보고
    계속되는 실패만 알린다. names: 지금 설정에 있는 스택(없는 것은 지운다)
    """
    old = read_json(path, {})
    old = old if isinstance(old, dict) else {}
    cur = {k: v for k, v in old.items() if k in names and k != name}
    if err:
        was = old.get(name) if isinstance(old.get(name), dict) else {}
        since = was.get("since")
        cur[name] = {"error": " ".join(str(err).split())[:200], "at": now(),
                     "since": since if isinstance(since, str) and TS_RE.match(since) else now()}
    if cur != old:
        try:
            write_json(path, cur)
        except OSError as e:                    # 적지 못해도 하던 일은 마친다
            print(f"실패 기록을 쓰지 못함: {e}", file=sys.stderr)


def discard(path):
    """처리한 요청이나 표시를 정리한다. 폴더여도 지운다: 남으면 systemd 의 .path 유닛이 프로세스를 끝없이 다시 깨운다."""
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            os.unlink(path)
    except OSError:
        pass


def watch_failures():
    return f"{MIRROR}/.failures.json"           # 감시(signet 계정)가 쓴다. 믿지 않는 입력이다


def watch_at():
    return f"{MIRROR}/.at.json"                 # 감시가 지금 보고 있는 스택. 남아 있으면 앞 실행이 거기서 죽은 것이다


def watch_done():
    return f"{MIRROR}/.done.json"               # 감시가 모든 스택을 끝까지 본 마지막 때. 믿지 않는 입력이다


def verify_failures():
    return f"{STATE}/.verify-failures.json"     # 검증(root)이 쓴다


class Lock:
    """여러 프로그램이 같은 기록 파일을 건드리지 않도록 잠근다.

    wait=False 면 기다리지 않는다. 남이 잡고 있으면 BlockingIOError 가 난다.
    """

    def __init__(self, name, wait=True):
        self.path = f"{STATE}/.{name}.lock"
        self.wait = wait

    def __enter__(self):
        self.fd = os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | (0 if self.wait else fcntl.LOCK_NB))
        except OSError:
            os.close(self.fd)
            raise
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


EVENTS = f"{STATE}/events.jsonl"
EVENTS_KEEP = 2000
EVENTS_CRITICAL_KEEP = 200      # 잘라 낸 부분에서 더 남기는 긴급 이벤트 수


GH_TOKEN_FILE = f"{ETC}/gh-token"   # fine-grained PAT, Actions 읽기 전용 (root 600)


def gh_get(path):
    """GitHub API 를 읽기 전용 토큰으로 조회한다. 실패하면 None.

    토큰이 거부되면(만료·폐기) 그 사실을 적어 두고 이벤트로 알린다(gh_note).
    네트워크 오류나 권한 밖의 요청(403·404)은 토큰 탓인지 알 수 없으므로 적지 않는다.
    """
    import urllib.error
    import urllib.request
    try:
        with open(GH_TOKEN_FILE, encoding="ascii") as f:
            token = f.read(4096).strip()
    except OSError:
        return None                       # 토큰을 두지 않은 서버
    except ValueError:
        token = "?"                       # 글자부터 토큰이 아니다
    if not token:
        return None                       # 파일만 만들어 두고 아직 토큰을 넣지 않았다
    if not re.fullmatch(r"[A-Za-z0-9_]{20,255}", token):
        gh_note("invalid")
        return None
    req = urllib.request.Request(
        "https://api.github.com/" + path,
        headers={"Authorization": f"Bearer {token}", "User-Agent": "signet-server",
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = r.read(2_000_000)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            gh_note("rejected")
        return None
    except (OSError, ValueError):
        return None
    gh_note("ok")
    try:
        return json.loads(body)
    except ValueError:
        return None


def gh_health_path():
    return f"{STATE}/.gh.json"


def gh_note(state):
    """토큰의 상태(ok | rejected | invalid)를 적는다. 달라졌을 때만 쓰고, 그때만 이벤트를 낸다."""
    path = gh_health_path()
    try:
        if (read_json(path) or {}).get("token") == state:
            return
        with Lock("gh"):                  # 여러 프로세스가 같은 때에 알아채도 이벤트는 한 번만
            was = (read_json(path) or {}).get("token")
            if was == state:
                return
            if state == "rejected":
                emit("gh_token_rejected", "warning", "GitHub 토큰 거부됨",
                     "토큰이 만료됐거나 폐기됐습니다. CI를 기다리는 스택은 새 토큰을 넣을 때까지 배포되지 않습니다.")
            elif state == "invalid":
                emit("gh_token_rejected", "warning", "GitHub 토큰 형식 오류",
                     "gh-token 파일에는 토큰 한 줄만 있어야 합니다.")
            elif was:
                emit("gh_token_ok", "info", "GitHub 토큰 정상", "토큰이 다시 통합니다.")
            write_json(path, {"token": state, "since": now()}, 0o600)
    except OSError:
        return                # 기록할 수 없는 자리에서 불렸다. 조회 결과에는 영향을 주지 않는다


# 토큰에 있으면 안 되는 쓰기 권한과, 그 권한이 있는지 알아보는 빈 요청.
# 본문이 비어 있어 아무것도 만들지 못한다. 권한이 없으면 403, 있으면 본문이 틀렸다는 422(또는 404)가 온다.
GH_WRITE_PROBES = (("Contents 쓰기", "git/blobs"), ("Administration 쓰기", "keys"), ("Actions 쓰기", "actions/workflows/signet-probe.yml/dispatches"),
                   ("Pull requests 쓰기", "pulls"), ("Issues 쓰기", "issues"), ("Webhooks 쓰기", "hooks"),
                   ("Commit statuses 쓰기", "statuses/" + "0" * 40), ("Deployments 쓰기", "deployments"))


def gh_audit_path():
    return f"{STATE}/.gh-audit.json"


def gh_audit(repo, force=False, call=None, private=True):
    """토큰이 필요한 것(읽기)보다 많은 권한을 가졌는지 본다. 토큰이 바뀌었거나 하루가 지났을 때만 한다.

    classic 토큰은 응답의 X-OAuth-Scopes 로 안다(읽기만 되는 classic 토큰은 없으므로 전부 과하다).
    fine-grained 토큰은 권한을 알려 주는 API 가 없어서, 저장소 하나에 빈 쓰기 요청을 보내 거절되는지 본다.
    공개 저장소에서는 Issues 를 보지 않는다: 권한을 주지 않은 토큰도 자기 공개 저장소의 빈 이슈 요청에는
    403 이 아니라 422 를 받아서(확인함) 권한이 있는 것처럼 보인다. 그래서 되도록 비공개 저장소로 본다.
    결과가 달라졌을 때만 이벤트를 낸다. call 은 테스트에서 바꿔 끼운다: (method, path) → (상태 코드, 헤더 dict)
    """
    import urllib.error
    import urllib.request
    try:
        with open(GH_TOKEN_FILE, encoding="ascii") as f:
            token = f.read(4096).strip()
        stamp = f"{os.stat(GH_TOKEN_FILE).st_mtime_ns}:{now()[:10]}"
    except (OSError, ValueError):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_]{20,255}", token):
        return None
    old = read_json(gh_audit_path()) or {}
    if not force and old.get("stamp") == stamp:
        return old

    def http(method, path):
        req = urllib.request.Request(
            "https://api.github.com/" + path, method=method, data=b"{}" if method == "POST" else None,
            headers={"Authorization": f"Bearer {token}", "User-Agent": "signet-server",
                     "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, {k.lower(): v for k, v in r.headers.items()}
        except urllib.error.HTTPError as e:
            return e.code, {k.lower(): v for k, v in e.headers.items()}
        except (OSError, ValueError):
            return 0, {}

    call = call or http
    code, hd = call("GET", "user")
    if code != 200:
        return old or None                 # 지금은 알 수 없다. 다음에 다시 본다
    excess, kind = [], "fine-grained"
    scopes = hd.get("x-oauth-scopes")
    if scopes is not None:                 # classic 토큰(또는 OAuth 토큰)
        kind = "classic"
        excess = ["classic 토큰" + (f"({scopes.strip()})" if scopes.strip() else "")]
    elif repo:
        for label, path in GH_WRITE_PROBES:
            if not private and path == "issues":
                continue
            code, _ = call("POST", f"repos/{repo}/{path}")
            if code in (404, 409, 422) or 200 <= code < 300:
                excess.append(label)
    res = {"stamp": stamp, "kind": kind, "excess": excess, "expires": hd.get("github-authentication-token-expiration"),
           "checked_at": now(), "checked_on": repo}
    if excess != old.get("excess"):
        if excess:
            emit("gh_token_excess", "warning", "GitHub 토큰 권한 과다",
                 ("classic 토큰은 읽기 전용으로 만들 수 없습니다. fine-grained 토큰으로 바꾸세요." if kind == "classic"
                  else f"토큰에 필요 없는 권한이 있습니다({', '.join(excess)}). 읽기 권한만 있는 토큰으로 바꾸세요."))
        elif old.get("excess"):
            emit("gh_token_ok", "info", "GitHub 토큰 권한 정상", "토큰에 쓰기 권한이 없습니다.")
    try:
        write_json(gh_audit_path(), res, 0o600)
    except OSError:
        pass
    return res


def gh_status():
    """/status 에 싣는 토큰 상태. 토큰을 두지 않았거나 아직 써 본 적이 없으면 None."""
    if not os.path.exists(GH_TOKEN_FILE):
        return None
    h = read_json(gh_health_path()) or {}
    if h.get("token") not in ("ok", "rejected", "invalid"):
        return None
    au = read_json(gh_audit_path()) or {}
    return {"token": h["token"], "since": h.get("since"),
            # 필요 없는 권한(없으면 빈 목록, 아직 보지 않았으면 None)과 만료일(없으면 None)
            "excess": au.get("excess") if isinstance(au.get("excess"), list) else None,
            "kind": au.get("kind"), "expires": au.get("expires"), "checked_at": au.get("checked_at")}


def ci_workflow_state(repo, workflow, sha):
    """워크플로 하나(예: ci.yml)가 이 커밋의 push 에서 낸 결과. passed|failed|pending|none|unknown"""
    if not re.match(r"^[A-Za-z0-9._-]+\.ya?ml\Z", workflow) or not SHA_RE.match(sha):
        return "unknown"
    res = gh_get(f"repos/{repo}/actions/workflows/{workflow}/runs?head_sha={sha}&event=push&per_page=5")
    runs = res.get("workflow_runs") if isinstance(res, dict) else None
    if not isinstance(runs, list):
        return "unknown"
    if not runs:
        return "none"
    run0 = runs[0]                        # 가장 최근 실행(다시 돌린 경우 포함)
    if run0.get("status") != "completed":
        return "pending"
    return "passed" if run0.get("conclusion") == "success" else "failed"


def actor(by):
    """알림 문장의 주어. by: "서버 명령" | "관리 화면" | "계정 alice" | 계정 이름 | None"""
    by = str(by or "").strip()
    if by in ("", "?", "서버 명령"):
        return "서버에서"
    if by == "관리 화면":
        return "관리 화면에서"
    return (by[3:] if by.startswith("계정 ") else by) + " 계정이"


def event_no(v):
    """이벤트 번호("000123")를 정수로. 번호 형식이 아니면 None.
    번호는 숫자로 비교한다. 문자열로 비교하면 999999 다음(7자리)부터 순서가 거꾸로 된다."""
    return int(v) if isinstance(v, str) and 0 < len(v) <= 15 and v.isascii() and v.isdigit() else None


def emit(etype, severity, title, detail="", **extra):
    """이벤트 한 줄을 기록한다. 번호는 1씩 늘어나는 6자리."""
    with Lock("events"):
        last = 0
        lines = []
        try:
            with open(EVENTS, encoding="utf-8") as f:
                lines = f.readlines()
            if lines:
                last = int(json.loads(lines[-1])["id"])
        except (OSError, ValueError, KeyError):
            pass
        ev = {"id": f"{last + 1:06d}", "at": now(), "severity": severity,
              "type": etype, "title": title, "detail": detail}
        ev.update({k: v for k, v in extra.items() if v is not None})
        lines.append(json.dumps(ev, ensure_ascii=False) + "\n")
        if len(lines) > EVENTS_KEEP:
            # 잘려 나가는 것 중 긴급 이벤트는 조금 더 남긴다. 이벤트를 쏟아 내 키 등록 같은 경보를 알림이
            # 나가기 전에 밀어내지 못하게 하려는 것이다(번호 순서는 그대로).
            old = [ln for ln in lines[:-EVENTS_KEEP] if '"severity": "critical"' in ln][-EVENTS_CRITICAL_KEEP:]
            lines = old + lines[-EVENTS_KEEP:]
        tmp = EVENTS + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.writelines(lines)
        os.chmod(tmp, 0o640)
        os.replace(tmp, EVENTS)
    return ev


def is_address(v):
    """이벤트의 ip 값이 실제 주소인가. 서버에서 한 일은 "local" 로 적는데, 이것은 주소가 아니다."""
    if not isinstance(v, str):          # 숫자도 주소로 읽힌다(5 → 0.0.0.5). 글자로 적은 것만 본다
        return False
    try:
        ipaddress.ip_address(v)
    except ValueError:
        return False
    return True


def read_untrusted(path, limit=1 << 20):
    """남이 쓸 수 있는 곳의 파일을 읽는다. 링크를 따라가지 않고(마지막 칸), FIFO·장치 파일에서 멈추지 않으며,
    보통 파일만, limit 바이트까지만 읽는다. 아니면 OSError."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"보통 파일이 아님: {path}")
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read(limit).decode("utf-8")
    except UnicodeDecodeError as e:
        raise OSError(str(e))
    finally:
        os.close(fd)


def read_git_head(git_dir):
    """남의 소유 저장소에서 git 을 실행하지 않고 HEAD 커밋을 파일로 읽는다."""
    try:
        head = read_untrusted(os.path.join(git_dir, "HEAD"), 4096).strip()
        if SHA_RE.match(head):
            return head
        if not head.startswith("ref: "):
            return None
        ref = head[5:].strip()
        if ".." in ref or not ref.startswith("refs/"):
            return None
        try:
            sha = read_untrusted(os.path.join(git_dir, ref), 4096).strip()
            return sha if SHA_RE.match(sha) else None
        except OSError:
            pass
        for line in read_untrusted(os.path.join(git_dir, "packed-refs"), 16 << 20).splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == ref and SHA_RE.match(parts[0]):
                return parts[0]
    except OSError:
        return None
    return None


def read_commit_file(path):
    """배포 워크플로가 남긴 커밋 번호 파일을 읽는다. 남의 소유 파일이라 내용만 검사해 쓴다."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            sha = f.read(64).decode("ascii", "replace").strip()
        return sha if SHA_RE.match(sha) else None
    except OSError:
        return None


def cache_get(name, max_age):
    c = read_json(f"{STATE}/.cache_{name}.json")
    if c and time.time() - c.get("t", 0) < max_age:
        return c.get("v"), True
    return (c or {}).get("v"), False


def cache_put(name, value):
    write_json(f"{STATE}/.cache_{name}.json", {"t": time.time(), "v": value}, 0o600)


def ci_state(st, sha):
    """표시용 CI 요약. ci_workflow 를 적은 스택만 조회한다. 보안 판단에는 쓰지 않는다."""
    wf = st.get("ci_workflow")
    if not wf:
        return {"state": "none", "total": 0}
    state = ci_workflow_state(st["repo"], wf, sha)
    return {"state": state, "total": 0 if state in ("none", "unknown") else 1}
