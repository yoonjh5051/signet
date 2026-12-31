"""정책 검사: compose 가 호스트에 접근하는 설정을 배포 전에 걸러 낸다. 배포 프로세스가 부른다(root).

정해진 절차는 저장소의 compose 파일을 root 의 docker 로 올린다. compose 파일은 컨테이너에
호스트 전체를 넘겨줄 수 있다(privileged, 호스트 경로 마운트, docker.sock …). 그러니 서명한
커밋이라도 아래 항목은 서버가 허용한 것만 통과시킨다.

검사 대상은 `docker compose --profile "*" config --format json` 의 결과다. 저장소의 파일과
서버에만 있는 override·.env 를 모두 합친, docker 가 실제로 쓰는 값이다. 프로필로 꺼 둔 서비스도
전부 본다 — `docker compose run` 은 꺼 둔 서비스도 올리기 때문이다. 검사할 때와 올릴 때 compose 가
보는 환경 변수는 같아야 한다(deploy.compose_env). 다르면 `${변수:+…}` 로 검사 때만 얌전한 파일을 쓸 수 있다.

아는 항목만 받는다. 이 파일에 적힌 이름이 아닌 항목은 값이 비어 있지 않으면 막는다. compose 에 새
항목이 생겨도 그것을 검사하기 전에는 통과하지 못한다(빠뜨린 것이 조용히 통과하지 않게).

기본으로 막는 것                          허용하는 곳 ([stacks.<이름>.allow])
  배포 폴더 밖의 호스트 경로               binds = ["/srv/data", …]   (그 경로와 그 아래)
    (마운트, secrets·configs 의 file,
     env_file·label_file, build.ssh 의 키 파일,
     build.cache_from·cache_to 의 type=local)
  cap_add                                   cap_add = ["NET_ADMIN", …]
  devices                                   devices = ["/dev/dri", …]   (그 아래도. 경로에 .. 이 있으면 안 됨)
  외부 네트워크 (external,                  networks = ["proxy", …]
    network_mode 에 적은 이름)
  security_opt (no-new-privileges 말고 전부) security_opt = ["seccomp:unconfined", …]
  gpus·deploy 의 devices 중 GPU             gpus = ["서비스", …]
  privileged, use_api_socket,               privileged = ["서비스", …]
    훅(post_start·pre_stop)의 privileged,
    build.privileged·entitlements,
    device_cgroup_rules, cgroup_parent,
    runtime(runc 말고), GPU 가 아닌 deploy 의 devices
  호스트의 network·pid·ipc·userns·cgroup,   host = ["서비스", …]
    이름이 host 인 네트워크, 남의 컨테이너에 붙기,
    external_links, build.network = host
  배포 폴더 밖의 빌드 컨텍스트·Dockerfile   (허용하지 않는다)
  경로처럼 적은 볼륨·네트워크 이름           (허용하지 않는다. docker 가 호스트 경로로 읽는다)
  사설 대역이 아닌 네트워크 대역(ipam)       (허용하지 않는다. 호스트가 그 주소로 보내는 것이 컨테이너로 간다)
  호스트 포트를 적지 않고 모든 주소에 여는 포트  ports = ["*"]   (docker 가 고른 포트라 번호로 허용할 수 없다)
  provider 서비스(호스트에서 프로그램 실행) (허용하지 않는다)
  모르는 항목, 모르는 볼륨·네트워크 드라이버  (허용하지 않는다. signet 이 검사할 줄 알게 된 뒤에 쓴다)

compose 가 설정을 합치면서 읽어 버리는 파일(include·extends 의 파일, include 의 env_file, label_file)은 결과에
경로가 남지 않는다. 그래서 합치기 전에 compose 파일을 따로 읽어 배포 폴더 밖의 것을 막는다(outside_reads, binds 로 허용).

시간대 파일(TIME_FILES)은 읽기 전용이면 허용 목록에 없어도 된다.

Dockerfile 의 RUN 은 빌드 샌드박스 안에서 돌므로 검사하지 않는다.

막지 않는 것: 다른 스택의 볼륨·네트워크를 external 로 붙이는 것, 다른 스택이 쓰는 이미지 이름으로
빌드하는 것. 스택끼리 서로 믿지 못하는 서버라면 스택을 다른 서버로 나눈다.
"""
import ipaddress
import os
import re
import stat

# 허용 목록의 항목([stacks.<이름>.allow]). common.ALLOW_KEYS 와 같아야 한다
ALLOW = ("binds", "cap_add", "devices", "security_opt", "gpus", "privileged", "host", "ports", "networks")
TIME_FILES = ("/etc/localtime", "/etc/timezone")        # 시간대를 맞추려고 흔히 마운트하는 파일. 읽기 전용이면 통과한다
DB_PORTS = {1433, 3306, 5432, 6379, 9200, 11211, 27017}       # 보통 같은 compose 안에서만 쓰는 데이터베이스·캐시의 포트
DEFAULT_CAPS = {"AUDIT_WRITE", "CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL", "MKNOD", "NET_BIND_SERVICE",
                "NET_RAW", "SETFCAP", "SETGID", "SETPCAP", "SETUID", "SYS_CHROOT"}        # docker 가 항상 주는 권한
HOST_KEYS = ("network_mode", "pid", "ipc", "userns_mode", "cgroup", "uts")

# ── 아는 항목 ──
# 그냥 통과하는 항목: 컨테이너 안의 일이거나, 호스트에 닿더라도 docker 가 정한 범위 안의 값이다.
SERVICE_PLAIN = frozenset((
    "annotations", "attach", "blkio_config", "cap_drop", "command", "configs", "container_name",
    "cpu_count", "cpu_percent", "cpu_period", "cpu_quota", "cpu_rt_period", "cpu_rt_runtime", "cpu_shares",
    "cpus", "cpuset", "depends_on", "develop", "dns", "dns_opt", "dns_search", "domainname", "entrypoint",
    "environment", "expose", "extra_hosts", "group_add", "healthcheck", "hostname", "image", "init",
    "isolation", "labels", "links", "mac_address", "mem_limit", "mem_reservation", "mem_swappiness",
    "memswap_limit", "pids_limit", "platform", "profiles",
    "pull_policy", "pull_refresh_after", "read_only", "restart", "secrets", "shm_size", "stdin_open",
    "stop_grace_period", "stop_signal", "storage_opt", "sysctls", "tmpfs", "tty", "ulimits", "user",
    "working_dir"))
# 아래 violations 가 값을 보고 판단하는 항목
SERVICE_CHECKED = frozenset(HOST_KEYS + (
    "build", "cap_add", "cgroup_parent", "deploy", "device_cgroup_rules", "devices", "env_file",
    "external_links", "gpus", "label_file", "networks", "post_start", "pre_stop", "privileged", "provider",
    "runtime", "security_opt", "use_api_socket", "volumes", "volumes_from",
    "ports", "oom_kill_disable", "oom_score_adj", "scale", "logging", "log_driver", "log_opt"))
MAX_REPLICAS = 20           # scale, deploy.replicas 의 상한(컨테이너 수백 개로 서버를 멈추지 못하게)
LOG_DRIVERS = (None, "", "json-file", "local", "none", "journald")    # 호스트 밖 주소로 보내지 않는 것
LOG_ADDRESS_OPTS = ("syslog-address", "fluentd-address", "gelf-address", "splunk-url", "awslogs-endpoint")
BUILD_KEYS = frozenset((
    "context", "dockerfile", "dockerfile_inline", "args", "ssh", "cache_from", "cache_to", "additional_contexts",
    "entitlements", "extra_hosts", "isolation", "labels", "network", "no_cache", "platforms", "privileged",
    "pull", "secrets", "shm_size", "tags", "target", "ulimits", "provenance", "sbom"))
DEPLOY_KEYS = frozenset((
    "mode", "replicas", "labels", "update_config", "rollback_config", "restart_policy", "placement",
    "endpoint_mode", "resources"))
TOP_KEYS = frozenset(("name", "services", "networks", "volumes", "secrets", "configs"))
NETWORK_KEYS = frozenset(("name", "driver", "driver_opts", "external", "internal", "attachable", "ipam", "labels",
                          "enable_ipv4", "enable_ipv6"))
NETWORK_DRIVERS = (None, "", "bridge", "overlay", "none", "null")       # host 는 따로 본다
IPAM_KEYS = frozenset(("driver", "config"))
IPAM_CONFIG_KEYS = frozenset(("subnet", "ip_range", "gateway", "aux_addresses"))
PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
NETWORK_OPTS = frozenset(("com.docker.network.driver.mtu", "com.docker.network.bridge.enable_icc"))
VOLUME_KEYS = frozenset(("name", "driver", "driver_opts", "external", "labels"))
FILE_KEYS = frozenset(("name", "file", "environment", "content", "external", "labels"))     # secrets·configs
MOUNT_TYPES = ("bind", "volume", "tmpfs", "image")
CACHE_TYPES = ("registry", "inline", "gha")             # 호스트 경로를 쓰지 않는 캐시. local 은 경로를 검사한다
# docker 가 이름으로 읽는 것. / 로 시작하는 볼륨 이름은 호스트 경로가 된다("/:/host")
DOCKER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
READS = ("include", "extends", "label_file")            # compose 가 합치면서 읽고 결과에는 경로를 남기지 않는 항목
MAX_FILES = 64                                          # 따라가며 읽는 compose 파일 수
REMOTE_FILE = re.compile(r"://|^(git@|github\.com/|oci:)")
# 빌드 경로에 쓸 수 있는 "xx:" 형식. 모르는 "xx://" 는 받지 않는다(bake 는 cwd:///etc 를 호스트의 /etc 로 읽는다)
REMOTE_CONTEXT = ("docker-image://", "service:", "target:", "http://", "https://", "git://", "ssh://", "git@")


def _inside(path, roots):
    """path 가 roots 중 하나이거나 그 아래인가. 심볼릭 링크를 풀어서 본다."""
    real = os.path.realpath(path)
    for r in roots:
        rr = os.path.realpath(r)
        if real == rr or real.startswith(rr.rstrip("/") + "/"):
            return True
    return False


def _steps(path):
    """path 를 열 때 커널이 거쳐 가는 모든 자리. 심볼릭 링크는 링크가 있는 자리와 가리키는 곳을 모두 담는다.
    링크가 끝없이 이어지면 None."""
    out, cur, links = [], "", 0
    todo = [x for x in path.split("/") if x][::-1]
    while todo:
        part = todo.pop()
        if part == ".":
            continue
        if part == "..":
            cur = cur.rpartition("/")[0]
            continue
        here = f"{cur}/{part}"
        out.append(here)
        try:
            target = os.readlink(here)
        except (OSError, ValueError):
            cur = here
            continue
        links += 1
        if links > 40:
            return None
        if target.startswith("/"):
            cur = ""
        todo += [x for x in target.split("/") if x][::-1]
    return out


def _passes(path, top):
    """path 를 여는 길에 top 폴더 안의 자리가 하나라도 있는가(top 자체는 아니다). 판단할 수 없으면 참.

    닿는 곳만 보면 안 된다. 지금은 배포 폴더 안을 가리키는 링크라도, top 에 쓸 수 있는 컨테이너가 바꿔 놓을 수 있다.
    """
    for p in {path, os.path.normpath(path)}:         # compose 는 .. 을 글자로 풀고, 커널은 링크를 따라가며 푼다
        steps = _steps(p)
        if steps is None or any(s.startswith(top) for s in steps):
            return True
    return False


def _bad_scheme(v):
    """빌드 경로가 signet 이 모르는 "xx://" 인가."""
    return isinstance(v, str) and "://" in v and not v.startswith(REMOTE_CONTEXT + ("oci-layout://",))


def _private_ip(v):
    """포트를 여는 주소가 이 호스트 안이나 사설망의 한 주소인가. 비었거나 모든 주소(0.0.0.0, ::, ::0,
    ::ffff:0.0.0.0 …)이거나 공인 주소이거나 읽을 수 없으면 False."""
    if not isinstance(v, str) or not v.strip():
        return False
    try:
        ip = ipaddress.ip_address(v.strip().strip("[]"))
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return not ip.is_unspecified and (ip.is_loopback or ip.is_private) and not ip.is_multicast


def _list(v):
    """허용 목록의 값들(문자열). 포트처럼 숫자로 적은 것도 문자열로 읽는다."""
    if not isinstance(v, list):
        return []
    return [str(x) if isinstance(x, int) and not isinstance(x, bool) else x for x in v
            if isinstance(x, str) or (isinstance(x, int) and not isinstance(x, bool))]


def _docker_name(v):
    return isinstance(v, str) and DOCKER_NAME.fullmatch(v) is not None


def _empty(v):
    return v is None or v == "" or v == [] or v == {}


def _unknown(where, d, known):
    """d 에서 known 에 없고 비어 있지 않은 항목의 이름. x- 로 시작하는 확장 항목은 compose 가 쓰지 않는다."""
    if not isinstance(d, dict):
        return []
    return [f"{where}: {k} — signet 이 검사하지 않는 항목이라 받지 않음"
            for k in sorted(d) if k not in known and not str(k).startswith("x-") and not _empty(d[k])]


def read_allow(st):
    a = st.get("allow") if isinstance(st.get("allow"), dict) else {}
    return {k: _list(a.get(k)) for k in ALLOW}


def _gpu_only(reqs, need_cap):
    """장치 요청이 GPU 뿐인가. need_cap: capabilities 에 gpu 가 있어야 한다(deploy). gpus 항목은 compose 가 채운다."""
    if reqs == "all":
        return True
    return isinstance(reqs, list) and all(
        isinstance(r, dict) and r.get("driver") in (None, "", "nvidia")
        and ("gpu" in (r.get("capabilities") or []) if need_cap else r.get("capabilities") in (None, []) or "gpu" in r["capabilities"])
        for r in reqs)


def _time_file(vol):
    """시간대 파일을 읽기 전용으로 마운트한 것인가. 서버에 그 파일이 없으면 docker 가 같은 이름의 폴더를 만드므로 받지 않는다."""
    b = vol.get("bind") if isinstance(vol.get("bind"), dict) else {}
    return vol.get("source") in TIME_FILES and vol.get("read_only") is True and not b.get("selinux") \
        and os.path.isfile(vol["source"])


def suggest(found, allow=None):
    """violations 의 결과에서, 허용 목록에 무엇을 더하면 통과하는지 뽑는다. 반환: {항목: [값, …]}

    허용할 수 없는 것(빌드 컨텍스트 등)은 들어가지 않는다. allow 를 주면 이미 허용한 것에 더한 전체를 돌려준다.
    """
    need = {k: list((allow or {}).get(k) or []) for k in ALLOW}
    pats = (("binds", r"^.*?: 호스트 경로 (\S+) \("), ("cap_add", r"^.*?: cap_add (\S+) — "),
            ("devices", r"^.*?: device (\S+) — "), ("security_opt", r"^.*?: security_opt (\S+) — "),
            ("gpus", r"^([^:]+): .* allow\.gpus$"), ("privileged", r"^([^:]+): .* allow\.privileged$"), ("host", r"^([^:]+): .* allow\.host$"),
            ("ports", r"^.*?: 모든 주소에 여는 포트 (\S+) — "),
            ("networks", r"^.*?: 외부 네트워크 (\S+) — "))
    for line in found:
        for key, pat in pats:
            m = re.match(pat, line)
            if m:
                if m.group(1) not in need[key]:
                    need[key].append(m.group(1))
                break
    return {k: v for k, v in need.items() if v}


def _free_port(want, taken):
    """이 서버에서 비어 있는 포트. want 를 쓸 수 있으면 그대로, 아니면 3001 부터 찾는다. 고른 것은 taken 에 더한다."""
    port = want if want and want >= 1024 and want not in taken else next(p for p in range(3001, 65536) if p not in taken)
    taken.add(port)
    return port


def _port_advice(name, pub, cfg, taken):
    svc = cfg["services"].get(name) or {}
    if pub in ("80", "443") and {"80", "443"} <= {str(p.get("published")) for p in svc.get("ports") or [] if isinstance(p, dict)}:
        return ["도메인과 HTTPS 를 맡는 프록시라면 허용합니다. 서버에 이미 프록시가 있으면 이 서비스를 빼고, 웹 서비스의 포트를 127.0.0.1 에 엽니다"]
    for p in svc.get("ports") or []:
        now = str(p.get("published") or "0") if isinstance(p, dict) else ""
        if not isinstance(p, dict) or _private_ip(p.get("host_ip")) or now != ("0" if pub == "*" else pub):
            continue
        target = p.get("target")
        tail = f"{target}" + ("/udp" if p.get("protocol") == "udp" else "")
        ip = p.get("host_ip") or ""
        was = (f"[{ip}]:" if ":" in ip else f"{ip}:" if ip else "") + (f"{pub}:" if pub != "*" else "") + tail
        free = _free_port(int(pub) if pub.isdigit() else None, taken)
        if target in DB_PORTS:
            return [f"바꾸기: 이 ports 줄을 지웁니다. 같은 compose 의 다른 서비스는 지금처럼 {name}:{target} 주소로 접속합니다",
                    f'서버 안에서도 접속해야 하면 "{was}" → "127.0.0.1:{free}:{tail}"']
        out = [f'바꾸기: "{was}" → "127.0.0.1:{free}:{tail}"',
               f"프록시가 연결할 주소: 127.0.0.1:{free} (프록시도 컨테이너면 ports 를 지우고 프록시의 네트워크에 붙입니다)"]
        if pub in ("80", "443"):
            out.append("이 서비스가 도메인과 HTTPS 를 맡는 프록시라면 바꾸지 말고 허용합니다")
        return out
    return []


def advice(line, cfg, taken):
    """violations 의 한 줄에 대해 compose 파일을 어떻게 고치면 되는지. 반환: 안내 줄들(없으면 빈 목록).

    taken: 이 서버에서 이미 쓰는 포트 번호의 집합. 제안한 포트를 여기에 더해, 여러 줄에 같은 포트를 제안하지 않는다.
    """
    m = re.match(r"^(.*?): 모든 주소에 여는 포트 (\S+) — ", line)
    if m:
        return _port_advice(m.group(1), m.group(2), cfg, taken)
    m = re.match(r"^.*?: 호스트 경로 (\S+) \((→ )?", line)
    if m:
        path = m.group(1)
        if os.path.basename(path) == "docker.sock":
            return ["docker.sock 을 쓰는 컨테이너는 서버 전체를 다룰 수 있습니다. 컨테이너를 자동으로 업데이트하려는 것이면 "
                    "signet 이 하는 일이니 이 서비스를 뺍니다"]
        if path in TIME_FILES:
            return ["바꾸기: 끝에 :ro 를 붙입니다. 서버에 이 파일이 없으면 이 줄을 지우고 environment 에 TZ 를 적습니다"]
        return ["바꾸기: 이름 붙은 볼륨이나 배포 폴더 안의 경로(./data)를 씁니다. 이미 쓰던 데이터가 있으면 바꾸지 말고 허용합니다"] \
            if m.group(2) else []
    if re.match(r"^.*?: 외부 네트워크 ", line):
        return ["프록시와 함께 쓰는 네트워크가 맞으면 허용합니다"]
    if re.match(r"^.*?: network_mode = host — ", line):
        return ['바꾸기: network_mode 를 지우고 ports 에 "127.0.0.1:<포트>:<컨테이너 포트>" 를 적습니다']
    m = re.match(r"^.*?: cap_add (\S+) — ", line)
    if m and m.group(1).upper().removeprefix("CAP_") in DEFAULT_CAPS:
        return ["docker 가 기본으로 주는 권한입니다. cap_drop 을 쓰지 않는 서비스면 지워도 됩니다"]
    return []


def _local_path(v, base):
    """빌드에 쓰는 경로 값을 호스트 경로로. 원격(이미지·git·URL)이면 None. 상대 경로는 base 기준."""
    if not isinstance(v, str) or not v:
        return None
    if v.startswith("oci-layout://"):
        v = v[len("oci-layout://"):].split("@", 1)[0].split(":", 1)[0] or "/"
    elif v.startswith(REMOTE_CONTEXT):              # 모르는 "xx://" 는 원격으로 치지 않고 경로로 검사한다
        return None
    return v if v.startswith("/") else os.path.join(base, v)


def _cache_attrs(entry):
    """cache_from·cache_to 의 한 값. "type=local,src=/x" → {"type": "local", "src": "/x"}. 이미지 이름만 적은 것은 registry."""
    if not isinstance(entry, str) or '"' in entry:      # 따옴표로 묶은 CSV 는 buildx 와 다르게 읽을 수 있다
        return None
    if "=" not in entry:
        return {"type": "registry", "ref": entry}
    out = {}
    for part in entry.split(","):
        k, _, v = part.partition("=")
        out[k.strip().lower()] = v.strip()
    out.setdefault("type", "registry")
    return out


def wrap_yaml(text):
    """compose 파일 하나를, compose 가 뜻을 풀지 않고 그대로 돌려주는 확장 항목(x-f0, x-f1 …)에 담는다. 못 담으면 None.

    표준 라이브러리에는 YAML 을 읽는 것이 없고, 따로 만들면 compose 와 다르게 읽는 경우가 생긴다. 그래서 compose 에게
    읽힌다. 줄마다 두 칸을 들여 쓰므로 문서 구분(---)은 미리 나누고, YAML 이 줄바꿈으로 치는 드문 글자는 받지 않는다.
    """
    text = text.removeprefix("\ufeff").replace("\r\n", "\n")
    if re.search("[\r\x85\u2028\u2029\ufeff\0]", text):
        return None
    docs = [[]]
    for line in text.split("\n"):
        if re.match(r"(---|\.\.\.)(\s|$)", line):       # 맨 앞 칸의 --- 와 ... 는 어디서나 문서 경계다
            docs.append([])
            line = "   " + line[3:]
        docs[-1].append("  " + line)
    return "services: {x: {image: x}}\n" + "".join(f"x-f{i}:\n" + "\n".join(d) + "\n" for i, d in enumerate(docs))


def _may_read(text):
    """READS 의 항목이 있을 수 있는 파일인가. 단어가 없어도 이스케이프나 태그(!!binary)로 적을 수 있으면 참."""
    return any(w in text for w in READS + ("\\", "!")) or re.search(r"(?m)^\ufeff?%", text) is not None


def _read_plain(path, limit):
    """보통 파일만 limit 바이트까지 읽는다. FIFO·장치 파일은 열다가 멈추지 않고 OSError 로 알린다.

    배포 폴더를 쓰기로 마운트한 컨테이너가 compose 파일 자리에 FIFO 를 만들어 둘 수 있다. 그냥 열면 쓰는 쪽이
    붙을 때까지 기다리는데, 이 검사는 배포 잠금을 잡고 돌아서 모든 스택의 배포가 같이 멈춘다.
    """
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"보통 파일이 아님: {path}")
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read(limit)
    finally:
        os.close(fd)


def _plain(path):
    """compose 가 열어도 멈추지 않는 것인가: 없거나 보통 파일이거나 폴더(compose 가 오류로 알린다)."""
    try:
        mode = os.stat(path).st_mode
    except OSError:
        return True
    return stat.S_ISREG(mode) or stat.S_ISDIR(mode)


def outside_reads(deploy_dir, files, binds, parse):
    """compose 가 설정을 합치면서 읽을 파일 중 배포 폴더 밖의 것. 반환: 막을 것의 문구들.

    files: compose 가 여는 파일의 절대 경로들. 서버에만 있는 파일(override, .env 의 COMPOSE_FILE 이 가리키는 것)도
    똑같이 본다. 배포 폴더를 쓰기로 마운트한 컨테이너가 만들 수 있어 관리자가 쓴 것인지 알 수 없다.
    parse(텍스트): wrap_yaml 로 담은 것을 compose 로 읽어 (dict, 오류)를 돌려준다. 경로의 기준은 compose 와 같다: files 는 모두
    맨 처음 파일의 폴더(배포 폴더가 아닐 수 있다), include 는 project_directory(없으면 첫 파일의 폴더), extends 는 그 파일의 폴더.
    """
    dd = deploy_dir.rstrip("/")
    roots = [dd] + [b for b in binds if b.startswith("/")]
    out, seen = [], set()
    top = os.path.dirname(os.path.normpath(files[0])) if files else dd
    todo = [(os.path.normpath(f), top) for f in files]
    while todo:
        path, base = todo.pop()
        if (path, base) in seen:
            continue
        seen.add((path, base))
        shown = path[len(dd) + 1:] if path.startswith(dd + "/") else path
        if len(seen) > MAX_FILES:
            out.append(f"{shown}: compose 파일이 너무 많음")
            break
        if not _inside(path, roots):
            out.append(f"{shown}: 배포 폴더 밖의 파일을 가리킴 — 허용하려면 allow.binds")
            continue
        try:
            raw = _read_plain(path, (1 << 20) + 1)
            text = raw.decode("utf-8")
        except FileNotFoundError:
            continue                                 # compose 가 없다고 알린다
        except (OSError, UnicodeDecodeError):
            raw = text = None
        if text is None or len(raw) > 1 << 20:
            out.append(f"{shown}: compose 파일을 읽을 수 없음 (UTF-8, 1MB 까지)")
            continue
        if not _may_read(text):
            continue
        wrapped = wrap_yaml(text)
        got, err = parse(wrapped) if wrapped is not None else (None, "쓸 수 없는 줄바꿈 글자가 있음")
        if got is None:
            out.append(f"{shown}: {err}")
            continue

        def look(what, p, at):
            """p 를 compose 가 여는 절대 경로로. 막을 것이면 적고 None."""
            why = None
            if not isinstance(p, str) or not p:
                why = "형식 오류"
            elif "$" in p or p.startswith("~"):
                why = f"경로 {p} 에 변수나 ~ 를 쓸 수 없음"
            elif REMOTE_FILE.search(p):
                why = f"원격 파일 {p} 는 쓸 수 없음"
            if why is None:
                full = p if p.startswith("/") else f"{at}/{p}"
                norm = os.path.normpath(full)        # compose 는 .. 을 글자로 풀고, 커널은 링크를 따라가며 푼다
                if _inside(full, roots) and _inside(norm, roots):
                    if _plain(norm):
                        return norm
                    why = f"{p} 는 보통 파일이 아님 (FIFO·장치 파일은 읽다가 멈춘다)"
                else:
                    why = f"배포 폴더 밖의 파일 {p} 를 읽음 — 허용하려면 allow.binds"
            out.append(f"{shown}: {what} — {why}")
            return None

        many = lambda v: v if isinstance(v, list) else [] if v is None else [v]     # noqa: E731
        for doc in got:
            if not isinstance(doc, dict):
                continue
            for inc in many(doc.get("include")):
                it = inc if isinstance(inc, dict) else {"path": inc}
                paths = [look("include", p, base) for p in many(it.get("path")) or [None]]
                pd = it.get("project_directory")
                at = look("include 의 project_directory", pd, base) if pd else os.path.dirname(paths[0] or "") or None
                envs = many(it.get("env_file"))
                for e in envs:
                    if e != "/dev/null":
                        look("include 의 env_file", e, base)
                if not envs and at and os.path.lexists(f"{at}/.env"):
                    look("include 의 폴더에 있는 .env", f"{at}/.env", base)
                for p in paths:
                    if p and at:
                        todo.append((p, at))
            svcs = doc.get("services")
            for name, svc in svcs.items() if isinstance(svcs, dict) else []:
                if not isinstance(svc, dict):
                    continue
                ext = svc.get("extends")
                if isinstance(ext, dict) and ext.get("file") is not None:
                    p = look(f"{name} 의 extends", ext["file"], base)
                    if p:
                        todo.append((p, os.path.dirname(p)))
                for lf in many(svc.get("label_file")):
                    look(f"{name} 의 label_file", lf, base)
    return out


def violations(cfg, deploy_dir, allow, held=()):
    """compose config(JSON 을 읽은 dict)에서 허용하지 않은 것의 목록. 비어 있으면 통과.

    held: 이 스택의 컨테이너가 지금 쓰기로 마운트한 호스트 폴더 [(누가, 경로)]. 앞 배포의 컨테이너는 검사와
    교체 사이에도 돌고 있어서, 새 설정에서 뺀 서비스라도 경로를 링크로 바꿔 놓을 수 있다.
    """
    out = []
    dd = deploy_dir.rstrip("/")
    if not isinstance(cfg, dict) or not isinstance(cfg.get("services"), dict):
        return ["compose 설정을 읽을 수 없음"]
    binds_ok = [b for b in allow["binds"] if b.startswith("/")]
    caps = {x.upper().removeprefix("CAP_") for x in allow["cap_add"]}

    used = []        # 배포 폴더 안에서 docker·compose 가 올릴 때 다시 읽는 경로: (누가, 무엇, 경로)
    rw = list(held)  # 쓰기로 마운트하는 바인드의 원본: (누가, 경로)

    def host_path(svc, what, src):
        if isinstance(src, str) and src.startswith("/"):
            used.append((svc, what, src))
        if not isinstance(src, str) or not src.startswith("/"):
            out.append(f"{svc}: {what} 의 경로를 알 수 없음")
        elif not _inside(src, [dd]) and not _inside(src, binds_ok):
            out.append(f"{svc}: 호스트 경로 {src} ({what}) — 허용하려면 allow.binds")

    out += _unknown("compose", cfg, TOP_KEYS)
    named = cfg.get("volumes") if isinstance(cfg.get("volumes"), dict) else {}
    nets = cfg.get("networks") if isinstance(cfg.get("networks"), dict) else {}
    # 이름이 host 인 외부 네트워크에 붙이면 network_mode: host 와 같다
    host_nets = {k for k, n in nets.items()
                 if isinstance(n, dict) and (n.get("name") == "host" or n.get("driver") == "host")}
    for name, svc in cfg["services"].items():
        if not isinstance(svc, dict):
            out.append(f"{name}: 형식 오류")
            continue
        out += _unknown(name, svc, SERVICE_PLAIN | SERVICE_CHECKED)
        if svc.get("provider") is not None:          # compose 가 호스트에서 그 이름의 프로그램을 실행한다
            out.append(f"{name}: provider 서비스는 쓸 수 없음 (호스트에서 프로그램을 실행한다)")
        if svc.get("privileged") and name not in allow["privileged"]:
            out.append(f"{name}: privileged — 허용하려면 allow.privileged")
        # 모든 주소에 여는 포트: docker 가 방화벽(ufw 등)보다 앞에서 연다. 주소를 정해 열거나(127.0.0.1:8080:80)
        # 서버 설정에서 그 포트를 허용한다. 주소를 정한 포트는 전처럼 받는다.
        for p in svc.get("ports") or []:
            if not isinstance(p, dict):
                out.append(f"{name}: ports 형식 오류")
                continue
            if not _private_ip(p.get("host_ip")):
                pub = "?" if _empty(p.get("published")) or str(p["published"]) == "0" else str(p["published"])     # 0 도 "아무 포트"다
                if pub == "?":
                    # 호스트 포트를 적지 않으면 docker 가 빈 포트를 골라 연다. 허용한 번호(allow.ports)와 비교할 것이 없다
                    if "*" not in allow["ports"]:
                        out.append(f"{name}: 모든 주소에 여는 포트 * — 호스트 포트를 적지 않은 {p.get('target')} 은 docker 가 고른 "
                                   f"포트로 열린다. 포트와 주소를 정하거나(127.0.0.1:8080:{p.get('target')}) 허용하려면 allow.ports 에 \"*\"")
                elif pub not in allow["ports"] and "*" not in allow["ports"]:
                    out.append(f"{name}: 모든 주소에 여는 포트 {pub} — 주소를 정하거나(127.0.0.1:{pub}:{p.get('target')}) 허용하려면 allow.ports")
        # 호스트가 메모리에 몰릴 때 호스트 프로세스(sshd 등)보다 오래 살아남게 하는 설정
        if (isinstance(svc.get("oom_score_adj"), int) and svc["oom_score_adj"] < 0 or svc.get("oom_kill_disable")) \
                and name not in allow["privileged"]:
            out.append(f"{name}: oom_score_adj 음수·oom_kill_disable — 허용하려면 allow.privileged")
        reps = [svc.get("scale"), (svc.get("deploy") or {}).get("replicas") if isinstance(svc.get("deploy"), dict) else None]
        if any(isinstance(r, int) and r > MAX_REPLICAS for r in reps):
            out.append(f"{name}: 컨테이너 수가 {MAX_REPLICAS} 개를 넘는다 (scale·deploy.replicas)")
        lg = svc.get("logging") if isinstance(svc.get("logging"), dict) else {}
        drv = lg.get("driver", svc.get("log_driver"))
        opts = lg.get("options") if isinstance(lg.get("options"), dict) else (svc.get("log_opt") or {})
        if drv not in LOG_DRIVERS or (isinstance(opts, dict) and any(k in opts for k in LOG_ADDRESS_OPTS)):
            if name not in allow["host"]:
                out.append(f"{name}: 로그 드라이버 {drv} (docker 가 호스트에서 다른 곳으로 보낸다) — 허용하려면 allow.host")
        if svc.get("use_api_socket") and name not in allow["privileged"]:
            out.append(f"{name}: use_api_socket (docker 소켓을 넘겨준다) — 허용하려면 allow.privileged")
        for hook in ("post_start", "pre_stop"):
            if any(isinstance(h, dict) and h.get("privileged") for h in svc.get(hook) or []) \
                    and name not in allow["privileged"]:
                out.append(f"{name}: {hook} 의 privileged — 허용하려면 allow.privileged")
        if not _empty(svc.get("cgroup_parent")) and name not in allow["privileged"]:
            out.append(f"{name}: cgroup_parent (호스트의 다른 cgroup 아래에 둔다) — 허용하려면 allow.privileged")
        if svc.get("runtime") not in (None, "", "runc") and name not in allow["privileged"]:
            out.append(f"{name}: runtime {svc.get('runtime')} — 허용하려면 allow.privileged")
        if not _empty(svc.get("gpus")) and name not in allow["privileged"]:
            gpu = _gpu_only(svc["gpus"], False)
            if not (gpu and name in allow["gpus"]):
                out.append(f"{name}: gpus (호스트의 장치를 넘겨준다) — 허용하려면 allow.{'gpus' if gpu else 'privileged'}")
        dep = svc.get("deploy")
        if not _empty(dep):
            if not isinstance(dep, dict):
                out.append(f"{name}: deploy 형식 오류")
            else:
                out += _unknown(f"{name}: deploy", dep, DEPLOY_KEYS)
                res = dep.get("resources") if isinstance(dep.get("resources"), dict) else {}
                devs = [r["devices"] for r in res.values() if isinstance(r, dict) and not _empty(r.get("devices"))]
                gpu = all(_gpu_only(d, True) for d in devs)
                if devs and name not in allow["privileged"] and not (gpu and name in allow["gpus"]):
                    out.append(f"{name}: deploy.resources 의 devices (GPU 등 호스트 장치) — 허용하려면 allow.{'gpus' if gpu else 'privileged'}")
        sn = svc.get("networks")
        # 서버에서 만든 외부 네트워크에 붙는 것은 허용한 것만. 그 네트워크의 다른 컨테이너(docker 소켓 프록시,
        # 다른 스택의 DB 등)에 닿기 때문이다.
        for n in sorted(set(sn) if isinstance(sn, (dict, list)) else {"default"}):
            net = nets.get(n) if isinstance(nets.get(n), dict) else {}
            ext = net.get("name") or n
            # external 을 적지 않아도 이름이 이 프로젝트의 것이 아니면, compose 는 그 이름의 남의 네트워크에 붙인다
            own = ext == f"{cfg.get('name')}_{n}" or (n not in nets and n == "default")
            if (net.get("external") or not own) and n not in host_nets and ext not in allow["networks"]:
                out.append(f"{name}: 외부 네트워크 {ext} — 허용하려면 allow.networks")
        for n in sorted((set(sn) if isinstance(sn, (dict, list)) else {"default"}) & host_nets):
            if name not in allow["host"]:
                out.append(f"{name}: 네트워크 {n} 은 호스트의 네트워크 — 허용하려면 allow.host")
        nm = svc.get("network_mode")            # 이름을 적으면 서버에 있는 그 네트워크에 붙는다(external 과 같다)
        if not _empty(nm) and nm not in ("none", "bridge", "default", "host") \
                and not str(nm).startswith(("service:", "container:")) and nm not in allow["networks"]:
            out.append(f"{name}: 외부 네트워크 {nm} — 허용하려면 allow.networks")
        for k in HOST_KEYS:
            v = svc.get(k)
            if isinstance(v, str) and (v == "host" or v.startswith("container:")) and name not in allow["host"]:
                out.append(f"{name}: {k} = {v} — 허용하려면 allow.host")
        if not _empty(svc.get("external_links")) and name not in allow["host"]:
            out.append(f"{name}: external_links (이 프로젝트 밖의 컨테이너에 붙는다) — 허용하려면 allow.host")
        for cap in _list(svc.get("cap_add")):
            if cap.upper().removeprefix("CAP_") not in caps:
                out.append(f"{name}: cap_add {cap} — 허용하려면 allow.cap_add")
        for dev in svc.get("devices") or []:
            src = dev.get("source") if isinstance(dev, dict) else str(dev).split(":")[0]
            up = ".." in str(src).split("/")        # /dev/dri/../sda 처럼 허용한 폴더를 벗어나는 표기
            if not any(src == d or not up and str(src).startswith(d.rstrip("/") + "/") for d in allow["devices"]):
                out.append(f"{name}: device {src} — 허용하려면 allow.devices")
        if svc.get("device_cgroup_rules") and name not in allow["privileged"]:
            out.append(f"{name}: device_cgroup_rules — 허용하려면 allow.privileged")
        for opt in _list(svc.get("security_opt")):
            o = opt.replace("=", ":").lower()
            # 조이는 쪽(no-new-privileges)만 그냥 통과한다. 직접 만든 seccomp·apparmor 프로필도 푸는 쪽일 수 있다
            if o not in ("no-new-privileges", "no-new-privileges:true") and opt not in allow["security_opt"]:
                out.append(f"{name}: security_opt {opt} — 허용하려면 allow.security_opt")
        for vf in _list(svc.get("volumes_from")):
            if vf.startswith("container:") and name not in allow["host"]:
                out.append(f"{name}: volumes_from {vf} — 허용하려면 allow.host")
        for vol in svc.get("volumes") or []:
            if not isinstance(vol, dict):
                out.append(f"{name}: volumes 형식 오류")
            elif vol.get("type") == "bind":
                if not _time_file(vol):
                    host_path(name, f"→ {vol.get('target')}", vol.get("source"))
                if not vol.get("read_only") and isinstance(vol.get("source"), str):
                    rw.append((name, vol["source"]))
            elif vol.get("type") not in MOUNT_TYPES:
                out.append(f"{name}: 마운트 종류 {vol.get('type')}")
            elif vol.get("type") == "volume" and not _empty(vol.get("source")) and vol["source"] not in named \
                    and not _docker_name(vol["source"]):
                out.append(f"{name}: 볼륨 이름 {vol['source']} 을 쓸 수 없음")
        for key in ("env_file", "label_file"):       # 다른 스택의 .env 같은 호스트 파일을 읽어 들인다
            files = svc.get(key)
            for ef in files if isinstance(files, list) else [files] if files else []:
                p = ef.get("path") if isinstance(ef, dict) else ef
                host_path(name, key, p if not isinstance(p, str) or p.startswith("/") else f"{dd}/{p}")
        b = svc.get("build")
        if isinstance(b, dict):
            out += _unknown(f"{name}: build", b, BUILD_KEYS)
            extra = b.get("additional_contexts") or {}
            for what, v in [("context", b.get("context")), ("dockerfile", b.get("dockerfile"))] + \
                    [(f"additional_contexts.{k}", v) for k, v in extra.items()]:
                if _bad_scheme(v) or (what == "dockerfile" and isinstance(v, str) and "://" in v):
                    out.append(f"{name}: 빌드 {what} 에 쓸 수 없는 주소 ({v[:120]})")
            ctx = None if _bad_scheme(b.get("context")) else _local_path(b.get("context") or ".", dd)
            if ctx is not None:
                used.append((name, "빌드 context", ctx))
            if ctx is not None and not _inside(ctx, [dd]):
                out.append(f"{name}: 빌드 context 가 배포 폴더 밖 ({ctx})")
            for k, v in extra.items():
                p = None if _bad_scheme(v) else _local_path(v, dd)
                if p is not None:
                    used.append((name, f"빌드 additional_contexts.{k}", p))
                if p is not None and not _inside(p, [dd]):
                    out.append(f"{name}: 빌드 additional_contexts.{k} 가 배포 폴더 밖 ({p})")
            df = b.get("dockerfile")
            if isinstance(df, str) and df and "://" not in df and ctx is not None:      # 원격 컨텍스트의 Dockerfile 은 그 안에 있다
                p = df if df.startswith("/") else os.path.join(ctx, df)
                used.append((name, "빌드 dockerfile", p))
                if not _inside(p, [dd]):
                    out.append(f"{name}: 빌드 dockerfile 이 배포 폴더 밖 ({p})")
            elif isinstance(df, str) and df.startswith("/"):       # 원격 context 에 호스트의 파일을 Dockerfile 로 준다
                out.append(f"{name}: 빌드 dockerfile 이 배포 폴더 밖 ({df[:120]}) — 원격 context 에는 그 안의 Dockerfile 만 쓴다")
            for key in ("cache_from", "cache_to"):
                for entry in b.get(key) or []:
                    at = _cache_attrs(entry)
                    if at is None:
                        out.append(f"{name}: build.{key} 형식 오류")
                    elif at["type"] == "local":          # 호스트 경로를 읽고(src) 쓴다(dest)
                        host_path(name, f"build.{key}", at.get("dest" if key == "cache_to" else "src"))
                    elif at["type"] not in CACHE_TYPES:
                        out.append(f"{name}: build.{key} type={at['type']} — signet 이 검사하지 않는 캐시 종류라 받지 않음")
            if b.get("privileged") and name not in allow["privileged"]:
                out.append(f"{name}: build.privileged — 허용하려면 allow.privileged")
            if b.get("entitlements") and name not in allow["privileged"]:
                out.append(f"{name}: build.entitlements — 허용하려면 allow.privileged")
            for key in _ssh_paths(b.get("ssh")):     # 호스트의 키 파일을 빌드에 빌려준다(다른 저장소의 배포 키 등)
                host_path(name, "build.ssh", key)
            if b.get("network") == "host" and name not in allow["host"]:
                out.append(f"{name}: build.network = host — 허용하려면 allow.host")
        elif not _empty(b):
            out.append(f"{name}: build 형식 오류")
    # file: 로 호스트 파일을 컨테이너나 빌드에 넣는다. 서비스가 가리키든 build.secrets 가 가리키든 전부 본다
    for kind in ("secrets", "configs"):
        top = cfg.get(kind) if isinstance(cfg.get(kind), dict) else {}
        for key, item in top.items():
            out += _unknown(f"{kind}.{key}", item, FILE_KEYS)
            if isinstance(item, dict) and item.get("file"):
                host_path(f"{kind}.{key}", "file", item["file"])
    for nname, net in nets.items():
        if not isinstance(net, dict) or net.get("external"):
            continue                                 # 외부 네트워크는 서버에서 만든 것이다(host 는 위에서 봤다)
        if not _docker_name(net.get("name") or nname):      # "container:이름" 이면 남의 컨테이너에 붙는다
            out.append(f"networks.{nname}: 이름 {net.get('name') or nname} 을 쓸 수 없음 (영문·숫자·_.- 만)")
        out += _unknown(f"networks.{nname}", net, NETWORK_KEYS)
        out += _ipam(nname, net.get("ipam"))
        if net.get("driver") not in NETWORK_DRIVERS + ("host",):
            out.append(f"networks.{nname}: driver {net.get('driver')} — 서버에서 직접 만든 네트워크를 external 로 쓸 것")
        opts = net.get("driver_opts")
        for k in sorted(opts) if isinstance(opts, dict) else []:
            if k not in NETWORK_OPTS:
                out.append(f"networks.{nname}: driver_opts {k} — 서버에서 직접 만든 네트워크를 external 로 쓸 것")
    for vname, vol in named.items():                 # 이름 붙은 볼륨인 척하는 호스트 경로(name, driver_opts)
        real = (vol.get("name") if isinstance(vol, dict) else None) or vname
        if not _docker_name(real):                   # compose 는 "이름:컨테이너 경로" 로 넘긴다. / 로 시작하면 바인드가 된다
            out.append(f"volumes.{vname}: 이름 {real} 을 쓸 수 없음 (영문·숫자·_.- 만. 호스트 경로로 읽힌다)")
        if not isinstance(vol, dict):
            continue
        out += _unknown(f"volumes.{vname}", vol, VOLUME_KEYS)
        if not vol.get("external") and vol.get("driver") not in (None, "", "local"):
            out.append(f"volumes.{vname}: driver {vol.get('driver')} — 서버에서 직접 만든 볼륨을 external 로 쓸 것")
        opts = vol.get("driver_opts")
        if isinstance(opts, dict):
            dev, typ = opts.get("device"), opts.get("type")
            if typ in (None, "", "tmpfs") and dev in (None, "", "tmpfs"):
                continue                             # 옵션만 준 볼륨, 메모리에 두는 볼륨
            if isinstance(dev, str) and dev.startswith("/") and typ in (None, "", "none"):
                host_path(f"volumes.{vname}", "driver_opts.device", dev)
                mode = [o.strip() for o in str(opts.get("o") or "").split(",") if o.strip() in ("ro", "rw")]
                if mode[-1:] != ["ro"]:      # 둘 다 적으면 뒤의 것이 이긴다
                    rw.append((f"volumes.{vname}", dev))
            else:
                out.append(f"volumes.{vname}: driver_opts ({typ}) — 서버에서 직접 만든 볼륨을 external 로 쓸 것")
    # 쓰기로 마운트한 폴더 아래의 경로: 그 컨테이너가 경로 중간을 심볼릭 링크로 바꿔 두면, 다음에 docker 가 그 경로를
    # 읽을 때(재시작, 다음 배포의 빌드) 호스트의 다른 곳을 읽는다. 검사는 지금의 경로만 보므로 미리 막는다.
    # 지금 이미 링크인 자리도 마찬가지다: 가리키는 곳이 그 폴더 밖이어도 링크 자체를 바꿀 수 있다.
    # 서버가 허용한 외부 폴더(allow.binds)도 똑같이 본다.
    for who, src in rw:
        top = os.path.realpath(src).rstrip("/") + "/"
        for svc, what, p in used:
            if _passes(p, top):
                out.append(f"{svc}: {what} {p} 가 {who} 이 쓰기로 마운트한 {src} 안에 있음 — 따로 두거나 그쪽을 읽기 전용(:ro)으로")
    return out


def _ipam(nname, ipam):
    """네트워크의 주소 대역. 사설 대역만 받는다. 반환: 막을 것의 문구들.

    docker 는 대역을 적은 네트워크를 만들면서 호스트에 그 대역으로 가는 길을 놓는다. 공인 주소 대역을 적으면
    호스트와 다른 컨테이너가 그 주소(이름 풀이 서버 등)로 보내는 것이 이 네트워크의 컨테이너로 간다.
    """
    if _empty(ipam):
        return []
    where = f"networks.{nname}: ipam"
    if not isinstance(ipam, dict):
        return [f"{where} 형식 오류"]
    out = _unknown(where, ipam, IPAM_KEYS)
    if ipam.get("driver") not in (None, "", "default"):
        out.append(f"{where} driver {ipam.get('driver')} — 서버에서 직접 만든 네트워크를 external 로 쓸 것")
    conf = ipam.get("config")
    for item in conf if isinstance(conf, list) else [] if _empty(conf) else [None]:
        if not isinstance(item, dict):
            out.append(f"{where} 형식 오류")
            continue
        out += _unknown(where, item, IPAM_CONFIG_KEYS)
        if _empty(item):
            continue
        try:
            net = ipaddress.ip_network(str(item.get("subnet")).strip(), strict=False)
        except ValueError:
            out.append(f"{where} 의 subnet 을 읽을 수 없음 ({str(item.get('subnet'))[:60]})")
            continue
        if not any(net.version == p.version and net.subnet_of(p) for p in PRIVATE_NETS):
            out.append(f"{where} 의 subnet {net} 은 사설 대역이 아님 (호스트가 그 주소로 보내는 것이 이 네트워크로 온다) — "
                       "사설 대역을 쓰거나, 서버에서 직접 만든 네트워크를 external 로 쓸 것")
    return out


def _ssh_paths(v):
    """build.ssh 에서 키 파일 경로만 뽑는다. 경로 없이 적은 것(ssh-agent)은 넘겨줄 것이 없다."""
    items = list(v.items()) if isinstance(v, dict) else [(None, x) for x in v] if isinstance(v, list) else []
    for key, x in items:
        if isinstance(x, dict):
            x = x.get("path")
        elif isinstance(x, str) and key is None:
            x = x.split("=", 1)[1] if "=" in x else ""
        if isinstance(x, str) and x:
            yield x
