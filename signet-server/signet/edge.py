"""도메인 연결: 저장소의 signet.config.toml 을 읽어 스택을 엣지(리버스 프록시)에 붙인다.

배포 부품이 부른다(root). 서버 설정에 [edge] 가 있을 때만 움직인다.

■ 저장소 최상위의 signet.config.toml (없어도 된다)

간단 방식 — 하위 도메인 하나를 서비스 하나로 넘긴다. 블록은 서버의 틀로 만든다.

    [expose]
    subdomain = "myapp"     # 하위 도메인만 적는다. 도메인은 서버 설정([edge] domain)이 정한다
    service   = "web"       # compose 의 서비스 이름
    port      = 8000

직접 방식 — 블록 내용을 저장소가 쓴다(경로 규칙이 필요한 경우).

    [services]              # 엣지에 붙일 서비스와 포트. 블록에서 {signet.svc.api}
    api = 3000
    web = 8080

    [edge]
    file = "deploy/site.caddy"

    [hosts]                 # 블록에서 {signet.host.app}. 브랜치마다 다르면 [branch.<브랜치>.hosts]
    app = "myapp"

    [branch.dev.hosts]
    app = "myapp-dev"

배포 절차 — 정해진 절차("compose")를 쓰는 스택에서, 그 사이에 끼울 단계:

    [deploy]
    before = [ { service = "api", run = "node dist/migrate.js", name = "마이그레이션" } ]
    after  = [ { service = "api", run = "node dist/warm.js" } ]
    optional = ["mailer"]       # 끝나도 되는 서비스. 대기 판정에서 뺀다
    wait_timeout = 180          # 컨테이너가 준비되기를 기다리는 한도(초, 30~900)

    브랜치마다 다르면 [branch.<브랜치>.deploy] 에 그 항목만 다시 적는다(예: after = []).

    before 는 새 이미지로 한 번 실행(docker compose run --rm), after 는 올라온 컨테이너 안에서
    실행(docker compose exec). 둘 다 그 스택의 컨테이너 안에서만 돈다. 셸을 거치지 않는다.

공통:

    [check]
    path = "/healthz"       # 선택. 배포 뒤 https://<호스트><path> 가 2xx·3xx 인지 본다
    paths = ["/", "/healthz"]   # 여러 개면 path 대신 paths (8개까지, 전부 통과해야 한다)
    host = "app"            # 직접 방식에서 호스트가 여럿일 때

블록 파일에서 쓸 수 있는 자리 표시: {signet.host.<키>} {signet.svc.<서비스>} {signet.stack} {signet.lan}

■ 서버 설정 /etc/signet/projects.toml 의 [edge]

    domain      = "example.com"
    network     = "edge-net"                        # 엣지와 스택이 만나는 docker 네트워크(이미 있어야 한다)
    sites_dir   = "/var/lib/signet/edge/sites"      # 스택마다 <스택>.caddy 를 여기 쓴다. 엣지가 읽어 들인다
    validate    = [...]                             # 엣지 설정 검증 명령
    reload      = [...]                             # 엣지에 반영하는 명령
    adapt       = [...]                             # 선택. 엣지 설정을 JSON 으로 내는 명령(다른 사이트가 안 바뀌었는지 비교)
    check_urls  = ["https://example.com/"]          # 반영 뒤에도 응답해야 하는 주소. 안 되면 되돌린다
    check_resolve = "127.0.0.1"                     # 선택. 확인할 때 이 주소로 직접 붙는다
    site_template = "/etc/signet/edge-site.tmpl"    # 선택. 간단 방식의 틀. {host} {upstream} {stack}
    base_dir    = "/etc/signet/edge-base"           # 선택. 스택별 기본 블록(<스택>.caddy)
    reserved    = ["www", "mail"]                   # 선택. 스택이 쓸 수 없는 하위 도메인
    lan         = "10.0.0.0/24"                     # 선택. {signet.lan} 에 들어갈 값

스택의 블록은 이렇게 정해진다: 저장소 설정이 있으면 그것으로 만든 블록, 없으면 base_dir 의
기본 블록, 그것도 없으면 블록 없음.

적용 순서: 블록 파일 쓰기 → validate → (adapt 비교) → reload → check_urls 확인. 어디서든
실패하면 파일을 이전 내용으로 되돌리고(반영했으면 다시 반영) 배포를 실패로 끝낸다.
"""
import json
import os
import re
import shlex
import socket
import time
import tomllib

from . import common as c

FILE = "signet.config.toml"
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?"
LABEL_RE = re.compile(rf"^{LABEL}$")
HOST_RE = re.compile(rf"^{LABEL}(?:\.{LABEL})?$")        # 직접 방식은 두 단계까지(media.shop)
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,100}[a-z0-9])?$")
SVC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
PATH_RE = re.compile(r"^/[A-Za-z0-9._~/-]{0,100}$")
REL_RE = re.compile(r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+){0,5}$")
MARK = "# signet 생성 파일 — 직접 고치지 말 것. signet.config.toml 에서 만든다."
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
OVERRIDES = tuple(f"{n.rsplit('.', 1)[0]}.override.{n.rsplit('.', 1)[1]}" for n in COMPOSE_FILES)
DEFAULT_TEMPLATE = "{host} {\n\treverse_proxy {upstream}\n}\n"
BASE_DIR = f"{c.ETC}/edge-base"
# 직접 방식의 블록에서 쓸 수 없는 지시어: 엣지 컨테이너의 파일을 내보내거나, 넘길 곳을
# 자리 표시 밖에서 정하거나, 인증서·수신 주소를 바꾸는 것들.
DENY = {"file_server", "root", "templates", "acme_server", "bind", "tls", "to", "dynamic",
        "php_fastcgi", "forward_auth", "metrics", "fs"}
TOP_RE = re.compile(r"^\{signet\.host\.[a-z][a-z0-9_]*\}(?:, \{signet\.host\.[a-z][a-z0-9_]*\})* \{$")
ENV = {"PATH": c.GIT_ENV["PATH"], "LC_ALL": "C", "HOME": "/nonexistent",
       "DOCKER_CLI_HINTS": "false", "COMPOSE_ANSI": "never"}


class ConfigError(Exception):
    pass


def settings(cfg=None):
    """[edge] 설정. 쓸 수 없으면 None."""
    if cfg is None:
        try:
            cfg = c.load_config()
        except OSError:
            return None
    e = cfg.get("edge")
    if not isinstance(e, dict):
        return None
    ok = (isinstance(e.get("domain"), str) and DOMAIN_RE.match(e["domain"])
          and isinstance(e.get("network"), str) and SVC_RE.match(e["network"])
          and isinstance(e.get("sites_dir"), str) and e["sites_dir"].startswith("/")
          and all(isinstance(e.get(k), list) and e[k] and all(isinstance(x, str) for x in e[k])
                  for k in ("validate", "reload")))
    return e if ok else None


def _file(folder, rel, what):
    p = os.path.join(folder, rel)
    if os.path.islink(p) or not os.path.isfile(p) or os.path.getsize(p) > 65536:
        raise ConfigError(f"{what} 을 읽을 수 없음")
    real, root = os.path.realpath(p), os.path.realpath(folder)
    if not real.startswith(root + os.sep):
        raise ConfigError(f"{what} 경로 오류")
    return p


def read_project(folder, branch="main"):
    """커밋에서 푼 폴더의 signet.config.toml 을 읽는다.

    반환: {"hosts": {키: 하위 도메인}, "services": {서비스: 포트}, "block": 문자열|None, "check": (키, 경로)|None}
    """
    out = {"hosts": {}, "services": {}, "block": None, "check": None,
           "deploy": {"before": [], "after": [], "optional": [], "wait_timeout": 180}}
    if not os.path.lexists(os.path.join(folder, FILE)):
        return out
    try:
        with open(_file(folder, FILE, FILE), "rb") as f:
            data = tomllib.load(f)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"{FILE} 문법 오류: {str(e)[:120]}")

    def port_ok(v):
        return not isinstance(v, bool) and isinstance(v, int) and 1 <= v <= 65535

    ex, ed = data.get("expose"), data.get("edge")
    if ex is not None and ed is not None:
        raise ConfigError("[expose] 와 [edge] 는 함께 쓸 수 없음")
    if ex is not None:
        if not isinstance(ex, dict):
            raise ConfigError("[expose] 형식 오류")
        sub, svc, port = ex.get("subdomain"), ex.get("service"), ex.get("port")
        if not (isinstance(sub, str) and LABEL_RE.match(sub)):
            raise ConfigError("expose.subdomain 형식 오류 (영문 소문자·숫자·-, 점 없이)")
        if not (isinstance(svc, str) and SVC_RE.match(svc)):
            raise ConfigError("expose.service 형식 오류")
        if not port_ok(port):
            raise ConfigError("expose.port 형식 오류")
        out["hosts"], out["services"] = {"main": sub}, {svc: port}
    elif ed is not None:
        rel = ed.get("file") if isinstance(ed, dict) else None
        if not (isinstance(rel, str) and REL_RE.match(rel)) or ".." in rel.split("/"):
            raise ConfigError("edge.file 형식 오류")
        svcs = data.get("services")
        if not isinstance(svcs, dict) or not svcs or len(svcs) > 16:
            raise ConfigError("[services] 가 필요함")
        for k, v in svcs.items():
            if not SVC_RE.match(k) or not port_ok(v):
                raise ConfigError(f"services.{k} 형식 오류")
        br = data.get("branch")
        if br is not None:
            if not isinstance(br, dict):
                raise ConfigError("[branch] 형식 오류")
            hosts = (br.get(branch) or {}).get("hosts") if isinstance(br.get(branch) or {}, dict) else None
            hosts = hosts or {}          # 적지 않은 브랜치는 도메인을 열지 않는다
        else:
            hosts = data.get("hosts")
            if not hosts:
                raise ConfigError("[hosts] 또는 [branch.<브랜치>.hosts] 가 필요함")
        if not isinstance(hosts, dict) or len(hosts) > 8:
            raise ConfigError("hosts 형식 오류")
        for k, v in hosts.items():
            if not KEY_RE.match(k) or not (isinstance(v, str) and HOST_RE.match(v)):
                raise ConfigError(f"hosts.{k} 형식 오류")
        if len(set(hosts.values())) != len(hosts):
            raise ConfigError("hosts 에 같은 이름이 두 번 있음")
        out["hosts"], out["services"] = dict(hosts), dict(svcs)
        if hosts:
            with open(_file(folder, rel, rel), encoding="utf-8") as f:
                out["block"] = f.read()
    dp = data.get("deploy")
    bdp = ((data.get("branch") or {}).get(branch) or {}).get("deploy") \
        if isinstance(data.get("branch"), dict) and isinstance(data["branch"].get(branch), dict) else None
    if bdp is not None:                  # 브랜치에 따로 적은 항목이 공통 [deploy] 의 같은 항목을 대신한다
        if not isinstance(bdp, dict) or not isinstance(dp or {}, dict):
            raise ConfigError("[branch.<브랜치>.deploy] 형식 오류")
        dp = {**(dp or {}), **bdp}
    if dp is not None:
        if not isinstance(dp, dict):
            raise ConfigError("[deploy] 형식 오류")
        for when in ("before", "after"):
            items = dp.get(when, [])
            if not isinstance(items, list) or len(items) > 8:
                raise ConfigError(f"deploy.{when} 형식 오류")
            for it in items:
                svc, run = (it.get("service"), it.get("run")) if isinstance(it, dict) else (None, None)
                if not (isinstance(svc, str) and SVC_RE.match(svc)):
                    raise ConfigError(f"deploy.{when}: service 형식 오류")
                try:
                    if isinstance(run, str):
                        argv = [] if re.search(r"[\x00-\x1f]", run) else shlex.split(run)
                    else:
                        argv = list(run) if isinstance(run, list) else []
                except ValueError:
                    argv = []
                if not argv or len(argv) > 40 or not all(
                        isinstance(a, str) and 0 < len(a) <= 300 and not re.search(r"[\x00-\x1f]", a)
                        for a in argv) or argv[0].startswith("-"):
                    raise ConfigError(f"deploy.{when}: run 형식 오류")
                nm = it.get("name") or f"{svc}: {argv[0].rsplit('/', 1)[-1]}"
                if not (isinstance(nm, str) and 0 < len(nm) <= 60) or re.search(r"[\x00-\x1f]", nm):
                    raise ConfigError(f"deploy.{when}: name 형식 오류")
                out["deploy"][when].append({"service": svc, "argv": argv, "name": nm})
        opt = dp.get("optional", [])
        if not isinstance(opt, list) or len(opt) > 16 or not all(
                isinstance(x, str) and SVC_RE.match(x) for x in opt):
            raise ConfigError("deploy.optional 형식 오류")
        wt = dp.get("wait_timeout", 180)
        if isinstance(wt, bool) or not isinstance(wt, int) or not 30 <= wt <= 900:
            raise ConfigError("deploy.wait_timeout 형식 오류 (30~900)")
        out["deploy"].update({"optional": list(opt), "wait_timeout": wt})
    ck = data.get("check")
    if ck is not None and out["hosts"]:
        if not isinstance(ck, dict):
            raise ConfigError("[check] 형식 오류")
        paths = ck.get("paths") if "paths" in ck else [ck.get("path")]
        if not isinstance(paths, list) or not 1 <= len(paths) <= 8 or not all(
                isinstance(x, str) and PATH_RE.match(x) and ".." not in x for x in paths):
            raise ConfigError("check.path 형식 오류")
        key = ck.get("host") or next(iter(out["hosts"]))
        if key not in out["hosts"]:
            raise ConfigError(f"check.host 가 hosts 에 없음: {key}")
        out["check"] = (key, paths)
    return out


def render_direct(text, hosts, services, name, ecfg):
    """저장소가 쓴 블록을 검사하고 자리 표시를 채운다.

    최상위에는 선언한 호스트의 사이트 블록만 둘 수 있다. 넘길 곳은 {signet.svc.*} 만 쓴다.
    """
    if "<<" in text or "\r" in text or "\0" in text:
        raise ConfigError("블록 파일에 쓸 수 없는 문자열(<<)")
    depth = 0
    for no, raw in enumerate(text.split("\n"), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        tok = line.split()
        if depth == 0:
            if not TOP_RE.match(line):
                raise ConfigError(f"블록 파일 {no}행: 최상위에는 `{{signet.host.<키>}} {{` 만 가능")
            depth = 1
            continue
        if line == "}":
            depth -= 1
            continue
        if tok[0] in DENY:
            raise ConfigError(f"블록 파일 {no}행: 쓸 수 없는 지시어 {tok[0]}")
        if tok[0] == "import" and not (len(tok) == 2 and re.match(r"^[a-z][a-z0-9_]*$", tok[1])):
            raise ConfigError(f"블록 파일 {no}행: import 는 서버의 공용 조각 이름만 가능")
        if tok[0] == "reverse_proxy":
            for a in tok[1:]:
                if not (a[0] in "@/*" or a == "{" or re.fullmatch(r"\{signet\.svc\.[A-Za-z0-9_.-]+\}", a)):
                    raise ConfigError(f"블록 파일 {no}행: 넘길 곳은 {{signet.svc.<서비스>}} 만 가능")
        if line.endswith(" {") or line == "{":
            depth += 1
    if depth != 0:
        raise ConfigError("블록 파일: 괄호가 맞지 않음")
    out = text
    for k, fq in hosts.items():
        out = out.replace("{signet.host.%s}" % k, fq)
    for k, s in services.items():
        out = out.replace("{signet.svc.%s}" % k, s["upstream"])
    out = out.replace("{signet.stack}", name)
    if "{signet.lan}" in out:
        if not ecfg.get("lan"):
            raise ConfigError("이 서버에는 {signet.lan} 값이 없음")
        out = out.replace("{signet.lan}", ecfg["lan"])
    m = re.search(r"\{signet\.[^}]*\}", out)
    if m:
        raise ConfigError(f"블록 파일: 알 수 없는 자리 표시 {m.group(0)[:60]}")
    return out


def owners_path():
    return f"{c.STATE}/edge.json"


def base_block(ecfg, name):
    try:
        with open(f"{ecfg.get('base_dir', BASE_DIR)}/{name}.caddy", encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def plan(name, folder, ecfg, branch="main"):
    """이 배포에서 할 일을 정한다. 엣지를 안 쓰는 서버면 None.

    반환: {"hosts": {키: 전체 이름}, "labels": [...], "services": {...}, "content": 블록|None,
           "check": 주소|None, "network": ...}
    """
    proj = read_project(folder, branch)
    if not ecfg:
        return None          # 이 서버는 도메인 연결을 쓰지 않는다. 설정은 무시한다.
    dom = ecfg["domain"]
    labels = sorted(proj["hosts"].values())
    owners = c.read_json(owners_path(), {}) or {}
    for sub in labels:
        if sub in (ecfg.get("reserved") or []) and sub not in (owners.get(name) or {}).get("labels", []):
            raise ConfigError(f"사용할 수 없는 하위 도메인: {sub}")
        for other, o in owners.items():
            if other != name and sub in (o.get("labels") or []):
                raise ConfigError(f"다른 스택이 쓰는 하위 도메인: {sub} ({other})")
    hosts = {k: f"{v}.{dom}" for k, v in proj["hosts"].items()}
    svcs = {}
    for svc, port in proj["services"].items():
        alias = re.sub(r"[^a-z0-9-]", "-", f"{name}-{svc}".lower())
        svcs[svc] = {"port": port, "alias": alias, "upstream": f"{alias}:{port}"}
    content = None
    if hosts:
        if proj["block"] is not None:
            body = render_direct(proj["block"], hosts, svcs, name, ecfg)
        else:
            tpl = DEFAULT_TEMPLATE
            if ecfg.get("site_template"):
                with open(ecfg["site_template"], encoding="utf-8") as f:
                    tpl = f.read()
            body = tpl.replace("{host}", hosts["main"]).replace("{stack}", name) \
                      .replace("{upstream}", next(iter(svcs.values()))["upstream"])
        content = f"# signet: {name} — 저장소의 {FILE} 에서 생성\n{body.rstrip()}\n"
    return {"hosts": hosts, "labels": labels, "services": svcs if hosts else {}, "content": content,
            "check": [f"https://{hosts[proj['check'][0]]}{x}" for x in proj["check"][1]] if proj["check"] else [],
            "network": ecfg["network"]}


# ── compose override: 서비스를 엣지 네트워크에 붙인다 ──────────────────────────

def _owned(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.readline().rstrip("\n") == MARK
    except OSError:
        return False


def write_override(st, pl, user_prefix, log):
    """서비스들이 엣지 네트워크에 <스택>-<서비스> 이름으로 붙게 한다. 반환: 오류 문구 또는 None

    이미 그렇게 붙어 있으면(서버에 직접 쓴 override) 아무것도 하지 않는다.
    """
    dd = st["deploy_dir"].rstrip("/")
    for o in OVERRIDES:                      # 우리가 만든 옛 파일은 치운다
        if _owned(f"{dd}/{o}"):
            c.run(user_prefix + ["rm", "-f", "--", f"{dd}/{o}"], env=ENV)
    if not pl["services"]:
        return None
    rc, out, err = c.run(["docker", "compose", "config", "--format", "json"],
                         env=ENV, cwd=dd, timeout=120)
    if rc != 0:
        log.w(err[-1500:])
        return "compose 설정을 읽을 수 없음"
    try:
        conf = json.loads(out)["services"]
    except (ValueError, KeyError, TypeError):
        return "compose 설정을 읽을 수 없음"
    net, todo = pl["network"], {}
    for svc, s in pl["services"].items():
        if svc not in conf:
            return f"compose 에 서비스 없음: {svc}"
        nets = conf[svc].get("networks") or {"default": None}
        if s["alias"] in ((nets.get(net) or {}).get("aliases") or []):
            continue
        body = {n: {} for n in nets}
        body[net] = {"aliases": [s["alias"]]}
        todo[svc] = {"networks": body}
    if not todo:
        return None
    main = next((n for n in COMPOSE_FILES if os.path.isfile(f"{dd}/{n}")), None)
    if not main:
        return "compose 파일 없음"
    stem, ext = main.rsplit(".", 1)
    target = f"{dd}/{stem}.override.{ext}"
    if os.path.lexists(target):
        need = ", ".join(pl["services"][s]["alias"] for s in todo)
        return f"서버의 {stem}.override.{ext} 에 {net} 별칭 추가 필요: {need}"
    text = MARK + "\n" + json.dumps({"services": todo, "networks": {net: {"external": True}}},
                                    ensure_ascii=False, indent=2) + "\n"     # JSON 은 YAML 이다
    rc, _, err = c.run(user_prefix + ["tee", "--", target], env=ENV, input=text)
    if rc != 0:
        log.w(err[-500:])
        return "override 쓰기 실패"
    for svc in todo:
        log.w(f"{svc} → {net} ({pl['services'][svc]['alias']})")
    return None


# ── 엣지 블록 ───────────────────────────────────────────────────────────────

def probe(url, resolve=None, insecure=True):
    """HTTP 상태 코드(연결 실패는 0)."""
    cmd = ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "8"]
    if insecure:
        cmd.append("-k")
    m = re.match(r"^https?://([A-Za-z0-9.-]+)(?::([0-9]{1,5}))?", url)
    if resolve and m:
        cmd += ["--resolve", f"{m.group(1)}:443:{resolve}", "--resolve", f"{m.group(1)}:80:{resolve}"]
        if m.group(2):
            cmd += ["--resolve", f"{m.group(1)}:{m.group(2)}:{resolve}"]
    rc, out, _ = c.run(cmd + [url], env=ENV, timeout=15)
    try:
        return int(out.strip() or 0)
    except ValueError:
        return 0


def _alive(code):
    return 0 < code < 500


def _put(path, content):
    if content is None:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        return
    tmp = f"{os.path.dirname(path)}/.{os.path.basename(path)}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def _wait_alive(ecfg, urls, seconds):
    end = time.time() + seconds
    while True:
        dead = [u for u in urls if not _alive(probe(u, ecfg.get("check_resolve")))]
        if not dead or time.time() >= end:
            return dead
        time.sleep(3)


def others(conf, mine):
    """엣지 설정(JSON)에서 이 스택의 호스트에 딸린 부분과 로그 설정을 뺀 나머지.

    스택의 블록을 바꾸기 전과 후에 이것이 같아야 한다 — 다른 사이트와 전역 설정은 그대로라는 뜻.
    """
    conf = json.loads(json.dumps(conf))
    conf.pop("logging", None)
    for srv in (((conf.get("apps") or {}).get("http") or {}).get("servers") or {}).values():
        srv.pop("logs", None)
        def rest(routes):
            keep = []
            for r in routes or []:
                hs = [h for m in (r.get("match") or []) for h in (m.get("host") or [])]
                if not (hs and all(h in mine for h in hs)):
                    keep.append(r)
            return keep
        srv["routes"] = rest(srv.get("routes"))
        if isinstance(srv.get("errors"), dict):         # handle_errors 는 여기에 호스트별로 들어간다
            srv["errors"]["routes"] = rest(srv["errors"].get("routes"))
        ah = srv.get("automatic_https")
        if isinstance(ah, dict):
            for k in ("skip", "skip_certificates"):
                if isinstance(ah.get(k), list):
                    ah[k] = [h for h in ah[k] if h not in mine]
    return conf


def _adapt(ecfg):
    rc, out, _ = c.run(ecfg["adapt"], env=ENV, timeout=60)
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def apply(ecfg, name, content, log, wait=45, hosts=None):
    """스택의 블록 파일을 content 로 맞춘다(None 이면 지운다).

    hosts: 이 스택이 써도 되는 호스트 이름들(이전 것 + 새 것). 주면 그 밖의 설정이 바뀌지 않았는지 본다.
    반환: (성공 여부, 바뀌었는지, 실패 사유)
    """
    sites = ecfg["sites_dir"].rstrip("/")
    path = f"{sites}/{name}.caddy"
    with c.Lock("edge"):
        try:
            with open(path, encoding="utf-8") as f:
                old = f.read()
        except FileNotFoundError:
            old = None
        if old == content:
            return True, False, None
        os.makedirs(sites, mode=0o755, exist_ok=True)
        base = [u for u in (ecfg.get("check_urls") or [])
                if _alive(probe(u, ecfg.get("check_resolve")))]
        before = _adapt(ecfg) if hosts is not None and ecfg.get("adapt") else None
        _put(path, content)
        rc, out, err = c.run(ecfg["validate"], env=ENV, timeout=60)
        if rc != 0:
            _put(path, old)
            log.w((err or out)[-1500:])
            return False, False, "엣지 설정 검증 실패"
        if before is not None:
            after = _adapt(ecfg)
            if after is None or others(before, set(hosts)) != others(after, set(hosts)):
                _put(path, old)
                return False, False, "엣지 설정 검증 실패 · 선언하지 않은 설정 변경"
        log.w("엣지 설정 검증 통과 · 반영")
        rc, out, err = c.run(ecfg["reload"], env=ENV, timeout=180)
        dead = ["(반영 실패)"] if rc != 0 else _wait_alive(ecfg, base, wait)
        if not dead:
            log.w(f"기존 사이트 {len(base)}개 응답 확인")
            return True, True, None
        log.w((err or out)[-1500:] if rc != 0 else "응답 없음: " + ", ".join(dead))
        _put(path, old)
        rc2, out, err = c.run(ecfg["reload"], env=ENV, timeout=180)
        still = ["(반영 실패)"] if rc2 != 0 else _wait_alive(ecfg, base, wait)
        if still:
            log.w("되돌린 뒤에도 응답 없음: " + ", ".join(still))
            c.emit("edge_down", "critical", "엣지 복구 실패",
                   f"{name} 의 도메인 연결을 되돌렸지만 사이트가 응답하지 않습니다: {', '.join(still)[:200]}", stack=name)
            return False, True, "엣지 적용 실패 · 되돌렸으나 응답 없음"
        return False, True, "엣지 적용 뒤 기존 사이트 응답 없음 · 되돌림"


def apply_stack(name, pl, ecfg, log):
    """저장소 설정으로 만든 블록(없으면 기본 블록)을 엣지에 맞춘다."""
    content = pl["content"] if pl["content"] is not None else base_block(ecfg, name)
    with c.Lock("edge-owners"):
        owners = c.read_json(owners_path(), {}) or {}
    mine = owners.get(name) or {}
    allowed = set(pl["hosts"].values()) | set(mine.get("hosts") or []) | set(mine.get("base_hosts") or [])
    ok, changed, why = apply(ecfg, name, content, log, hosts=allowed)
    if ok:
        with c.Lock("edge-owners"):
            owners = c.read_json(owners_path(), {}) or {}
            cur = owners.get(name) or {}
            if pl["content"] is not None:
                cur.update({"labels": pl["labels"], "hosts": sorted(pl["hosts"].values()),
                            "source": "repo"})
            elif cur.get("base_hosts"):
                cur.update({"labels": cur.get("base_labels", []), "hosts": cur["base_hosts"],
                            "source": "base"})
            else:
                cur = None
            if cur:
                owners[name] = cur
            else:
                owners.pop(name, None)
            c.write_json(owners_path(), owners)
        if changed:
            if pl["content"] is not None:
                for h in sorted(pl["hosts"].values()):
                    log.w(f"https://{h}")
            else:
                log.w("기본 블록으로 복귀" if content is not None else "도메인 연결 해제")
    return ok, changed, why


def drop_stack(name, ecfg, log):
    """설정에서 빠진 스택: 저장소가 만든 블록을 걷는다(기본 블록이 있으면 그것으로)."""
    owners = c.read_json(owners_path(), {}) or {}
    mine = owners.get(name) or {}
    if mine.get("source") != "repo":
        return
    pl = {"content": None, "hosts": {}, "labels": [], "services": {}}
    apply_stack(name, pl, ecfg, log)


def missing_dns(hosts):
    out = []
    for h in hosts:
        try:
            socket.getaddrinfo(h, 443)
        except OSError:
            out.append(h)
    return out


def check(ecfg, url, log, seconds=90):
    """배포 뒤 실제 주소 확인. 인증서까지 본다(처음에는 발급에 시간이 걸린다)."""
    end = time.time() + seconds
    code = 0
    while True:
        code = probe(url, ecfg.get("check_resolve"), insecure=False)
        if 200 <= code < 400:
            log.w(f"{url} {code}")
            return True, None
        if time.time() >= end:
            break
        time.sleep(5)
    log.w(f"{url} {code or '연결 실패'}")
    return False, ("접속 불가 (DNS 레코드·인증서 확인)" if code == 0 else f"응답 {code}")


def compose_script(template, dp):
    """정해진 절차의 틀에 [deploy] 의 단계를 끼워 넣은 스크립트 본문."""
    with open(template, encoding="utf-8") as f:
        text = f.read()

    def lines(items, label, cmd):
        return "\n".join(
            "step " + shlex.quote(f"{label}: {it['name']}") + " docker compose " + cmd + " "
            + shlex.quote(it["service"]) + " " + " ".join(shlex.quote(a) for a in it["argv"])
            for it in items)
    rows = text.split("\n")
    if rows.count("#@BEFORE@") != 1 or rows.count("#@AFTER@") != 1:     # 줄 전체가 표시인 곳만
        raise ConfigError("배포 절차 틀에 끼울 자리가 없음")
    rows[rows.index("#@BEFORE@")] = lines(dp["before"], "배포 전", "run --rm -T")
    rows[rows.index("#@AFTER@")] = lines(dp["after"], "배포 후", "exec -T")
    return "\n".join(rows)
