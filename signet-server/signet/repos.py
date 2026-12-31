"""저장소 목록: gh-token 소유자의 저장소와 브랜치를 조회해 기록 파일로 남긴다.

root 로, 요청이 있을 때만 돈다(state/.repos-refresh 가 놓이면). API 서버가 이 파일을 내보내고,
앱은 여기서 저장소·브랜치를 골라 스택 추가를 요청한다.

브랜치 목록은 토큰에 Contents 읽기 권한이 있는 저장소만 나온다. 없으면 branches 는 null 이고
앱은 default_branch 를 쓴다.
"""
import os
import sys
from concurrent.futures import ThreadPoolExecutor

from . import common as c

MARK = f"{c.STATE}/.repos-refresh"
MAX_REPOS = 300


def fetch():
    try:
        allowed = [o.lower() for o in c.owners(c.load_config())]
    except Exception:
        allowed = [o.lower() for o in [c.trusted_gh_owner()] if o]
    # 토큰 소유자 말고 다른 소유자(조직)를 허용한 서버는 조직의 것도 받아 와 허용된 소유자의 것만 남긴다.
    # 소유자를 믿는 소유자로 보지 않는 토큰이면 허용된 소유자가 조직 하나뿐일 수 있다.
    me = (c.gh_owner() or "").lower()
    aff = "owner,organization_member" if any(o != me for o in allowed) else "owner"
    repos, page = [], 1
    while len(repos) < MAX_REPOS:
        got = c.gh_get(f"user/repos?per_page=100&affiliation={aff}&sort=pushed&page={page}")
        if not isinstance(got, list):
            return None if page == 1 else repos
        repos += got
        if len(got) < 100:
            break
        page += 1
    out = []
    for r in repos:
        full = r.get("full_name") or ""
        if "/" not in full or r.get("archived") or r.get("disabled"):
            continue
        if allowed and full.split("/")[0].lower() not in allowed:
            continue
        out.append({"name": r.get("name"), "full_name": full, "private": bool(r.get("private")),
                    "default_branch": r.get("default_branch"), "pushed_at": r.get("pushed_at"),
                    "description": (r.get("description") or "")[:200] or None})

    def branches(item):
        got = c.gh_get(f"repos/{item['full_name']}/branches?per_page=100")
        if isinstance(got, list):
            names = [b.get("name") for b in got if isinstance(b.get("name"), str)]
            d = item["default_branch"]
            item["branches"] = sorted(names, key=lambda n: (n != d, n))
        else:
            item["branches"] = None
    with ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(branches, out))
    try:                                   # 토큰에 쓰기 권한이 섞여 있지 않은지(하루 한 번, 토큰이 바뀌면 바로)
        pick = next((r for r in out if r["private"]), out[0] if out else None)    # 비공개 저장소가 판별이 정확하다
        c.gh_audit(pick["full_name"] if pick else None, private=bool(pick and pick["private"]))
    except Exception as e:                 # 점검이 저장소 목록을 막지 않게
        print(f"토큰 권한 점검 실패: {type(e).__name__}: {e}", file=sys.stderr)
    return out


def main():
    try:
        os.unlink(MARK)
    except OSError:
        pass
    repos = fetch()
    if repos is None:
        c.write_json(f"{c.STATE}/repos.json",
                     {"fetched_at": c.now(), "owner": c.gh_owner(), "error": "unavailable",
                      "repos": []})
        print("저장소 목록 조회 실패 (gh-token 확인)", file=sys.stderr)
        return 1
    c.write_json(f"{c.STATE}/repos.json",
                 {"fetched_at": c.now(), "owner": c.gh_owner(), "error": None, "repos": repos})
    return 0


if __name__ == "__main__":
    sys.exit(main())
