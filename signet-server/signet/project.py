"""저장소의 signet.config.toml: 정해진 배포 절차 사이에 끼울 단계. 배포 프로세스가 부른다(root).

저장소 최상위에 둔다. 없어도 된다 — 없으면 compose 파일을 그대로 빌드해 올린다.

    [deploy]
    before = [ { service = "api", run = "node dist/migrate.js", name = "마이그레이션" } ]
    after  = [ { service = "nginx", run = "nginx -s reload" } ]
    optional = ["mailer"]       # 끝나도 되는 서비스. 대기 판정에서 뺀다
    wait_timeout = 180          # 컨테이너가 준비되기를 기다리는 한도(초, 30~900)

    브랜치마다 다르면 [branch.<브랜치>.deploy] 에 그 항목만 다시 적는다(예: after = []).

before 는 새 이미지로 한 번 실행(docker compose run --rm), after 는 올라온 컨테이너 안에서
실행(docker compose exec). 둘 다 그 스택의 컨테이너 안에서만 돈다. 셸을 거치지 않는다.

signet 이 저장소에서 읽는 것은 이것이 전부다. 주소(도메인)·인증서·경로 규칙은 signet 의 일이
아니다. 서버의 리버스 프록시 설정에 직접 적는다. 배포가 잘 됐는지는 컨테이너의 헬스체크로
판정한다(compose 파일이나 Dockerfile 의 healthcheck) — 프록시를 거쳐 확인하지 않는다.
이 파일의 다른 표([deploy]·[branch] 밖)는 읽지 않고 넘어간다.
"""
import os
import re
import shlex
import tomllib

FILE = "signet.config.toml"
SVC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}\Z")
CTRL_RE = re.compile(r"[\x00-\x1f]")
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
# 서버에만 두는 compose 파일. 저장소에 같은 이름이 있어도 덮어쓰지 않는다
OVERRIDES = tuple(f"{n.rsplit('.', 1)[0]}.override.{n.rsplit('.', 1)[1]}" for n in COMPOSE_FILES)
DEFAULT = {"before": [], "after": [], "optional": [], "wait_timeout": 180}


class ConfigError(Exception):
    pass


def _file(folder):
    p = os.path.join(folder, FILE)
    if os.path.islink(p) or not os.path.isfile(p) or os.path.getsize(p) > 65536:
        raise ConfigError(f"{FILE} 을 읽을 수 없음")
    return p


def read_deploy(folder, branch="main"):
    """커밋에서 푼 폴더의 [deploy] 를 읽는다.

    반환: {"before": [{"service", "argv", "name"}], "after": [...], "optional": [...], "wait_timeout": 초}
    """
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULT.items()}
    if not os.path.lexists(os.path.join(folder, FILE)):
        return out
    try:
        with open(_file(folder), "rb") as f:
            data = tomllib.load(f)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"{FILE} 문법 오류: {str(e)[:120]}")
    dp = data.get("deploy")
    br = data.get("branch")
    if br is not None and not isinstance(br, dict):
        raise ConfigError("[branch] 형식 오류")
    mine = (br or {}).get(branch)
    bdp = mine.get("deploy") if isinstance(mine, dict) else None
    if bdp is not None:                  # 브랜치에 따로 적은 항목이 공통 [deploy] 의 같은 항목을 대신한다
        if not isinstance(bdp, dict) or not isinstance(dp or {}, dict):
            raise ConfigError("[branch.<브랜치>.deploy] 형식 오류")
        dp = {**(dp or {}), **bdp}
    if dp is None:
        return out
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
                    argv = [] if CTRL_RE.search(run) else shlex.split(run)
                else:
                    argv = list(run) if isinstance(run, list) else []
            except ValueError:
                argv = []
            if not argv or len(argv) > 40 or not all(
                    isinstance(a, str) and 0 < len(a) <= 300 and not CTRL_RE.search(a)
                    for a in argv) or argv[0].startswith("-"):
                raise ConfigError(f"deploy.{when}: run 형식 오류")
            nm = it.get("name") or f"{svc}: {argv[0].rsplit('/', 1)[-1]}"
            if not (isinstance(nm, str) and 0 < len(nm) <= 60) or CTRL_RE.search(nm):
                raise ConfigError(f"deploy.{when}: name 형식 오류")
            out[when].append({"service": svc, "argv": argv, "name": nm})
    opt = dp.get("optional", [])
    if not isinstance(opt, list) or len(opt) > 16 or not all(
            isinstance(x, str) and SVC_RE.match(x) for x in opt):
        raise ConfigError("deploy.optional 형식 오류")
    wt = dp.get("wait_timeout", 180)
    if isinstance(wt, bool) or not isinstance(wt, int) or not 30 <= wt <= 900:
        raise ConfigError("deploy.wait_timeout 형식 오류 (30~900)")
    out.update({"optional": list(opt), "wait_timeout": wt})
    return out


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
