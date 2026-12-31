"""앱에 들어가는 남의 코드의 라이선스를 한 파일로 모은다. 빌드한 앱을 나눠 줄 때 같이 넣는다.

    python licenses.py x86_64-pc-windows-msvc > THIRD-PARTY.txt
    python licenses.py aarch64-apple-darwin x86_64-apple-darwin > THIRD-PARTY.txt

`cargo metadata` 가 알려 주는 패키지마다 라이선스 전문을 붙인다. MIT 를 고를 수 있으면 MIT 로 받는다.
라이선스 파일을 넣지 않은 패키지(objc2 등)는 MIT 표준 전문에 만든 사람과 저장소를 적는다. MIT 도 아니고
텍스트도 없으면 멈춘다. 표준 라이브러리만 쓴다.
"""
import json
import os
import re
import subprocess
import sys

MIT = """Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit
persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE."""


def packages(target):
    here = os.path.dirname(os.path.abspath(__file__))
    out = subprocess.run(["cargo", "metadata", "--format-version", "1", "--locked", "--filter-platform", target],
                         cwd=here, check=True, stdout=subprocess.PIPE).stdout
    meta = json.loads(out)
    used = {n["id"] for n in meta["resolve"]["nodes"]}
    return {(p["name"], p["version"]): p for p in meta["packages"] if p["source"] and p["id"] in used}


def texts(p):
    d = os.path.dirname(p["manifest_path"])
    files = sorted(f for f in os.listdir(d) if re.match(r"(?i)(licen[sc]e|copying|notice|unlicense)", f))
    mit = [f for f in files if re.search(r"(?i)mit", f)]
    has_mit = re.search(r"\bMIT\b", p["license"] or "")
    if mit and has_mit:             # 고를 수 있는 다른 라이선스는 빼고, 함께 지켜야 하는 것(UNICODE)과 NOTICE 는 둔다
        files = [f for f in files if f in mit or re.search(r"(?i)unicode|notice", f)]
    if files:
        out = []
        for f in files:
            with open(os.path.join(d, f), encoding="utf-8", errors="replace") as fh:
                out.append(fh.read().strip())
        return out
    if has_mit:
        who = ", ".join(re.sub(r"\s*<[^>]*>", "", a) for a in p["authors"]) or f"the {p['name']} authors"
        return [f"Copyright (c) {who}\n\n{MIT}"]
    sys.exit(f"라이선스 전문을 찾지 못함: {p['name']} {p['version']} ({p['license']})")


def main(targets):
    if not targets:
        sys.exit(__doc__)
    found = {}
    for t in targets:
        found.update(packages(t))
    out = ["Signet includes the following third-party software.\n",
           "Rust standard library (MIT OR Apache-2.0)\nhttps://github.com/rust-lang/rust\n\n"
           f"Copyright (c) The Rust Project Contributors\n\n{MIT}\n"]
    for (name, version), p in sorted(found.items()):
        out.append(f"{name} {version} ({p['license']})\n{p['repository'] or ''}\n\n" + "\n\n".join(texts(p)) + "\n")
    sys.stdout.buffer.write(("\n" + "=" * 80 + "\n\n").join(out).encode("utf-8"))


main(sys.argv[1:])
