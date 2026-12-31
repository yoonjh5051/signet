"""문서가 코드와 서로 어긋나지 않는지 본다. 저장소 최상위에서 `python docs/check_docs.py`.

1. 마크다운의 상대 링크와 `#앵커`가 가리키는 파일·제목이 있는지
2. API 서버(signet-server/signet/serve.py)가 받는 경로가 명세(docs/ops-api-spec.md)에 다 있는지, 명세의 경로가 API 서버에 있는지
3. API 서버가 보낼 수 있는 오류 코드("error": "…")가 명세에 다 있는지
4. 버전 표기(signet-server/VERSION, UPGRADING.md, 명세 제목, CHANGELOG.md)가 같은지

표준 라이브러리만 쓴다(Python 3.9+). 문제마다 `경로:줄: 내용` 한 줄을 찍고, 하나라도 있으면 1 로 끝난다.
`경고:` 로 시작하는 줄은 실패로 치지 않는다.
"""
import ast
import os
import re
import subprocess
import sys
import unicodedata
from urllib.parse import unquote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = "docs/ops-api-spec.md"
SERVE = "signet-server/signet/serve.py"
COMMON = "signet-server/signet/common.py"
SERVER_PKG = "signet-server/signet"

# 명세에 적혀 있지만 API 서버의 경로 목록에 없어도 되는 것. 지금은 없다. 더할 때는 이유를 한 줄씩 적는다.
#   (예) "/ops/ui": API 서버가 "/ops/ui/" 로 넘기기(308)만 하는 주소
SPEC_ONLY_ROUTES = set()

problems = []      # (경로, 줄, 내용)
warnings = []


def problem(path, line, msg):
    problems.append((path, line, msg))


def warn(path, line, msg):
    warnings.append((path, line, msg))


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


# ── 마크다운 공통 ──

FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
INLINE_CODE_RE = re.compile(r"(`+)(.+?)\1")


def md_lines(text):
    """(줄 번호, 줄, 코드 블록 안인가)를 차례로 낸다."""
    fence = None
    for no, line in enumerate(text.splitlines(), 1):
        m = FENCE_RE.match(line)
        if fence is None and m:
            fence = m.group(1)
            yield no, line, True
            continue
        if fence is not None:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not line.strip()[len(m.group(1)):].strip():
                fence = None
            yield no, line, True
            continue
        yield no, line, False


def slug_text(text):
    """GitHub 이 제목에서 앵커를 만드는 규칙(중복 번호는 붙이기 전)."""
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)        # 그림 → 대체 텍스트
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)         # 링크 → 텍스트
    text = re.sub(r"<[^>]+>", "", text)                          # HTML 태그
    text = text.replace("`", "")
    out = []
    for ch in text.lower():
        if ch.isalnum() or ch in "-_ " or unicodedata.category(ch).startswith("M"):
            out.append("-" if ch == " " else ch)
    return "".join(out)


ATX_RE = re.compile(r"^\s{0,3}(#{1,6})(?:\s+(.*?))?\s*$")
ANCHOR_ATTR_RE = re.compile(r"<[a-zA-Z][^>]*?\b(?:id|name)\s*=\s*[\"']([^\"']+)[\"']")


def anchors_of(text):
    """그 문서에서 쓸 수 있는 앵커들."""
    seen, out = {}, set()
    prev = None
    for no, line, code in md_lines(text):
        if code:
            prev = None
            continue
        title = None
        m = ATX_RE.match(line)
        if m:
            title = re.sub(r"\s+#+\s*$", "", m.group(2) or "")
        elif prev is not None and re.match(r"^\s{0,3}(=+|-+)\s*$", line) and prev.strip() \
                and not re.match(r"^\s{0,3}([#>|*+-]|\d+[.)])", prev):
            title = prev.strip()           # 밑줄로 만든 제목
        if title is not None:
            base = slug_text(title)
            n = seen.get(base, 0)
            seen[base] = n + 1
            out.add(base if n == 0 else f"{base}-{n}")
        for a in ANCHOR_ATTR_RE.findall(line):
            out.add(a.lower())
        prev = None if m else line
    return out


# ── 1. 상대 링크 ──

LINK_RE = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*(<[^>]*>|[^)\s]+)(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)")
REFDEF_RE = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*(<[^>]*>|\S+)")
HTML_SRC_RE = re.compile(r"<(?:img|a)\b[^>]*?\b(?:src|href)\s*=\s*[\"']([^\"']+)[\"']", re.I)
SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def md_files():
    try:
        out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.md"],
                             cwd=ROOT, capture_output=True, check=True).stdout.decode("utf-8")
        files = sorted({f for f in out.split("\0") if f})
    except (OSError, subprocess.CalledProcessError):
        files = []
        for d, dirs, names in os.walk(ROOT):
            dirs[:] = [x for x in dirs if x not in (".git", "target", "node_modules")]
            files += [os.path.relpath(os.path.join(d, n), ROOT).replace(os.sep, "/") for n in names if n.endswith(".md")]
        files.sort()
    return [f for f in files if os.path.isfile(os.path.join(ROOT, f))]


def exists_exact(rel):
    """대소문자까지 같은 파일·폴더가 있는가(Windows 에서도 Linux 와 같게 본다)."""
    cur = ROOT
    for part in [p for p in rel.split("/") if p not in ("", ".")]:
        if part == "..":
            cur = os.path.dirname(cur)
            continue
        try:
            names = os.listdir(cur)
        except OSError:
            return False
        if part not in names:
            return False
        cur = os.path.join(cur, part)
    return True


_anchor_cache = {}


def anchors_for(rel):
    if rel not in _anchor_cache:
        _anchor_cache[rel] = anchors_of(read(rel))
    return _anchor_cache[rel]


def check_links():
    for rel in md_files():
        text = read(rel)
        here = os.path.dirname(rel)
        for no, line, code in md_lines(text):
            if code:
                continue
            bare = INLINE_CODE_RE.sub("", line)
            targets = LINK_RE.findall(bare) + REFDEF_RE.findall(bare) + HTML_SRC_RE.findall(bare)
            for t in targets:
                t = t.strip()
                if t.startswith("<") and t.endswith(">"):
                    t = t[1:-1]
                if not t or SCHEME_RE.match(t) or t.startswith("//"):
                    continue
                path, _, frag = t.partition("#")
                path = unquote(path.split("?")[0])
                if path:
                    target = os.path.normpath(path.lstrip("/") if path.startswith("/")
                                              else os.path.join(here, path)).replace(os.sep, "/")
                    if target.startswith("../") or not exists_exact(target):
                        problem(rel, no, f"링크가 가리키는 파일이 없다: {t}")
                        continue
                else:
                    target = rel
                if frag and target.lower().endswith(".md") and os.path.isfile(os.path.join(ROOT, target)):
                    if unquote(frag).lower() not in anchors_for(target):
                        problem(rel, no, f"앵커가 {target} 의 제목에 없다: {t}")


# ── 2. 명세 ↔ API 서버 경로 ──

def module_ast(rel):
    return ast.parse(read(rel), filename=rel)


def str_consts(node):
    """노드가 문자열 하나거나 문자열들의 튜플·목록이면 그 값들."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        vals = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return vals if len(vals) == len(node.elts) else []
    return []


def module_str(tree, name):
    """모듈 맨 위의 `이름 = "문자열"` 또는 `이름 = {…}`(사전) 값."""
    for n in tree.body:
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in n.targets):
            return n.value
    return None


def method(tree, cls, name):
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef) and n.name == cls:
            for f in n.body:
                if isinstance(f, ast.FunctionDef) and f.name == name:
                    return f
    return None


def server_routes():
    """API 서버가 받는 경로. 반환: {(방식, 경로): (파일, 줄)}. 경로는 /ops/v1 뒤의 것, 웹 화면 파일은 /ops/ui/… 그대로.

    POST: do_POST 가 common.OPS_POST 에 없는 경로를 404 로 돌려보내므로 그 튜플이 곧 목록이다.
    GET: do_GET 안에서 `path` 와 비교하는 문자열(==, !=, in, not in)과 `path.startswith("…")`.
         startswith 의 접두사로 시작하는 고정 경로가 따로 없으면 `접두사{}`(예: /deploys/{id})로 본다.
         웹 화면 파일은 UI + UI_FILES 의 열쇠다.
    """
    routes = {}
    common, serve = module_ast(COMMON), module_ast(SERVE)
    post = module_str(common, "OPS_POST")
    if post is None or not str_consts(post):
        problem(COMMON, 1, "OPS_POST 를 찾지 못했다(검사 스크립트를 코드에 맞게 고쳐야 한다)")
    else:
        for p in str_consts(post):
            routes[("POST", p)] = (COMMON, post.lineno)
    do_post = method(serve, "H", "do_POST")
    if do_post is None or not any(isinstance(n, ast.Attribute) and n.attr == "OPS_POST" for n in ast.walk(do_post)):
        problem(SERVE, 1, "do_POST 가 OPS_POST 로 경로를 거르는 것을 찾지 못했다(검사 스크립트를 고쳐야 한다)")

    do_get = method(serve, "H", "do_GET")
    if do_get is None:
        problem(SERVE, 1, "do_GET 을 찾지 못했다(검사 스크립트를 고쳐야 한다)")
        return routes
    fixed, prefixes = {}, {}
    for n in ast.walk(do_get):
        if isinstance(n, ast.Compare) and isinstance(n.left, ast.Name) and n.left.id == "path":
            for comp in n.comparators:
                for v in str_consts(comp):
                    if v.startswith("/"):
                        fixed.setdefault(v, n.lineno)
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "startswith"
                and isinstance(n.func.value, ast.Name) and n.func.value.id == "path" and n.args):
            for v in str_consts(n.args[0]):
                prefixes.setdefault(v, n.lineno)
    for p, ln in fixed.items():
        routes[("GET", p)] = (SERVE, ln)
    for p, ln in prefixes.items():
        if p.endswith("/") and not any(f.startswith(p) for f in fixed):
            routes[("GET", p + "{}")] = (SERVE, ln)
    ui, files = module_str(serve, "UI"), module_str(serve, "UI_FILES")
    if ui is not None and str_consts(ui) and isinstance(files, ast.Dict):
        for k in files.keys:
            for v in str_consts(k):
                routes[("GET", str_consts(ui)[0] + v)] = (SERVE, files.lineno)
    if sum(1 for m, _ in routes if m == "GET") < 5 or sum(1 for m, _ in routes if m == "POST") < 5:
        problem(SERVE, 1, "API 서버의 경로를 거의 찾지 못했다(검사 스크립트를 코드에 맞게 고쳐야 한다)")
    return routes


SPAN_RE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
SPEC_PATH_RE = re.compile(r"^(?:(GET|POST|HEAD)\s+)?(/[^\s?#]*)(?:\?\S*)?$")


def spec_body():
    """명세에서 '달라진 점'(지난 기록이라 없어진 경로도 적혀 있다) 앞까지의 (줄 번호, 줄, 코드 블록 안인가)."""
    out = []
    for no, line, code in md_lines(read(SPEC)):
        if not code and re.match(r"^##\s", line) and "달라진 점" in line:
            break
        out.append((no, line, code))
    return out


def norm_path(p):
    p = re.sub(r"\{[^}/]*\}|<[^>/]*>", "{}", p)
    if p.startswith("/ops/v1/"):
        p = p[len("/ops/v1"):]
    return p


def check_routes():
    routes = server_routes()
    if not routes:
        return
    known_first = {p.split("/")[1] for _, p in routes} | {"ops"}
    mentions = []                  # (줄, 방식 또는 None, 경로)
    for no, line, code in spec_body():
        if code:
            continue
        for s in SPAN_RE.findall(line):
            m = SPEC_PATH_RE.match(s.strip())
            if not m or "*" in m.group(2):
                continue
            path = norm_path(m.group(2))
            # 방식(GET·POST)을 붙여 적은 것은 항상 경로다. 붙이지 않은 것은 API 서버 경로의 첫 마디로 시작할 때만
            # 경로로 본다(`/etc/signet/…` 같은 서버의 파일 경로를 거른다).
            if m.group(1) or (len(path) > 1 and path.split("/")[1] in known_first):
                meth = {"HEAD": "GET"}.get(m.group(1), m.group(1))
                mentions.append((no, meth, path))
    for (meth, path), (f, ln) in sorted(routes.items(), key=lambda kv: (kv[1], kv[0])):
        if not any(p == path and mm in (None, meth) for _, mm, p in mentions):
            shown = path.replace("{}", "{…}")
            problem(f, ln, f"API 서버가 받는 `{meth} {shown}` 이 {SPEC} 에 없다")
    paths = {p for _, p in routes}
    for no, meth, path in mentions:
        if path in SPEC_ONLY_ROUTES:
            continue
        ok = (meth, path) in routes if meth else path in paths
        if not ok:
            problem(SPEC, no, f"명세의 `{(meth + ' ') if meth else ''}{path}` 를 API 서버가 받지 않는다")


# ── 3. 명세 ↔ 오류 코드 ──

CODE_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def returned_strings(func):
    """함수가 돌려줄 수 있는 문자열 상수(return "x", return a or "x", return "x" if … else "y")."""
    out = set()
    for n in ast.walk(func):
        if isinstance(n, ast.Return) and n.value is not None:
            for c in ast.walk(n.value):
                if isinstance(c, ast.Constant) and isinstance(c.value, str) and CODE_RE.match(c.value):
                    out.add(c.value)
    return out


def server_errors():
    """서버가 보낼 수 있는 오류 코드. 반환: {코드: (파일, 줄)}.

    {"error": <값>} 사전의 값 안에 든 문자열 상수, 값이 같은 모듈의 함수를 부르면 그 함수가 돌려주는 문자열,
    그리고 바이트 문자열에 그대로 적은 {"error": "…"} 를 모은다.
    """
    out = {}
    pkg = os.path.join(ROOT, SERVER_PKG)
    for fn in sorted(os.listdir(pkg)):
        if not fn.endswith(".py"):
            continue
        rel = f"{SERVER_PKG}/{fn}"
        tree = module_ast(rel)
        funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Dict):
                for k, v in zip(n.keys, n.values):
                    if not (isinstance(k, ast.Constant) and k.value == "error"):
                        continue
                    for c in ast.walk(v):
                        if isinstance(c, ast.Constant) and isinstance(c.value, str) and CODE_RE.match(c.value):
                            out.setdefault(c.value, (rel, c.lineno))
                        if isinstance(c, ast.Call):
                            name = getattr(c.func, "attr", None) or getattr(c.func, "id", None)
                            for s in returned_strings(funcs[name]) if name in funcs else ():
                                out.setdefault(s, (rel, c.lineno))
            if isinstance(n, ast.Constant) and isinstance(n.value, bytes):
                for s in re.findall(rb'"error":\s*"([a-z][a-z0-9_]*)"', n.value):
                    out.setdefault(s.decode(), (rel, n.lineno))
    if len(out) < 5:
        problem(SERVE, 1, "서버의 오류 코드를 거의 찾지 못했다(검사 스크립트를 고쳐야 한다)")
    return out


def spec_errors():
    """명세 본문에 오류 코드로 적힌 것. 반환: {코드: 줄}.

    - `"error": "x"`
    - `403 x` 처럼 상태 코드와 함께 적은 것
    - 상태 코드(4xx·5xx)로 시작하는 표 줄의 둘째 칸, 또는 `"error"` 가 든 칸에 든 `x`
    - 첫 칸이 `error` 인 표 줄(GET /repos 의 error 같은 필드)의 둘째 칸에 든 `x`
    """
    out = {}
    for no, line, code in spec_body():
        for s in re.findall(r'"error":\s*"([a-z][a-z0-9_]*)"', line):
            out.setdefault(s, no)
        if code:
            continue
        for s in SPAN_RE.findall(line):
            m = re.match(r"^[45]\d\d\s+([a-z][a-z0-9_]*)$", s.strip())
            if m:
                out.setdefault(m.group(1), no)
        if line.lstrip().startswith("|"):
            cells = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(cells) >= 2 and (re.match(r"^[45]\d\d(\s*,\s*\d{3})*$", cells[0]) or cells[0] == "`error`"):
                # 둘째 칸, 그리고 {"error": …} 가 든 칸(표마다 본문 칸의 자리가 다르다)
                for cell in [cells[1]] + [x for x in cells[2:] if '"error"' in x]:
                    for s in SPAN_RE.findall(cell):
                        if CODE_RE.match(s) and s != "null":
                            out.setdefault(s, no)
    return out


def check_errors():
    have, said = server_errors(), spec_errors()
    for code, (f, ln) in sorted(have.items(), key=lambda kv: kv[1]):
        if code not in said:
            problem(f, ln, f"서버가 보내는 오류 코드 `{code}` 가 {SPEC} 에 없다")
    for code, ln in sorted(said.items(), key=lambda kv: kv[1]):
        if code not in have:
            warn(SPEC, ln, f"명세의 오류 코드 `{code}` 를 서버 코드에서 찾지 못했다")


# ── 4. 버전 ──

def first_line(rel, pattern):
    for no, line, code in md_lines(read(rel)):
        if code:
            continue
        m = re.match(pattern, line)
        if m:
            return no, m
    return None, None


def check_version():
    ver_rel = "signet-server/VERSION"
    ver = read(ver_rel).strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", ver):
        problem(ver_rel, 1, f"버전 형식이 아니다: {ver!r}")
        return
    up = "signet-server/UPGRADING.md"
    no, m = first_line(up, r"^##\s+v?(\d+\.\d+\.\d+)\b")
    if not m:
        problem(up, 1, "`## x.y.z` 제목을 찾지 못했다")
    elif m.group(1) != ver:
        problem(up, no, f"맨 위 버전 {m.group(1)} 이 VERSION({ver})과 다르다")
    no, m = first_line(SPEC, r"^#\s.*\(v(\d+)\.(\d+)")
    mm = ".".join(ver.split(".")[:2])
    if not m:
        problem(SPEC, 1, "제목에서 `(vX.Y` 를 찾지 못했다")
    elif f"{m.group(1)}.{m.group(2)}" != mm:
        problem(SPEC, no, f"제목의 v{m.group(1)}.{m.group(2)} 이 VERSION 의 {mm} 과 다르다")
    if os.path.isfile(os.path.join(ROOT, "CHANGELOG.md")):
        no, m = first_line("CHANGELOG.md", r"^#{1,3}\s+\[?v?(\d+\.\d+\.\d+)\b")
        if not m:
            problem("CHANGELOG.md", 1, "버전 제목(`## x.y.z`)을 찾지 못했다")
        elif m.group(1) != ver:
            problem("CHANGELOG.md", no, f"맨 위 버전 {m.group(1)} 이 VERSION({ver})과 다르다")


def main():
    try:
        sys.stdout.reconfigure(errors="backslashreplace")
    except AttributeError:
        pass
    for step in (check_links, check_routes, check_errors, check_version):
        try:
            step()
        except (OSError, SyntaxError, UnicodeDecodeError) as e:
            problem("docs/check_docs.py", 1, f"{step.__name__} 을 하지 못했다: {e}")
    for f, ln, msg in warnings:
        print(f"{f}:{ln}: 경고: {msg}")
    for f, ln, msg in problems:
        print(f"{f}:{ln}: {msg}")
    if problems:
        print(f"문제 {len(problems)}건", file=sys.stderr)
        return 1
    print(f"문서 검사 통과 (경고 {len(warnings)}건)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
