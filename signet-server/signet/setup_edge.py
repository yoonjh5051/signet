"""도메인 연결 준비: signet 이 쓸 Caddy 를 살펴보고, 없으면 기본 구성을 만들어 띄운다.

    signet setup-edge --check              지금 서버 상태만 살펴본다(아무것도 바꾸지 않는다)
    signet setup-edge example.com          기본 엣지를 만들고 연결한다
        --ops-host signet.example.com      창구를 열 주소(기본: signet.<도메인>)
        --email me@example.com             인증서 만료 안내를 받을 주소(선택)
        --local-certs                      공인 인증서 대신 Caddy 자체 인증서(내부망·시험용)
        --http-port 80 --https-port 443    바깥에 여는 포트
        --yes                              묻지 않고 진행

signet 은 프록시를 직접 하지 않는다. 인증서 발급과 HTTPS 는 Caddy 가 맡고,
signet 은 프로젝트마다 Caddy 설정 조각을 써 주고 다시 읽게 할 뿐이다.
"""
import argparse
import ipaddress
import json
import os
import re
import shutil
import socket
import sys
import time

from . import common as c
from . import edge

DIR = f"{c.ETC}/edge"                       # 기본 엣지의 설정이 놓이는 곳 (root 만 쓴다)
SITES = f"{c.VAR}/edge/sites"
NAME = "signet-edge"                        # 컨테이너와 docker 네트워크의 이름
IMAGE = "caddy:2"
DROPIN = "/etc/systemd/system/signet-ops.service.d/edge.conf"
HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
INTRO = """signet 은 주소(도메인) 연결에 Caddy 라는 웹 서버를 씁니다.
Caddy 는 방문자의 요청을 받아 각 프로젝트의 컨테이너로 넘겨주고,
HTTPS 인증서도 알아서 발급하고 갱신합니다.
signet 은 프로젝트마다 Caddy 설정을 써 주는 일만 합니다."""


class Stop(Exception):
    """더 진행하지 않는다. 메시지가 그대로 안내문이다."""


def say(text=""):
    print(text)


def run(cmd, timeout=120):
    try:
        return c.run(cmd, env=edge.ENV, timeout=timeout)
    except OSError as e:
        return 127, "", str(e)


def port_users(port):
    """그 포트를 쓰고 있는 프로그램 이름들. 알 수 없으면 ['?'], 비어 있으면 []."""
    rc, out, _ = run(["ss", "-ltnpH", f"sport = :{port}"], timeout=10)
    if rc == 0:
        names = sorted(set(re.findall(r'\(\("([^"]+)"', out)))
        if out.strip():
            return names or ["?"]
        return []
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", port))
        return []
    except OSError:
        return ["?"]
    finally:
        s.close()


def look(http=80, https=443):
    """서버를 살펴본 결과."""
    d = {"docker": run(["docker", "version", "--format", "{{.Server.Version}}"], 20)[0] == 0,
         "compose": run(["docker", "compose", "version"], 20)[0] == 0,
         "containers": [], "host_caddy": shutil.which("caddy"), "host_caddy_running": False,
         "ports": {http: port_users(http), https: port_users(https)}, "edge": None, "ours": False}
    if d["docker"]:
        rc, out, _ = run(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Image}}\t{{.State}}\t{{.Ports}}"], 20)
        for line in out.splitlines() if rc == 0 else []:
            p = line.split("\t")
            if len(p) == 4 and "caddy" in p[1].lower():
                # 바깥으로 포트를 연 것만 "웹 서버로 쓰는 Caddy"로 본다. 다른 용도로 안에서만 쓰는 Caddy 도 있다.
                d["containers"].append({"name": p[0], "image": p[1], "running": p[2] == "running",
                                        "public": bool(re.search(r"->(?:80|443)/tcp", p[3]))})
    if d["host_caddy"]:
        d["host_caddy_running"] = run(["systemctl", "is-active", "--quiet", "caddy"], 10)[0] == 0
    try:
        d["edge"] = edge.settings(c.load_config())
    except (OSError, ValueError):
        d["edge"] = None
    d["ours"] = os.path.exists(f"{DIR}/docker-compose.yml")
    return d


def report(d):
    yes = lambda b: "있음" if b else "없음"      # noqa: E731
    say("서버를 살펴봤습니다.")
    say(f"  docker                   {yes(d['docker'])}" + ("" if not d["docker"] or d["compose"] else " (compose 플러그인 없음)"))
    if d["containers"]:
        for x in d["containers"]:
            use = "웹 서버로 사용 중" if x["public"] and x["running"] else "실행 중, 바깥에 열려 있지 않음" if x["running"] else "멈춰 있음"
            say(f"  Caddy 컨테이너           {x['name']} ({use})")
    else:
        say("  Caddy 컨테이너           없음")
    say(f"  서버에 직접 설치된 Caddy {('실행 중' if d['host_caddy_running'] else '설치돼 있지만 꺼져 있음') if d['host_caddy'] else '없음'}")
    for port, users in d["ports"].items():
        label = f"{port}번 포트"
        pad = " " * max(1, 25 - len(label) - sum(1 for ch in label if ord(ch) > 0x2E80))      # 한글은 두 칸
        say(f"  {label}{pad}{'비어 있음' if not users else '사용 중 (' + ', '.join(users) + ')'}")
    say(f"  signet 의 도메인 연결    {'설정됨 (' + d['edge']['domain'] + ')' if d['edge'] else '아직 없음'}")
    say()


def existing_guide(name, domain):
    return f"""이미 Caddy 컨테이너({name})를 쓰고 계십니다.
signet 이 Caddy 를 새로 띄우면 80·443 포트가 겹치므로, 지금 쓰는 Caddy 에 signet 을 연결하는 편이 좋습니다.
아래 네 가지를 직접 해 주세요. 지금 설정을 지우는 것은 없고, 몇 줄을 더하는 일입니다.

1) Caddy 설정 파일(Caddyfile) 맨 위 전역 블록에 한 줄을 더합니다.
   signet 이 사이트를 끊지 않고 설정을 다시 읽히는 데 씁니다. 네트워크로는 열리지 않습니다.

       {{
           admin unix//config/admin.sock
       }}

2) 같은 파일 맨 끝에 한 줄을 더합니다. signet 이 프로젝트마다 써 주는 설정을 읽어 들입니다.

       import sites/*.caddy

3) Caddy 컨테이너에 폴더 하나를 읽기 전용으로 연결합니다(compose 파일의 volumes).

       - {SITES}:/etc/caddy/sites:ro

   컨테이너를 다시 만들어야 반영됩니다:  docker compose up -d

4) /etc/signet/projects.toml 끝에 아래를 붙여 넣습니다.
   network 는 Caddy 컨테이너가 붙어 있는 docker 네트워크의 이름입니다.
   (확인:  docker inspect {name} --format '{{{{json .NetworkSettings.Networks}}}}')

       [edge]
       domain    = "{domain or 'example.com'}"
       network   = "여기에-네트워크-이름"
       sites_dir = "{SITES}"
       validate  = ["docker", "exec", "{name}", "caddy", "validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
       reload    = ["docker", "exec", "{name}", "caddy", "reload", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile", "--address", "unix//config/admin.sock"]
       adapt     = ["docker", "exec", "{name}", "caddy", "adapt", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
       check_urls = ["https://{domain or 'example.com'}/"]

다 하셨으면  signet setup-edge --check  로 "도메인 연결: 설정됨"이 나오는지 확인해 주세요.
Caddyfile 과 그 폴더는 root 만 고칠 수 있게 두는 것이 안전합니다. signet 이 root 로 그 설정을 검사하고 반영하기 때문입니다."""


def decide(d, domain, http, https):
    """진행해도 되는지. 안 되면 Stop 으로 이유와 할 일을 알려 준다."""
    if not d["docker"]:
        raise Stop("docker 를 찾지 못했습니다.\n"
                   "signet 은 프로젝트와 Caddy 를 모두 docker 컨테이너로 띄웁니다. docker 를 먼저 설치해 주세요.\n"
                   "  설치 안내: https://docs.docker.com/engine/install/\n"
                   "docker 는 있는데 이 메시지가 나온다면 docker 가 꺼져 있는지 확인해 주세요:  sudo systemctl start docker")
    if not d["compose"]:
        raise Stop("docker 는 있지만 compose 플러그인이 없습니다.\n"
                   "  Debian·Ubuntu:  sudo apt install docker-compose-plugin\n"
                   "설치한 뒤 다시 실행해 주세요.")
    if d["edge"]:
        raise Stop(f"도메인 연결이 이미 설정돼 있습니다({d['edge']['domain']}). 더 할 일이 없습니다.\n"
                   "설정은 /etc/signet/projects.toml 의 [edge] 에 있습니다.\n"
                   "처음부터 다시 하려면 그 [edge] 부분을 지운 뒤 이 명령을 다시 실행해 주세요.")
    others = [x for x in d["containers"] if x["name"] != NAME and x["public"]]
    if others:
        raise Stop(existing_guide(next((x["name"] for x in others if x["running"]), others[0]["name"]), domain))
    busy = {p: u for p, u in d["ports"].items() if u}
    if d["host_caddy_running"] and busy:
        raise Stop(f"서버에 직접 설치한 Caddy 가 실행 중이고 {'·'.join(str(p) for p in busy)}번 포트를 쓰고 있습니다.\n"
                   "이 Caddy 는 signet 과 연결할 수 없습니다. signet 은 프로젝트 컨테이너를 docker 네트워크 안의 이름으로 찾는데,\n"
                   "컨테이너 밖에서 도는 Caddy 는 그 이름을 알 수 없기 때문입니다.\n\n"
                   "둘 중 하나를 골라 주세요.\n"
                   "  가) signet 이 띄우는 Caddy 로 옮기기\n"
                   "      1. 지금 설정을 보관합니다:   sudo cp /etc/caddy/Caddyfile ~/Caddyfile.backup\n"
                   "      2. 지금 Caddy 를 끕니다:     sudo systemctl disable --now caddy\n"
                   "      3. 이 명령을 다시 실행합니다. 끝나면 보관한 설정의 사이트들을 "
                   f"{DIR}/Caddyfile 에 옮겨 적습니다.\n"
                   "         (2번과 3번 사이에는 사이트가 잠시 열리지 않습니다.)\n"
                   "  나) 지금 Caddy 를 그대로 쓰기\n"
                   "      도메인 연결 기능 없이 signet 을 씁니다. 배포는 그대로 되고, 주소 연결만 지금처럼 직접 관리합니다.\n"
                   "      이 경우 더 할 일은 없습니다.")
    if busy:
        who = ", ".join(sorted({u for us in busy.values() for u in us if u != "?"})) or "다른 프로그램"
        raise Stop(f"{'·'.join(str(p) for p in busy)}번 포트를 {who} 이(가) 쓰고 있어서 Caddy 를 띄울 수 없습니다.\n"
                   "웹 서버는 한 포트에 하나만 열 수 있습니다. 둘 중 하나를 골라 주세요.\n"
                   "  가) 그 프로그램을 끄고 이 명령을 다시 실행합니다. 그 프로그램이 내보내던 사이트는 Caddy 설정으로 옮겨야 합니다.\n"
                   "  나) 그 프로그램을 그대로 쓰고, signet 은 도메인 연결 없이 씁니다. 배포는 그대로 됩니다.\n"
                   "무엇이 포트를 쓰는지 자세히 보려면:  sudo ss -ltnp | grep -E ':(80|443) '")
    notes = []
    if d["host_caddy"] and not d["host_caddy_running"]:
        notes.append("서버에 설치된 Caddy 는 꺼져 있어서 그대로 둡니다. signet 은 컨테이너로 Caddy 를 따로 띄웁니다.\n"
                     "  나중에 그 Caddy 를 켜면 포트가 겹칩니다. 쓰지 않는다면 지워도 됩니다.")
    return notes


def caddyfile(domain, ops_host, upstream, email, local):
    g = ["\t# signet 이 사이트를 끊지 않고 설정을 다시 읽히는 통로입니다. 컨테이너 안에서만 열립니다.",
         "\tadmin unix//config/admin.sock"]
    if email:
        g.append(f"\temail {email}")
    if local:
        g.append("\t# 공인 인증서 대신 Caddy 가 직접 만든 인증서를 씁니다(브라우저에 경고가 뜹니다).")
        g.append("\tlocal_certs")
    return f"""# signet 이 만든 Caddy 설정입니다 ({domain}).
#
# 프로젝트마다의 주소는 여기에 적지 않습니다. 각 프로젝트 저장소의 signet.config.toml 에 적으면
# signet 이 배포할 때 sites/ 아래에 파일을 만들고, 맨 아래 import 가 그것을 읽습니다.
# signet 이 관리하지 않는 사이트를 더 열고 싶으면 이 파일에 직접 적으면 됩니다.
# 고친 뒤 반영:  docker exec {NAME} caddy reload --config /etc/caddy/Caddyfile --address unix//config/admin.sock

{{
{chr(10).join(g)}
}}

# signet 창구. PC 의 Signet 앱이 여기로 접속합니다.
{ops_host} {{
	encode zstd gzip
	@ops path /ops/*
	handle @ops {{
		reverse_proxy {upstream}
	}}
	handle {{
		respond "signet" 404
	}}
}}

# signet 이 프로젝트마다 써 주는 설정. 손으로 고치지 않습니다.
import sites/*.caddy
"""


def compose_yaml(http, https):
    return f"""# signet 이 만든 기본 엣지(Caddy)입니다.
name: {NAME}
services:
  caddy:
    image: {IMAGE}
    container_name: {NAME}
    restart: unless-stopped
    ports:
      - "{http}:80"
      - "{https}:443"
      - "{https}:443/udp"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - {SITES}:/etc/caddy/sites:ro
      - caddy_data:/data          # 발급받은 인증서. 지우면 다시 발급받습니다
      - caddy_config:/config
    networks: [edge]
networks:
  edge:
    name: {NAME}
    external: true
volumes:
  caddy_data:
  caddy_config:
"""


def network():
    """엣지 네트워크를 만들고 (게이트웨이, 대역)을 돌려준다."""
    if run(["docker", "network", "inspect", NAME], 20)[0] != 0:
        rc, _, err = run(["docker", "network", "create", NAME], 60)
        if rc != 0:
            raise Stop("docker 네트워크를 만들지 못했습니다.\n" + err.strip()[-400:])
    rc, out, _ = run(["docker", "network", "inspect", NAME, "--format", "{{json .IPAM.Config}}"], 20)
    try:
        cfg = [x for x in json.loads(out) if ":" not in x.get("Subnet", ":")][0]
        net = ipaddress.ip_network(cfg["Subnet"])
        return cfg.get("Gateway") or str(next(net.hosts())), str(net)
    except (ValueError, IndexError, KeyError, StopIteration):
        raise Stop("docker 네트워크의 주소를 읽지 못했습니다:  docker network inspect " + NAME)


def firewall_help(subnet, gateway, port):
    """Caddy 컨테이너가 창구에 닿으려면 방화벽에 길이 있어야 한다. 방화벽은 signet 이 바꾸지 않고, 넣을 명령을 알려 준다."""
    rc, out, _ = run(["ufw", "status"], 20)
    if rc == 0 and re.search(r"(?m)^(Status: active|상태: 활성)", out):
        return ("ufw", f"sudo ufw allow from {subnet} to {gateway} port {port} proto tcp comment 'signet-edge'")
    if run(["systemctl", "is-active", "--quiet", "firewalld"], 10)[0] == 0:
        return ("firewalld", "sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address="
                f"{subnet} port port={port} protocol=tcp accept' && sudo firewall-cmd --reload")
    return None


def edge_toml(domain, ops_host, https):
    ex = ["docker", "exec", NAME, "caddy"]
    conf = ["--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
    q = lambda xs: "[" + ", ".join(json.dumps(x) for x in xs) + "]"      # noqa: E731
    port = "" if https == 443 else f":{https}"
    label = ops_host[:-len(domain) - 1] if ops_host.endswith("." + domain) else None
    reserved = sorted({"www"} | ({label} if label and "." not in label else set()))
    return f"""
# ── 도메인 연결 (signet setup-edge 가 {c.now()[:10]} 에 적음) ──
# 프로젝트 저장소의 signet.config.toml 에 적힌 하위 도메인을 Caddy 에 연결한다.
[edge]
domain = {json.dumps(domain)}
network = {json.dumps(NAME)}
sites_dir = {json.dumps(SITES)}
validate = {q(ex + ["validate"] + conf)}
reload = {q(ex + ["reload"] + conf + ["--address", "unix//config/admin.sock"])}
adapt = {q(ex + ["adapt"] + conf)}
check_urls = [{json.dumps(f"https://{ops_host}{port}/ops/v1/status")}]      # 설정을 바꾼 뒤에도 응답해야 하는 주소
check_resolve = "127.0.0.1"
reserved = {q(reserved)}                    # 프로젝트가 쓸 수 없는 하위 도메인
"""


def set_listen(text, listen):
    """projects.toml 의 [ops] listen 을 바꾼 내용."""
    line = f'listen = {json.dumps(listen)}        # 창구가 듣는 주소. Caddy 컨테이너가 이리로 붙는다 (setup-edge)'
    m = re.search(r"(?m)^\[ops\][^\n]*\n", text)
    if not m:
        return text.rstrip("\n") + f"\n\n[ops]\n{line}\n"
    end = re.search(r"(?m)^\[", text[m.end():])
    stop = m.end() + end.start() if end else len(text)
    body, n = re.subn(r"(?m)^listen\s*=.*$", lambda _: line, text[m.end():stop], count=1)
    if not n:
        body = line + "\n" + body
    return text[:m.end()] + body + text[stop:]


def write(path, content, mode=0o644):
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w", encoding="utf-8") as f:
        f.write(content)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def install(domain, ops_host, email=None, local=False, http=80, https=443, ops_service=True):
    """기본 엣지를 만들고 띄운 뒤 설정에 연결한다. 실패하면 Stop."""
    import tomllib
    conf_path = f"{c.ETC}/projects.toml"
    with open(conf_path, encoding="utf-8") as f:
        before = f.read()
    cur = (tomllib.loads(before).get("ops") or {}).get("listen", "127.0.0.1:3300")
    port = cur.rpartition(":")[2] if cur.rpartition(":")[2].isdigit() else "3300"

    say("1/5  docker 네트워크를 준비합니다.")
    gateway, subnet = network()
    say(f"     {NAME} ({subnet})")

    say("2/5  Caddy 설정을 만듭니다.")
    os.makedirs(DIR, mode=0o755, exist_ok=True)
    os.makedirs(SITES, mode=0o755, exist_ok=True)
    write(f"{DIR}/Caddyfile", caddyfile(domain, ops_host, f"{gateway}:{port}", email, local))
    write(f"{DIR}/docker-compose.yml", compose_yaml(http, https))
    say(f"     {DIR}/Caddyfile\n     {DIR}/docker-compose.yml")

    say("3/5  Caddy 를 띄웁니다. 처음이면 이미지를 내려받느라 1~2분 걸릴 수 있습니다.")
    rc, out, err = run(["docker", "compose", "-f", f"{DIR}/docker-compose.yml", "up", "-d"], 600)
    if rc != 0:
        raise Stop("Caddy 를 띄우지 못했습니다. 아래는 docker 가 알려 준 내용입니다.\n" + (err or out).strip()[-800:]
                   + f"\n\n원인을 고친 뒤 다시 실행하면 됩니다. 만든 파일은 {DIR} 에 그대로 있습니다.")
    ok = False
    for _ in range(30):
        time.sleep(1)
        if run(["docker", "exec", NAME, "caddy", "validate", "--config", "/etc/caddy/Caddyfile",
                "--adapter", "caddyfile"], 30)[0] == 0:
            ok = True
            break
    if not ok:
        raise Stop(f"Caddy 가 뜨지 않았습니다. 무슨 일이 있었는지는 여기서 볼 수 있습니다:  docker logs {NAME}")

    say("4/5  signet 설정에 연결합니다.")
    after = before.rstrip("\n") + "\n" + edge_toml(domain, ops_host, https)
    if ops_service:
        after = set_listen(after, f"{gateway}:{port}")
    try:
        parsed = tomllib.loads(after)
    except ValueError:
        raise Stop(f"{conf_path} 를 고치지 못했습니다(형식이 예상과 다릅니다). 파일은 바꾸지 않았습니다.")
    if not edge.settings(parsed):
        raise Stop(f"{conf_path} 에 넣을 설정을 만들지 못했습니다. 파일은 바꾸지 않았습니다.")
    backup = f"{conf_path}.before-edge"
    write(backup, before, 0o644)
    write(conf_path, after, 0o644)
    say(f"     {conf_path} (바꾸기 전 내용: {backup})")
    if ops_service:
        os.makedirs(os.path.dirname(DROPIN), mode=0o755, exist_ok=True)
        write(DROPIN, f"# signet setup-edge: Caddy 컨테이너({NAME})에서 오는 요청을 받는다\n[Service]\nIPAddressAllow={subnet}\n")
        run(["systemctl", "daemon-reload"], 60)
        run(["systemctl", "restart", "signet-ops"], 60)

    say("5/5  창구가 Caddy 를 거쳐 응답하는지 확인합니다.")
    url = f"https://{ops_host}{'' if https == 443 else f':{https}'}/ops/v1/status"
    code = 0
    for _ in range(20):
        code = edge.probe(url, "127.0.0.1")
        if code in (200, 401):
            break
        time.sleep(2)
    fw = None
    if code not in (200, 401):
        fw = firewall_help(subnet, gateway, port)
    return {"gateway": gateway, "subnet": subnet, "code": code, "url": url, "backup": backup,
            "port": port, "fw": fw}


def done_text(domain, ops_host, r, local, http, https):
    port = "" if https == 443 else f":{https}"
    ok = r["code"] in (200, 401)
    if ok:
        head = "끝났습니다. Caddy 가 떠 있고 signet 과 연결됐습니다."
    elif r.get("fw"):
        head = (f"Caddy 는 떴습니다. 다만 서버 방화벽({r['fw'][0]})이 Caddy 컨테이너에서 창구로 가는 길을 막고 있습니다.\n"
                "아래 명령으로 그 길 하나만 열어 주세요. 밖으로 여는 것이 아니라 서버 안의 컨테이너에서 오는 연결만 허용합니다.\n\n"
                f"     {r['fw'][1]}\n\n"
                "넣은 뒤에는 이 명령을 다시 실행할 필요가 없습니다. 바로 연결됩니다.")
    else:
        head = (f"Caddy 는 떴지만, Caddy 를 거쳐 창구에 닿지 못했습니다(응답 {r['code'] or '없음'}).\n"
                "창구가 떠 있는지 확인해 주세요:  systemctl status signet-ops\n"
                f"방화벽을 쓰고 있다면 컨테이너 대역 {r['subnet']} 에서 {r['gateway']}:{r['port']} 로 가는 연결을 허용해야 합니다.")
    cert = ("자체 인증서를 쓰도록 했으므로 브라우저와 앱에서 인증서 경고가 납니다. 내부망이나 시험용으로만 쓰세요."
            if local else
            "인증서는 Caddy 가 Let's Encrypt 에서 자동으로 받아 옵니다. 그러려면 아래 1번과 2번이 돼 있어야 합니다.")
    return f"""{head}

이제 직접 해 주셔야 하는 일이 세 가지 있습니다.

1) DNS 에 주소를 등록합니다 (도메인을 산 곳이나 Cloudflare 같은 DNS 서비스에서).
     {ops_host}      →  이 서버의 공인 IP      (Signet 앱이 접속하는 주소)
     *.{domain}  또는 프로젝트마다 쓸 이름(예: blog.{domain})  →  이 서버의 공인 IP
   signet 은 DNS 를 건드리지 않습니다. 등록은 한 번만 하면 됩니다.

2) 밖에서 {http}번과 {https}번 포트로 이 서버에 닿을 수 있게 합니다.
     · 집이나 사무실이라면 공유기의 포트 포워딩에 두 포트를 이 서버로 넣습니다.
     · 서버 방화벽을 쓰고 있다면 두 포트를 엽니다.  예(ufw):  sudo ufw allow {http},{https}/tcp
   {cert}

3) Signet 앱의 서버 주소에 이것을 넣습니다.
     https://{ops_host}{port}/ops/v1
   계정이 아직 없으면 먼저 만듭니다:  sudo signet add-account <아이디>

그다음부터는 프로젝트 저장소의 signet.config.toml 에 이렇게 적고 서명한 커밋을 올리면,
배포가 끝날 때 https://blog.{domain} 이 자동으로 열립니다.

     [expose]
     subdomain = "blog"
     service   = "web"       # compose 파일의 서비스 이름
     port      = 8000        # 그 서비스가 듣는 포트

알아 두면 좋은 것
  · Caddy 설정:    {DIR}/Caddyfile        (signet 이 관리하지 않는 사이트를 더 열 때만 고칩니다)
  · 상태 보기:     docker ps --filter name={NAME}     /  기록:  docker logs {NAME}
  · 다시 살펴보기: signet setup-edge --check
  · 되돌리기:      docker compose -f {DIR}/docker-compose.yml down
                   그리고 /etc/signet/projects.toml 을 {r['backup']} 내용으로 되돌립니다."""


def main(argv):
    ap = argparse.ArgumentParser(prog="signet setup-edge", add_help=True, usage="signet setup-edge [--check] <도메인> [옵션]",
                                 description="도메인 연결에 쓸 Caddy 를 준비합니다.")
    ap.add_argument("domain", nargs="?")
    ap.add_argument("--check", action="store_true", help="살펴보기만 하고 아무것도 바꾸지 않습니다")
    ap.add_argument("--ops-host", help="창구를 열 주소 (기본: signet.<도메인>)")
    ap.add_argument("--email", help="인증서 만료 안내를 받을 메일 주소")
    ap.add_argument("--local-certs", action="store_true", help="공인 인증서 대신 Caddy 자체 인증서를 씁니다")
    ap.add_argument("--http-port", type=int, default=80)
    ap.add_argument("--https-port", type=int, default=443)
    ap.add_argument("--yes", action="store_true", help="묻지 않고 진행합니다")
    a = ap.parse_args(argv)
    domain = (a.domain or "").lower().rstrip(".")
    say(INTRO + "\n")
    d = look(a.http_port, a.https_port)
    report(d)
    try:
        if not a.check and not domain:
            raise Stop("도메인을 함께 적어 주세요.  예:  sudo signet setup-edge example.com\n"
                       "살펴보기만 하려면:  signet setup-edge --check")
        if domain and not HOST_RE.match(domain):
            raise Stop(f"도메인 형식이 맞지 않습니다: {domain}\n  example.com 처럼 https:// 없이 이름만 적어 주세요.")
        ops_host = (a.ops_host or (f"signet.{domain}" if domain else "")).lower()
        if ops_host and not HOST_RE.match(ops_host):
            raise Stop(f"창구 주소 형식이 맞지 않습니다: {ops_host}")
        for p in (a.http_port, a.https_port):
            if not 1 <= p <= 65535:
                raise Stop(f"포트 번호가 맞지 않습니다: {p}")
        if a.email and not re.fullmatch(r"[^@\s{}]+@[^@\s{}]+\.[^@\s{}]+", a.email):
            raise Stop(f"메일 주소 형식이 맞지 않습니다: {a.email}")
        notes = decide(d, domain, a.http_port, a.https_port)
        for n in notes:
            say("참고: " + n + "\n")
        if a.check:
            say("Caddy 를 새로 띄울 수 있는 상태입니다. 진행하려면:  sudo signet setup-edge <도메인>")
            return 0
        if os.geteuid() != 0:
            raise Stop("root 로 실행해 주세요.  sudo signet setup-edge " + domain)
        say(f"이렇게 진행합니다.\n"
            f"  · Caddy 컨테이너 '{NAME}' 를 새로 띄웁니다 ({a.http_port}·{a.https_port}번 포트)\n"
            f"  · 설정은 {DIR} 에 둡니다\n"
            f"  · 창구 주소는 https://{ops_host}{'' if a.https_port == 443 else ':' + str(a.https_port)}/ops/v1 이 됩니다\n"
            f"  · /etc/signet/projects.toml 에 [edge] 를 더하고, 창구가 Caddy 의 요청을 받도록 [ops] listen 을 바꿉니다\n"
            f"  · 지금 돌고 있는 프로젝트 컨테이너와 서버 방화벽은 건드리지 않습니다\n")
        if not a.yes:
            if input("진행할까요? [y/N] ").strip().lower() not in ("y", "yes"):
                say("그만뒀습니다. 바뀐 것은 없습니다.")
                return 1
        r = install(domain, ops_host, a.email, a.local_certs, a.http_port, a.https_port)
        say()
        say(done_text(domain, ops_host, r, a.local_certs, a.http_port, a.https_port))
        c.emit("edge_setup", "warning", "도메인 연결 준비 완료",
               f"서버에서 명령으로 Caddy 를 띄우고 {domain} 에 연결했습니다.")
        return 0 if r["code"] in (200, 401) else 1
    except Stop as e:
        say(str(e))
        return 0 if a.check else 1
    except (EOFError, KeyboardInterrupt):
        say("\n그만뒀습니다.")
        return 1
