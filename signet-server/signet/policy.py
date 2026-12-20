"""정책 검사: compose 가 호스트에 손을 뻗는 설정을 배포 전에 걸러 낸다. 배포 부품이 부른다(root).

정해진 절차는 저장소의 compose 파일을 root 의 docker 로 올린다. compose 파일은 컨테이너에
호스트 전체를 내줄 수 있다(privileged, 호스트 경로 마운트, docker.sock …). 그러니 서명한
커밋이라도 아래 항목은 서버가 허락한 것만 통과시킨다.

검사 대상은 `docker compose config --format json` 의 결과다. 저장소의 파일과 서버에만 있는
override·.env 를 모두 합친, docker 가 실제로 쓰는 값이다.

기본으로 막는 것                          허락하는 곳 ([stacks.<이름>.allow])
  배포 폴더 밖의 호스트 경로 마운트         binds = ["/srv/data", …]   (그 경로와 그 아래)
  cap_add                                   cap_add = ["NET_ADMIN", …]
  devices                                   devices = ["/dev/dri", …]
  security_opt 의 unconfined·label:disable  security_opt = ["seccomp:unconfined", …]
  privileged, 호스트의 network·pid·ipc·     privileged = ["서비스", …]
    userns·cgroup, 남의 컨테이너에 붙기     host = ["서비스", …]
  배포 폴더 밖의 빌드 컨텍스트              (허락하지 않는다)

Dockerfile 의 RUN 은 빌드 샌드박스 안에서 돌므로 검사하지 않는다.
"""
import os

HOST_KEYS = ("network_mode", "pid", "ipc", "userns_mode", "cgroup", "uts")


def _inside(path, roots):
    """path 가 roots 중 하나이거나 그 아래인가. 심볼릭 링크를 풀어서 본다."""
    real = os.path.realpath(path)
    for r in roots:
        rr = os.path.realpath(r)
        if real == rr or real.startswith(rr.rstrip("/") + "/"):
            return True
    return False


def _list(v):
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def read_allow(st):
    a = st.get("allow") if isinstance(st.get("allow"), dict) else {}
    return {k: _list(a.get(k)) for k in ("binds", "cap_add", "devices", "security_opt", "privileged", "host")}


def suggest(found, allow=None):
    """violations 의 결과에서, 허락 목록에 무엇을 더하면 통과하는지 뽑는다. 반환: {항목: [값, …]}

    허락할 수 없는 것(빌드 컨텍스트 등)은 들어가지 않는다. allow 를 주면 이미 허락한 것에 더한 전체를 돌려준다.
    """
    import re
    need = {k: list((allow or {}).get(k) or []) for k in ("binds", "cap_add", "devices", "security_opt", "privileged", "host")}
    pats = (("binds", r"^.*?: 호스트 경로 (\S+) \("), ("cap_add", r"^.*?: cap_add (\S+) — "),
            ("devices", r"^.*?: device (\S+) — "), ("security_opt", r"^.*?: security_opt (\S+) — "),
            ("privileged", r"^([^:]+): .* allow\.privileged$"), ("host", r"^([^:]+): .* allow\.host$"))
    for line in found:
        for key, pat in pats:
            m = re.match(pat, line)
            if m:
                if m.group(1) not in need[key]:
                    need[key].append(m.group(1))
                break
    return {k: v for k, v in need.items() if v}


def violations(cfg, deploy_dir, allow):
    """compose config(JSON 을 읽은 dict)에서 허락하지 않은 것의 목록. 비어 있으면 통과."""
    out = []
    dd = deploy_dir.rstrip("/")
    if not isinstance(cfg, dict) or not isinstance(cfg.get("services"), dict):
        return ["compose 설정을 읽을 수 없음"]
    binds_ok = [b for b in allow["binds"] if b.startswith("/")]
    caps = {x.upper().removeprefix("CAP_") for x in allow["cap_add"]}

    def host_path(svc, what, src):
        if not isinstance(src, str) or not src.startswith("/"):
            out.append(f"{svc}: {what} 의 경로를 알 수 없음")
        elif not _inside(src, [dd]) and not _inside(src, binds_ok):
            out.append(f"{svc}: 호스트 경로 {src} ({what}) — 허락하려면 allow.binds")

    named = cfg.get("volumes") if isinstance(cfg.get("volumes"), dict) else {}
    for name, svc in cfg["services"].items():
        if not isinstance(svc, dict):
            out.append(f"{name}: 형식 오류")
            continue
        if svc.get("privileged") and name not in allow["privileged"]:
            out.append(f"{name}: privileged — 허락하려면 allow.privileged")
        for k in HOST_KEYS:
            v = svc.get(k)
            if isinstance(v, str) and (v == "host" or v.startswith("container:")) and name not in allow["host"]:
                out.append(f"{name}: {k} = {v} — 허락하려면 allow.host")
        for cap in _list(svc.get("cap_add")):
            if cap.upper().removeprefix("CAP_") not in caps:
                out.append(f"{name}: cap_add {cap} — 허락하려면 allow.cap_add")
        for dev in svc.get("devices") or []:
            src = dev.get("source") if isinstance(dev, dict) else str(dev).split(":")[0]
            if not any(src == d or str(src).startswith(d.rstrip("/") + "/") for d in allow["devices"]):
                out.append(f"{name}: device {src} — 허락하려면 allow.devices")
        if svc.get("device_cgroup_rules") and name not in allow["privileged"]:
            out.append(f"{name}: device_cgroup_rules — 허락하려면 allow.privileged")
        for opt in _list(svc.get("security_opt")):
            o = opt.replace("=", ":").lower()
            if ("unconfined" in o or o in ("label:disable", "no-new-privileges:false")) \
                    and opt not in allow["security_opt"]:
                out.append(f"{name}: security_opt {opt} — 허락하려면 allow.security_opt")
        for vf in _list(svc.get("volumes_from")):
            if vf.startswith("container:") and name not in allow["host"]:
                out.append(f"{name}: volumes_from {vf} — 허락하려면 allow.host")
        for vol in svc.get("volumes") or []:
            if not isinstance(vol, dict):
                out.append(f"{name}: volumes 형식 오류")
            elif vol.get("type") == "bind":
                host_path(name, f"→ {vol.get('target')}", vol.get("source"))
            elif vol.get("type") in ("npipe", "cluster"):
                out.append(f"{name}: 마운트 종류 {vol.get('type')}")
        for kind in ("secrets", "configs"):          # file: 로 호스트 파일을 컨테이너에 넣는다
            top = cfg.get(kind) if isinstance(cfg.get(kind), dict) else {}
            for ref in svc.get(kind) or []:
                src = ref.get("source") if isinstance(ref, dict) else ref
                f = (top.get(src) or {}).get("file") if isinstance(top.get(src), dict) else None
                if f:
                    host_path(name, f"{kind}.{src}", f)
        b = svc.get("build")
        if isinstance(b, dict):
            ctxs = [("context", b.get("context"))] + [
                (f"additional_contexts.{k}", v) for k, v in (b.get("additional_contexts") or {}).items()]
            for label, ctx in ctxs:
                if isinstance(ctx, str) and ctx.startswith("/") and not _inside(ctx, [dd]):
                    out.append(f"{name}: 빌드 {label} 가 배포 폴더 밖 ({ctx})")
            if b.get("privileged") and name not in allow["privileged"]:
                out.append(f"{name}: build.privileged — 허락하려면 allow.privileged")
            if b.get("network") == "host" and name not in allow["host"]:
                out.append(f"{name}: build.network = host — 허락하려면 allow.host")
    for vname, vol in named.items():                 # 이름 붙은 볼륨인 척하는 호스트 경로(driver_opts)
        opts = vol.get("driver_opts") if isinstance(vol, dict) else None
        if isinstance(opts, dict):
            dev = opts.get("device")
            if isinstance(dev, str) and dev.startswith("/") and "bind" in str(opts.get("o", "")):
                host_path(f"volumes.{vname}", "driver_opts.device", dev)
            elif opts.get("type") not in (None, "", "tmpfs", "none") or (dev and not str(dev).startswith("/")):
                out.append(f"volumes.{vname}: driver_opts ({opts.get('type')}) — 서버에서 직접 만든 볼륨을 external 로 쓸 것")
    return out
