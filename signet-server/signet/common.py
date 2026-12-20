"""signet-server 공통 모듈. 표준 라이브러리만 쓴다."""
import fcntl
import json
import os
import re
import subprocess
import time
import tomllib
from datetime import datetime, timezone

ETC = "/etc/signet"
VAR = "/var/lib/signet"
MIRROR = f"{VAR}/mirror"      # signet 계정: GitHub 에서 받은 원본
PENDING = f"{VAR}/pending"    # signet 계정이 쓰고 root 가 읽는다 (신뢰하지 않는 입력)
PUB = f"{VAR}/pub"            # root 가 쓰고 signet 이 읽는다 (마지막으로 처리한 끝 커밋)
INTAKE = f"{VAR}/intake"      # root: 묶음(bundle)에서 꺼낸 커밋 보관
STATE = f"{VAR}/state"        # root 가 쓰고 signet-ops 가 읽는다

# 창구가 받는 POST 경로(PREFIX 뒤). 창구와, signet 이 써 주는 엣지 블록이 같은 목록을 쓴다.
OPS_PREFIX = "/ops/v1"
OPS_POST = ("/signers", "/session", "/session/end", "/stacks", "/stacks/remove", "/stacks/redeploy")

ALLOW_KEYS = {"binds", "cap_add", "devices", "security_opt", "privileged", "host"}
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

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
GH_OWNER_FILE = f"{ETC}/gh-owner"    # gh-token 주인의 계정 이름(조회해 저장해 둔 값)
OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")


def gh_owner(refresh=False):
    """원격 스택 추가를 허락할 저장소 소유자 = gh-token 의 주인.

    조회 결과를 파일에 저장해 두고 쓴다. refresh=True 면 토큰이 저장값보다 새로울 때만
    GitHub 에 다시 묻는다(네트워크가 있는 수집 부품이 부른다).
    """
    def read():
        try:
            with open(GH_OWNER_FILE, encoding="ascii") as f:
                v = f.read().strip()
            return v if OWNER_RE.match(v) else None
        except (OSError, ValueError):
            return None
    cur = read()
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
        try:
            with open(GH_OWNER_FILE, "w", encoding="ascii") as f:   # 같은 파일에 덮어쓴다
                f.write(login + "\n")
            return login
        except OSError:
            pass
    return cur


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
            if unknown:                  # [stacks.x] 머리글을 그대로 옮겨 적은 경우 등
                raise ValueError(f"stacks.d/{fn}: 표 [{unknown[0]}] 를 둘 수 없다 "
                                 f"(이 파일에는 스택의 항목을 머리글 없이 적고, 표는 [allow] 뿐이다)")
            cfg["stacks"][name] = st
    for fn in names:                     # 원격으로 추가한 스택. projects.toml 의 것을 덮지 않는다
        if fn.endswith(".json") and not fn.startswith("."):
            st = read_json(f"{STACKS_D}/{fn}")
            if isinstance(st, dict) and fn[:-5] not in cfg["stacks"]:
                st["managed"] = True
                # 요청으로 만든 스택이 정할 수 없는 것들. 서버 설정에서만 온다.
                for k in ("allow", "trust_deploy_owner", "deploy_user", "rollback", "require_signed"):
                    st.pop(k, None)
                du = (cfg.get("remote_stacks") or {}).get("deploy_user")
                if isinstance(du, str) and NAME_RE.match(du):
                    st["deploy_user"] = du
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
        if not re.match(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$", st["repo"]):
            raise ValueError(f"저장소 이름이 올바르지 않다: {st['repo']!r}")
        if not re.match(r"^[A-Za-z0-9._/-]+$", st["branch"]):
            raise ValueError(f"브랜치 이름이 올바르지 않다: {st['branch']!r}")
        al = st.get("allow")
        if al is not None:
            # TOML 에서는 [stacks.x.allow] 아래에 적은 줄이 전부 allow 의 것이 된다. 스택의 다른 항목(mode,
            # ci_workflow …)을 그 아래에 적으면 말없이 빠지므로, 모르는 이름이 있으면 여기서 멈춘다.
            extra = sorted(set(al) - ALLOW_KEYS) if isinstance(al, dict) else ["?"]
            if extra:
                raise ValueError(f"스택 {name}: [stacks.{name}.allow] 에 둘 수 없는 항목 {', '.join(extra)} "
                                 f"(스택의 다른 항목은 allow 표보다 위에 적는다)")
    return cfg


def stack_mode(cfg, st):
    """스택에 mode 가 있으면 그것, 없으면 전체 mode. "observe" | "enforce"."""
    m = st.get("mode", cfg.get("mode", "observe"))
    return m if m in ("observe", "enforce") else "observe"


def repo_key(repo):
    """'owner/Name' → 파일 이름으로 쓸 수 있는 키."""
    return repo.replace("/", "__")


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
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


class Lock:
    """여러 프로그램이 같은 기록 파일을 건드리지 않도록 잠근다."""

    def __init__(self, name):
        self.path = f"{STATE}/.{name}.lock"

    def __enter__(self):
        self.fd = os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


EVENTS = f"{STATE}/events.jsonl"
EVENTS_KEEP = 2000


GH_TOKEN_FILE = f"{ETC}/gh-token"   # fine-grained PAT, Actions 읽기 전용 (root 600)


def gh_get(path):
    """GitHub API 를 읽기 전용 토큰으로 조회한다. 실패하면 None.

    토큰이 거부되면(만료·폐기) 그 사실을 적어 두고 사건으로 알린다(gh_note).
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
    """토큰의 상태(ok | rejected | invalid)를 적는다. 달라졌을 때만 쓰고, 그때만 사건을 낸다."""
    path = gh_health_path()
    try:
        if (read_json(path) or {}).get("token") == state:
            return
        with Lock("gh"):                  # 여러 부품이 같은 때에 알아채도 사건은 한 번만
            was = (read_json(path) or {}).get("token")
            if was == state:
                return
            if state == "rejected":
                emit("gh_token_rejected", "warning", "GitHub 토큰 거부됨",
                     "토큰이 만료됐거나 폐기됐습니다. 새 토큰을 넣기 전까지 "
                     "CI 통과를 기다리는 스택은 배포되지 않습니다.")
            elif state == "invalid":
                emit("gh_token_rejected", "warning", "GitHub 토큰 형식 오류",
                     "gh-token 파일의 내용이 토큰 형식이 아닙니다. 토큰 한 줄만 들어 있어야 합니다.")
            elif was:
                emit("gh_token_ok", "info", "GitHub 토큰 정상", "토큰이 다시 통합니다.")
            write_json(path, {"token": state, "since": now()}, 0o600)
    except OSError:
        return                # 기록할 수 없는 자리에서 불렸다. 조회 결과에는 영향을 주지 않는다


def gh_status():
    """/status 에 싣는 토큰 상태. 토큰을 두지 않았거나 아직 써 본 적이 없으면 None."""
    if not os.path.exists(GH_TOKEN_FILE):
        return None
    h = read_json(gh_health_path()) or {}
    if h.get("token") not in ("ok", "rejected", "invalid"):
        return None
    return {"token": h["token"], "since": h.get("since")}


def ci_workflow_state(repo, workflow, sha):
    """워크플로 하나(예: ci.yml)가 이 커밋의 push 에서 낸 결과. passed|failed|pending|none|unknown"""
    if not re.match(r"^[A-Za-z0-9._-]+\.ya?ml$", workflow) or not SHA_RE.match(sha):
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


def emit(etype, severity, title, detail="", **extra):
    """사건 한 줄을 기록한다. 번호는 1씩 늘어나는 6자리."""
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
        lines = lines[-EVENTS_KEEP:]
        tmp = EVENTS + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.writelines(lines)
        os.chmod(tmp, 0o640)
        os.replace(tmp, EVENTS)
    return ev


def read_git_head(git_dir):
    """남의 소유 저장소에서 git 을 실행하지 않고 HEAD 커밋을 파일로 읽는다."""
    try:
        with open(os.path.join(git_dir, "HEAD"), encoding="ascii") as f:
            head = f.read().strip()
        if SHA_RE.match(head):
            return head
        if not head.startswith("ref: "):
            return None
        ref = head[5:].strip()
        if ".." in ref or not ref.startswith("refs/"):
            return None
        try:
            with open(os.path.join(git_dir, ref), encoding="ascii") as f:
                sha = f.read().strip()
            return sha if SHA_RE.match(sha) else None
        except OSError:
            pass
        with open(os.path.join(git_dir, "packed-refs"), encoding="ascii") as f:
            for line in f:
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
