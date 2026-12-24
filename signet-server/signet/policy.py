"""정책 검사: compose 가 호스트에 손을 뻗는 설정을 배포 전에 걸러 낸다. 배포 부품이 부른다(root).

정해진 절차는 저장소의 compose 파일을 root 의 docker 로 올린다. compose 파일은 컨테이너에
호스트 전체를 내줄 수 있다(privileged, 호스트 경로 마운트, docker.sock …). 그러니 서명한
커밋이라도 아래 항목은 서버가 허락한 것만 통과시킨다.

검사 대상은 `docker compose --profile "*" config --format json` 의 결과다. 저장소의 파일과
서버에만 있는 override·.env 를 모두 합친, docker 가 실제로 쓰는 값이다. 프로필로 꺼 둔 서비스도
전부 본다 — `docker compose run` 은 꺼 둔 서비스도 올리기 때문이다. 검사할 때와 올릴 때 compose 가
보는 환경 변수는 같아야 한다(deploy.compose_env). 다르면 `${변수:+…}` 로 검사 때만 얌전한 파일을 쓸 수 있다.

아는 항목만 받는다. 이 파일에 적힌 이름이 아닌 항목은 값이 비어 있지 않으면 막는다. compose 에 새
항목이 생겨도 그것을 검사하기 전에는 통과하지 못한다(빠뜨린 것이 조용히 통과하지 않게).

기본으로 막는 것                          허락하는 곳 ([stacks.<이름>.allow])
  배포 폴더 밖의 호스트 경로               binds = ["/srv/data", …]   (그 경로와 그 아래)
    (마운트, secrets·configs 의 file,
     env_file·label_file, build.ssh 의 키 파일,
     build.cache_from·cache_to 의 type=local)
  cap_add                                   cap_add = ["NET_ADMIN", …]
  devices                                   devices = ["/dev/dri", …]   (그 아래도. 경로에 .. 이 있으면 안 됨)
  바깥 네트워크 (external,                  networks = ["proxy", …]
    network_mode 에 적은 이름)
  security_opt (no-new-privileges 말고 전부) security_opt = ["seccomp:unconfined", …]
  privileged, use_api_socket,               privileged = ["서비스", …]
    훅(post_start·pre_stop)의 privileged,
    build.privileged·entitlements,
    device_cgroup_rules, cgroup_parent,
    runtime(runc 말고), gpus·deploy 의 devices
  호스트의 network·pid·ipc·userns·cgroup,   host = ["서비스", …]
    이름이 host 인 네트워크, 남의 컨테이너에 붙기,
    external_links, build.network = host
  배포 폴더 밖의 빌드 컨텍스트·Dockerfile   (허락하지 않는다)
  provider 서비스(호스트에서 프로그램 실행) (허락하지 않는다)
  모르는 항목, 모르는 볼륨·네트워크 드라이버  (허락하지 않는다. signet 이 검사할 줄 알게 된 뒤에 쓴다)

Dockerfile 의 RUN 은 빌드 샌드박스 안에서 돌므로 검사하지 않는다.

막지 않는 것: 다른 스택의 볼륨·네트워크를 external 로 붙이는 것, 다른 스택이 쓰는 이미지 이름으로
빌드하는 것. 스택끼리 서로 믿지 못하는 서버라면 스택을 다른 서버로 나눈다.
"""
import ipaddress
import os

HOST_KEYS = ("network_mode", "pid", "ipc", "userns_mode", "cgroup", "uts")

# ── 아는 항목 ──
# 그냥 통과하는 항목: 컨테이너 안의 일이거나, 호스트에 닿더라도 docker 가 정한 테두리 안의 값이다.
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
NETWORK_OPTS = frozenset(("com.docker.network.driver.mtu", "com.docker.network.bridge.enable_icc"))
VOLUME_KEYS = frozenset(("name", "driver", "driver_opts", "external", "labels"))
FILE_KEYS = frozenset(("name", "file", "environment", "content", "external", "labels"))     # secrets·configs
MOUNT_TYPES = ("bind", "volume", "tmpfs", "image")
CACHE_TYPES = ("registry", "inline", "gha")             # 호스트 경로를 쓰지 않는 캐시. local 은 경로를 검사한다
REMOTE_CONTEXT = ("docker-image://", "service:", "target:", "http://", "https://", "git://", "ssh://", "git@")


def _inside(path, roots):
    """path 가 roots 중 하나이거나 그 아래인가. 심볼릭 링크를 풀어서 본다."""
    real = os.path.realpath(path)
    for r in roots:
        rr = os.path.realpath(r)
        if real == rr or real.startswith(rr.rstrip("/") + "/"):
            return True
    return False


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
    """허락 목록의 값들(문자열). 포트처럼 숫자로 적은 것도 문자열로 읽는다."""
    if not isinstance(v, list):
        return []
    return [str(x) if isinstance(x, int) and not isinstance(x, bool) else x for x in v
            if isinstance(x, str) or (isinstance(x, int) and not isinstance(x, bool))]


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
    return {k: _list(a.get(k)) for k in ("binds", "cap_add", "devices", "security_opt", "privileged", "host", "ports", "networks")}


def suggest(found, allow=None):
    """violations 의 결과에서, 허락 목록에 무엇을 더하면 통과하는지 뽑는다. 반환: {항목: [값, …]}

    허락할 수 없는 것(빌드 컨텍스트 등)은 들어가지 않는다. allow 를 주면 이미 허락한 것에 더한 전체를 돌려준다.
    """
    import re
    need = {k: list((allow or {}).get(k) or []) for k in ("binds", "cap_add", "devices", "security_opt", "privileged", "host", "ports", "networks")}
    pats = (("binds", r"^.*?: 호스트 경로 (\S+) \("), ("cap_add", r"^.*?: cap_add (\S+) — "),
            ("devices", r"^.*?: device (\S+) — "), ("security_opt", r"^.*?: security_opt (\S+) — "),
            ("privileged", r"^([^:]+): .* allow\.privileged$"), ("host", r"^([^:]+): .* allow\.host$"),
            ("ports", r"^.*?: 포트 (\S+) 를 모든 주소에 연다"),
            ("networks", r"^.*?: 바깥 네트워크 (\S+) — "))
    for line in found:
        for key, pat in pats:
            m = re.match(pat, line)
            if m:
                if m.group(1) not in need[key]:
                    need[key].append(m.group(1))
                break
    return {k: v for k, v in need.items() if v}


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


def violations(cfg, deploy_dir, allow):
    """compose config(JSON 을 읽은 dict)에서 허락하지 않은 것의 목록. 비어 있으면 통과."""
    out = []
    dd = deploy_dir.rstrip("/")
    if not isinstance(cfg, dict) or not isinstance(cfg.get("services"), dict):
        return ["compose 설정을 읽을 수 없음"]
    binds_ok = [b for b in allow["binds"] if b.startswith("/")]
    caps = {x.upper().removeprefix("CAP_") for x in allow["cap_add"]}

    used = []        # 배포 폴더 안에서 docker·compose 가 올릴 때 다시 읽는 경로: (누가, 무엇, 경로)
    rw = []          # 쓰기로 물리는 바인드의 원본(배포 폴더 안)

    def host_path(svc, what, src):
        if isinstance(src, str) and src.startswith("/"):
            used.append((svc, what, src))
        if not isinstance(src, str) or not src.startswith("/"):
            out.append(f"{svc}: {what} 의 경로를 알 수 없음")
        elif not _inside(src, [dd]) and not _inside(src, binds_ok):
            out.append(f"{svc}: 호스트 경로 {src} ({what}) — 허락하려면 allow.binds")

    out += _unknown("compose", cfg, TOP_KEYS)
    named = cfg.get("volumes") if isinstance(cfg.get("volumes"), dict) else {}
    nets = cfg.get("networks") if isinstance(cfg.get("networks"), dict) else {}
    # 이름이 host 인 바깥 네트워크에 붙이면 network_mode: host 와 같다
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
            out.append(f"{name}: privileged — 허락하려면 allow.privileged")
        # 모든 주소에 여는 포트: docker 가 방화벽(ufw 등)보다 앞에서 연다. 주소를 정해 열거나(127.0.0.1:8080:80)
        # 서버 설정에서 그 포트를 허락한다. 주소를 정한 포트는 전처럼 받는다.
        for p in svc.get("ports") or []:
            if not isinstance(p, dict):
                out.append(f"{name}: ports 형식 오류")
                continue
            if not _private_ip(p.get("host_ip")):
                pub = str(p.get("published") or p.get("target") or "?")
                if pub not in allow["ports"] and "*" not in allow["ports"]:
                    out.append(f"{name}: 포트 {pub} 를 모든 주소에 연다 — 주소를 정하거나(127.0.0.1:{pub}:…) 허락하려면 allow.ports")
        # 호스트가 메모리에 몰릴 때 호스트 프로세스(sshd 등)보다 오래 살아남게 하는 설정
        if (isinstance(svc.get("oom_score_adj"), int) and svc["oom_score_adj"] < 0 or svc.get("oom_kill_disable")) \
                and name not in allow["privileged"]:
            out.append(f"{name}: oom_score_adj 음수·oom_kill_disable — 허락하려면 allow.privileged")
        reps = [svc.get("scale"), (svc.get("deploy") or {}).get("replicas") if isinstance(svc.get("deploy"), dict) else None]
        if any(isinstance(r, int) and r > MAX_REPLICAS for r in reps):
            out.append(f"{name}: 컨테이너 수가 {MAX_REPLICAS} 개를 넘는다 (scale·deploy.replicas)")
        lg = svc.get("logging") if isinstance(svc.get("logging"), dict) else {}
        drv = lg.get("driver", svc.get("log_driver"))
        opts = lg.get("options") if isinstance(lg.get("options"), dict) else (svc.get("log_opt") or {})
        if drv not in LOG_DRIVERS or (isinstance(opts, dict) and any(k in opts for k in LOG_ADDRESS_OPTS)):
            if name not in allow["host"]:
                out.append(f"{name}: 로그 드라이버 {drv} (docker 가 호스트에서 다른 곳으로 보낸다) — 허락하려면 allow.host")
        if svc.get("use_api_socket") and name not in allow["privileged"]:
            out.append(f"{name}: use_api_socket (docker 소켓을 내준다) — 허락하려면 allow.privileged")
        for hook in ("post_start", "pre_stop"):
            if any(isinstance(h, dict) and h.get("privileged") for h in svc.get(hook) or []) \
                    and name not in allow["privileged"]:
                out.append(f"{name}: {hook} 의 privileged — 허락하려면 allow.privileged")
        if not _empty(svc.get("cgroup_parent")) and name not in allow["privileged"]:
            out.append(f"{name}: cgroup_parent (호스트의 다른 cgroup 아래에 둔다) — 허락하려면 allow.privileged")
        if svc.get("runtime") not in (None, "", "runc") and name not in allow["privileged"]:
            out.append(f"{name}: runtime {svc.get('runtime')} — 허락하려면 allow.privileged")
        if not _empty(svc.get("gpus")) and name not in allow["privileged"]:
            out.append(f"{name}: gpus (호스트의 장치를 내준다) — 허락하려면 allow.privileged")
        dep = svc.get("deploy")
        if not _empty(dep):
            if not isinstance(dep, dict):
                out.append(f"{name}: deploy 형식 오류")
            else:
                out += _unknown(f"{name}: deploy", dep, DEPLOY_KEYS)
                res = dep.get("resources") if isinstance(dep.get("resources"), dict) else {}
                if any(isinstance(r, dict) and not _empty(r.get("devices")) for r in res.values()) \
                        and name not in allow["privileged"]:
                    out.append(f"{name}: deploy.resources 의 devices (gpu 등 호스트 장치) — 허락하려면 allow.privileged")
        sn = svc.get("networks")
        # 서버에서 만든 바깥 네트워크에 붙는 것은 허락한 것만. 그 네트워크의 다른 컨테이너(docker 소켓 프록시,
        # 다른 스택의 DB 등)에 닿기 때문이다.
        for n in sorted(set(sn) if isinstance(sn, (dict, list)) else {"default"}):
            net = nets.get(n) if isinstance(nets.get(n), dict) else {}
            ext = net.get("name") or n
            if net.get("external") and n not in host_nets and ext not in allow["networks"]:
                out.append(f"{name}: 바깥 네트워크 {ext} — 허락하려면 allow.networks")
        for n in sorted((set(sn) if isinstance(sn, (dict, list)) else {"default"}) & host_nets):
            if name not in allow["host"]:
                out.append(f"{name}: 네트워크 {n} 은 호스트의 네트워크 — 허락하려면 allow.host")
        nm = svc.get("network_mode")            # 이름을 적으면 서버에 있는 그 네트워크에 붙는다(external 과 같다)
        if not _empty(nm) and nm not in ("none", "bridge", "default", "host") \
                and not str(nm).startswith(("service:", "container:")) and nm not in allow["networks"]:
            out.append(f"{name}: 바깥 네트워크 {nm} — 허락하려면 allow.networks")
        for k in HOST_KEYS:
            v = svc.get(k)
            if isinstance(v, str) and (v == "host" or v.startswith("container:")) and name not in allow["host"]:
                out.append(f"{name}: {k} = {v} — 허락하려면 allow.host")
        if not _empty(svc.get("external_links")) and name not in allow["host"]:
            out.append(f"{name}: external_links (이 프로젝트 밖의 컨테이너에 붙는다) — 허락하려면 allow.host")
        for cap in _list(svc.get("cap_add")):
            if cap.upper().removeprefix("CAP_") not in caps:
                out.append(f"{name}: cap_add {cap} — 허락하려면 allow.cap_add")
        for dev in svc.get("devices") or []:
            src = dev.get("source") if isinstance(dev, dict) else str(dev).split(":")[0]
            up = ".." in str(src).split("/")        # /dev/dri/../sda 처럼 허락한 폴더를 벗어나는 표기
            if not any(src == d or not up and str(src).startswith(d.rstrip("/") + "/") for d in allow["devices"]):
                out.append(f"{name}: device {src} — 허락하려면 allow.devices")
        if svc.get("device_cgroup_rules") and name not in allow["privileged"]:
            out.append(f"{name}: device_cgroup_rules — 허락하려면 allow.privileged")
        for opt in _list(svc.get("security_opt")):
            o = opt.replace("=", ":").lower()
            # 조이는 쪽(no-new-privileges)만 그냥 통과한다. 직접 만든 seccomp·apparmor 프로필도 푸는 쪽일 수 있다
            if o not in ("no-new-privileges", "no-new-privileges:true") and opt not in allow["security_opt"]:
                out.append(f"{name}: security_opt {opt} — 허락하려면 allow.security_opt")
        for vf in _list(svc.get("volumes_from")):
            if vf.startswith("container:") and name not in allow["host"]:
                out.append(f"{name}: volumes_from {vf} — 허락하려면 allow.host")
        for vol in svc.get("volumes") or []:
            if not isinstance(vol, dict):
                out.append(f"{name}: volumes 형식 오류")
            elif vol.get("type") == "bind":
                host_path(name, f"→ {vol.get('target')}", vol.get("source"))
                if not vol.get("read_only") and isinstance(vol.get("source"), str) and _inside(vol["source"], [dd]):
                    rw.append((name, vol["source"]))
            elif vol.get("type") not in MOUNT_TYPES:
                out.append(f"{name}: 마운트 종류 {vol.get('type')}")
        for key in ("env_file", "label_file"):       # 다른 스택의 .env 같은 호스트 파일을 읽어 들인다
            files = svc.get(key)
            for ef in files if isinstance(files, list) else [files] if files else []:
                p = ef.get("path") if isinstance(ef, dict) else ef
                host_path(name, key, p if not isinstance(p, str) or p.startswith("/") else f"{dd}/{p}")
        b = svc.get("build")
        if isinstance(b, dict):
            out += _unknown(f"{name}: build", b, BUILD_KEYS)
            ctx = _local_path(b.get("context") or ".", dd)
            if ctx is not None:
                used.append((name, "빌드 context", ctx))
            if ctx is not None and not _inside(ctx, [dd]):
                out.append(f"{name}: 빌드 context 가 배포 폴더 밖 ({ctx})")
            for k, v in (b.get("additional_contexts") or {}).items():
                p = _local_path(v, dd)
                if p is not None:
                    used.append((name, f"빌드 additional_contexts.{k}", p))
                if p is not None and not _inside(p, [dd]):
                    out.append(f"{name}: 빌드 additional_contexts.{k} 가 배포 폴더 밖 ({p})")
            df = b.get("dockerfile")
            if isinstance(df, str) and df and ctx is not None:      # 원격 컨텍스트의 Dockerfile 은 그 안에 있다
                p = df if df.startswith("/") else os.path.join(ctx, df)
                used.append((name, "빌드 dockerfile", p))
                if not _inside(p, [dd]):
                    out.append(f"{name}: 빌드 dockerfile 이 배포 폴더 밖 ({p})")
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
                out.append(f"{name}: build.privileged — 허락하려면 allow.privileged")
            if b.get("entitlements") and name not in allow["privileged"]:
                out.append(f"{name}: build.entitlements — 허락하려면 allow.privileged")
            for key in _ssh_paths(b.get("ssh")):     # 호스트의 키 파일을 빌드에 빌려준다(다른 저장소의 배포 키 등)
                host_path(name, "build.ssh", key)
            if b.get("network") == "host" and name not in allow["host"]:
                out.append(f"{name}: build.network = host — 허락하려면 allow.host")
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
            continue                                 # 바깥 네트워크는 서버에서 만든 것이다(host 는 위에서 봤다)
        out += _unknown(f"networks.{nname}", net, NETWORK_KEYS)
        if net.get("driver") not in NETWORK_DRIVERS + ("host",):
            out.append(f"networks.{nname}: driver {net.get('driver')} — 서버에서 직접 만든 네트워크를 external 로 쓸 것")
        opts = net.get("driver_opts")
        for k in sorted(opts) if isinstance(opts, dict) else []:
            if k not in NETWORK_OPTS:
                out.append(f"networks.{nname}: driver_opts {k} — 서버에서 직접 만든 네트워크를 external 로 쓸 것")
    for vname, vol in named.items():                 # 이름 붙은 볼륨인 척하는 호스트 경로(driver_opts)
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
                if "ro" not in str(opts.get("o") or "").split(",") and _inside(dev, [dd]):
                    rw.append((f"volumes.{vname}", dev))
            else:
                out.append(f"volumes.{vname}: driver_opts ({typ}) — 서버에서 직접 만든 볼륨을 external 로 쓸 것")
    # 쓰기로 물린 폴더 아래의 경로: 그 컨테이너가 경로 중간을 심볼릭 링크로 바꿔 두면, 다음에 docker 가 그 경로를
    # 읽을 때(재시작, 다음 배포의 빌드) 호스트의 다른 곳을 읽는다. 검사는 지금의 경로만 보므로 미리 막는다.
    for who, src in rw:
        top = os.path.realpath(src).rstrip("/") + "/"
        for svc, what, p in used:
            rp = os.path.realpath(p)
            if rp.startswith(top):
                out.append(f"{svc}: {what} {p} 가 {who} 이 쓰기로 물고 있는 {src} 안에 있음 — 따로 두거나 그쪽을 읽기 전용(:ro)으로")
    return out


def _ssh_paths(v):
    """build.ssh 에서 키 파일 경로만 뽑는다. 경로 없이 적은 것(ssh-agent)은 내줄 것이 없다."""
    items = list(v.items()) if isinstance(v, dict) else [(None, x) for x in v] if isinstance(v, list) else []
    for key, x in items:
        if isinstance(x, dict):
            x = x.get("path")
        elif isinstance(x, str) and key is None:
            x = x.split("=", 1)[1] if "=" in x else ""
        if isinstance(x, str) and x:
            yield x
