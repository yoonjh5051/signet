#!/bin/bash
# 빈 서버 테스트. 새로 만든 Linux 서버에 docs/ai-setup.md 의 순서대로 설치하고, 실제 docker 로 배포해 본다.
#
#   sudo SIGNET_FRESH_SERVER=yes signet-server/tests/fresh-server.sh
#
# 계정과 유닛을 만들고 /etc/hosts, /etc/caddy 를 고치고 컨테이너를 띄운다. **버릴 서버에서만 돌린다.** CI 의 새 가상
# 서버(.github/workflows/fresh-server.yml)가 쓴다. GitHub 대신 이 서버의 sshd 에 둔 저장소를 `--host` 로 읽는다.
# 안내의 compose 예시와 Caddy 설정, 강제 모드로 바꾸는 명령은 문서에서 그대로 꺼내 쓴다. 문서가 틀리면 여기서 걸린다.
set -euo pipefail
[[ $EUID -eq 0 && ${SIGNET_FRESH_SERVER:-} == yes ]] || { echo "버릴 서버에서만 돌립니다. 맨 위의 설명을 보세요." >&2; exit 2; }
[[ ! -e /etc/signet ]] || { echo "이미 signet 이 있는 서버입니다." >&2; exit 2; }
SRC="$(cd "$(dirname "$0")/../.." && pwd)"
GUIDE="$SRC/docs/ai-setup.md"
T=$(mktemp -d); chmod 755 "$T"
cd "$T"                 # 다른 계정으로 부르는 git 이 지금 폴더를 읽지 못하면 멈춘다
STATE=/var/lib/signet/state
export DEBIAN_FRONTEND=noninteractive

say()  { printf '\n\033[1m== %s\033[0m\n' "$*"; }
ok()   { echo "  통과: $*"; }
die()  { echo "  실패: $*" >&2; exit 1; }
trouble() {
  local rc=$?
  [[ $rc -eq 0 ]] && return
  echo; echo "── 실패했을 때의 상태 (종료 코드 $rc)"
  tail -n 40 $STATE/deploy/*.json 2>/dev/null || true
  for f in $(ls -t $STATE/deploy-logs/* 2>/dev/null | head -2); do echo "-- $f"; tail -n 40 "$f"; done
  journalctl -u 'signet-*' -n 40 --no-pager || true
  journalctl -u caddy -n 25 --no-pager | cut -c1-600 || true
  docker ps -a || true
}
trap trouble EXIT

# 문서의 코드 블록: block <언어> <그 안에 든 텍스트>
block() {
  python3 -I - "$GUIDE" "$1" "$2" <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
for lang, body in re.findall(r"^```(\w*)\n(.*?)^```", text, re.S | re.M):
    if lang == sys.argv[2] and sys.argv[3] in body:
        sys.stdout.write(body); break
else:
    sys.exit(f"문서에서 찾지 못함: {sys.argv[2]} … {sys.argv[3]}")
PY
}
get() { python3 -I -c 'import json,sys
d=json.load(open(sys.argv[1]))
for k in sys.argv[2].split("."): d=(d or {}).get(k)
print("" if d is None else d)' "$1" "$2" 2>/dev/null || true; }
page() { curl -s --max-time 10 --cacert "$CA" "https://$1/"; }

# ── 개발자의 PC 와 GitHub 를 대신하는 계정 ──
as_git() { sudo -u git -H env -u XDG_CONFIG_HOME "$@"; }        # CI 가 준 설정 폴더는 이 계정이 못 읽는다
dev() { as_git git -C "/home/git/work/$1" "${@:2}"; }
put() { cat > "/home/git/work/$1/$2"; chown git:git "/home/git/work/$1/$2"; }        # 내용은 표준 입력
push() {        # push <저장소> <제목> [git commit 옵션…]: 커밋해서 올리고 커밋을 TIP 에 둔다
  dev "$1" add -A; dev "$1" commit -q --allow-empty -m "$2" "${@:3}"; send "$1"
}
send() { dev "$1" push -q origin main; TIP=$(dev "$1" rev-parse HEAD); systemctl start signet-watch; }
# 배포 프로세스가 TIP 에 결론을 낼 때까지 기다린다. 타이머가 스스로 도는 것까지 테스트라 배포는 직접 부르지 않는다
wait_for() {    # wait_for <스택> <결과> [멈춘 단계]
  local f=$STATE/deploy/$1.json i
  for ((i = 0; i < 150; i++)); do
    if [[ $(get "$f" attempt) == "$TIP" && -z $(get "$f" running.id) ]]; then
      [[ $(get "$f" result) == "$2" ]] || die "$1: 결과가 $(get "$f" result) · $(get "$f" failed_step) · $(get "$f" reason) (바란 것: $2)"
      [[ -z ${3:-} || $(get "$f" failed_step) == "$3" ]] || die "$1: 멈춘 단계가 $(get "$f" failed_step) (바란 것: $3)"
      ok "$1 $2 ${3:-} $(get "$f" reason)"; return
    fi
    sleep 2
  done
  die "$1: 5분 안에 결론이 나지 않음"
}
shows() { local got; got=$(page "$1"); [[ $got == "$2" ]] || die "$1 이 '$got' 을 보여 줌 (바란 것: $2)"; ok "$1 → $2"; }

say "준비: 서버에 있어야 하는 것과 GitHub 를 대신할 저장소"
apt-get update -qq
apt-get install -y -qq git rsync openssh-client openssh-server python3 curl util-linux caddy apache2-utils >/dev/null
systemctl start ssh
echo "127.0.0.1 git.example.test signet.example.test myapp.example.test imgapp.example.test" >> /etc/hosts
useradd --create-home --shell /bin/bash git
as_git bash -euc '
  mkdir -p ~/.ssh ~/octocat ~/work; chmod 700 ~/.ssh
  ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/git_signing
  chmod 600 ~/.ssh/git_signing          # CI 의 가상 서버는 새 파일의 권한을 umask 대로 두지 않는다
  git config --global user.name octocat; git config --global user.email octocat@example.test
  git config --global init.defaultBranch main
  git config --global gpg.format ssh
  git config --global user.signingkey ~/.ssh/git_signing.pub
  git config --global commit.gpgsign true
  for r in myapp imgapp; do
    git init -q --bare ~/octocat/$r.git; git init -q ~/work/$r; git -C ~/work/$r remote add origin ~/octocat/$r.git
  done'

say "3. 서버에 설치"
cp -a "$SRC" /opt/signet && chown -R root:root /opt/signet
cd /opt/signet/signet-server
./install.sh --yes | tail -n 3
(umask 077; signet init --proxy host --domain signet.example.test </dev/null > "$T/init.txt")      # 비밀번호가 들어 있어 보이지 않는다
grep -q "관리자 계정" "$T/init.txt" || die "첫 관리 계정이 만들어지지 않음"
systemctl is-active -q signet-ops && ok "API 서버가 떴음"
signet doctor || true          # 스택과 키가 아직 없다는 말은 괜찮다

say "4. 주소와 HTTPS"
{ printf '{\n\tlocal_certs\n}\n'; block "" "handle /ops/*" | sed 's/example\.com/example.test/'
  printf 'imgapp.example.test {\n\treverse_proxy 127.0.0.1:3002\n}\n'; } > /etc/caddy/Caddyfile
caddy validate --config /etc/caddy/Caddyfile >/dev/null 2>&1 || die "문서의 Caddy 설정이 틀림"
systemctl restart caddy
CA=/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt
for ((i = 0; i < 30; i++)); do
  code=$(curl -s -o /dev/null -w '%{http_code}' --cacert $CA https://signet.example.test/ops/v1/status || true)
  [[ $code == 401 ]] && break; sleep 1
done
[[ $code == 401 ]] && ok "토큰 없이 부르면 401" || die "API 서버가 $code 로 답함"

say "5. 서명 키"
signet add-signer alice-pc "$(cat /home/git/.ssh/git_signing.pub)"
signet list-signers | grep -q alice-pc && ok "등록됨"

say "6. 스택 추가 (관찰 모드)"
add_stack() {        # add_stack <이름> [옵션…]: 스택을 더하고 배포 키와 호스트 키를 등록한다
  signet add-stack "$1" "octocat/$1" --branch main --url "https://$1.example.test" --host git.example.test "${@:2}"
  sed 's/^/restrict /' "/etc/signet/watch/octocat__$1_ed25519.pub" >> /home/git/.ssh/authorized_keys
  chown git:git /home/git/.ssh/authorized_keys; chmod 600 /home/git/.ssh/authorized_keys
  grep -q '^git.example.test' /etc/signet/watch/known_hosts || ssh-keyscan git.example.test 2>/dev/null >> /etc/signet/watch/known_hosts
}
add_stack myapp
block bash "openssl rand -hex 24" > "$T/env.sh"; bash -eu "$T/env.sh"; bash -eu "$T/env.sh"
[[ $(grep -c '^DB_PASSWORD=' /srv/myapp/.env) == 1 ]] && ok "비밀번호를 만들어 한 줄만 적음"
block yaml "127.0.0.1:3001:8080" | put myapp compose.yaml
put myapp Dockerfile <<'X'
FROM python:3.13-alpine
COPY app.py version.txt /
CMD ["python", "-u", "/app.py"]
X
put myapp app.py <<'X'
import http.server, signal, sys
V = open("/version.txt").read().strip()
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        bad = self.path == "/healthz" and V == "broken"
        self.send_response(500 if bad else 200); self.end_headers(); self.wfile.write(V.encode())
    def log_message(self, *a): pass
signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
http.server.ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()
X
echo v1 | put myapp version.txt
printf '.env\n' | put myapp .gitignore
push myapp "첫 커밋"
for ((i = 0; i < 60; i++)); do [[ $(get $STATE/stacks/myapp.json signature.status) == valid ]] && break; sleep 1; done
[[ $(get $STATE/stacks/myapp.json signature.status) == valid ]] && ok "서명이 valid" || die "서명 판정: $(cat $STATE/stacks/myapp.json)"
signet check myapp || die "check 가 문제를 찾음"
sleep 35; [[ -z $(docker ps -aq --filter label=com.docker.compose.project=myapp) ]] && ok "관찰 모드에서는 배포하지 않음"

say "7. 강제 모드로 바꾸고 첫 배포"
block bash "s/^mode = " | grep '^sudo sed' > "$T/enforce.sh"; bash -eu "$T/enforce.sh"
grep -q '^mode = "enforce"' /etc/signet/stacks.d/myapp.toml || die "문서의 명령으로 모드가 바뀌지 않음"
wait_for myapp succeeded; shows myapp.example.test v1

say "새 커밋이 배포된다"
echo v2 | put myapp version.txt; push myapp "v2"
wait_for myapp succeeded; shows myapp.example.test v2

say "서명 없는 커밋은 거부되고 돌던 것은 그대로다"
echo evil | put myapp version.txt; push myapp "서명 없음" --no-gpg-sign
wait_for myapp rejected 서명; shows myapp.example.test v2
echo v3 | put myapp version.txt; push myapp "v3"
wait_for myapp succeeded; shows myapp.example.test v3

say "서명한 두 커밋을 버튼으로 합친 것과 같은 병합(서명 없음)은 다시 계산해 받는다"
dev myapp switch -q -c feature; echo f | put myapp feature.txt; dev myapp add -A; dev myapp commit -q -m "기능"
dev myapp switch -q main; echo v4 | put myapp version.txt; dev myapp add -A; dev myapp commit -q -m "v4"
dev myapp merge -q --no-ff --no-gpg-sign -m "Merge pull request #1 from octocat/feature" feature; send myapp
wait_for myapp succeeded; shows myapp.example.test v4
[[ $(get $STATE/stacks/myapp.json signature.via) == merge ]] && ok "GitHub 병합으로 표시" || die "via 가 merge 가 아님"

say "봇의 커밋(모르는 서명)을 버튼으로 합치면 거부되고, 로컬에서 병합해 서명하면 된다"
dev myapp switch -q -c bot; echo b | put myapp bot.txt; dev myapp add -A; dev myapp commit -q --no-gpg-sign -m "bump"
dev myapp switch -q main; dev myapp merge -q --no-ff --no-gpg-sign -m "Merge pull request #2 from octocat/bot" bot; send myapp
wait_for myapp rejected 서명
dev myapp push -q --force origin HEAD~1:main; dev myapp reset -q --hard HEAD~1; systemctl start signet-watch
dev myapp merge -q --no-ff -m "bot 병합" bot; send myapp
wait_for myapp succeeded

say ".env 에 없는 이름"
sed 's/^    env_file: .env$/&\n    labels: {note: "${NEW_NAME}"}/' /home/git/work/myapp/compose.yaml > "$T/c.yaml"
put myapp compose.yaml < "$T/c.yaml"; push myapp "새 이름"
wait_for myapp failed "정책 검사"; get $STATE/deploy/myapp.json reason | grep -q NEW_NAME || die "이름을 알려 주지 않음"
shows myapp.example.test v4
echo "NEW_NAME=x" >> /srv/myapp/.env; push myapp "채운 뒤"
wait_for myapp succeeded

say "compose 정책에 걸린 것을 고치거나 허용한다"
cp /home/git/work/myapp/compose.yaml "$T/good.yaml"; docker network create edge-net >/dev/null
sed 's/"127.0.0.1:3001:8080"/"3001:8080"/' "$T/good.yaml" | put myapp compose.yaml; push myapp "모든 주소에 엶"
wait_for myapp failed "정책 검사"; shows myapp.example.test v4
(signet check myapp || true) | tee "$T/check.txt"
grep -qF '"3001:8080" → "127.0.0.1:3001:8080"' "$T/check.txt" && ok "check 가 고칠 줄을 보여 줌" || die "고칠 줄이 없음"
{ sed 's|^    env_file: .env$|&\n    volumes: ["/etc/localtime:/etc/localtime:ro"]\n    networks: [default, edge]|' "$T/good.yaml"
  printf '\nnetworks:\n  edge: {name: edge-net, external: true}\n'; } > "$T/c.yaml"
put myapp compose.yaml < "$T/c.yaml"; push myapp "프록시의 네트워크"
wait_for myapp failed "정책 검사"
(signet check myapp || true) | tee "$T/check.txt"; ! grep -q localtime "$T/check.txt" || die "시간대 파일이 막힘"
grep -o 'sudo signet allow myapp .*' "$T/check.txt" > "$T/allow.sh"; cat "$T/allow.sh"; bash -eu "$T/allow.sh"
signet check myapp && ok "보여 준 명령을 돌린 뒤에는 문제 없음" || die "허용한 뒤에도 걸림"
push myapp "허용한 뒤"
wait_for myapp succeeded; shows myapp.example.test v4

say "서브모듈과 Git LFS 파일"
printf 'version https://git-lfs.github.com/spec/v1\noid sha256:%064d\nsize 5\n' 0 | put myapp logo.bin
dev myapp add logo.bin; dev myapp update-index --add --cacheinfo "160000,$(dev myapp rev-parse HEAD),libs/x"
sudo -u git mkdir -p /home/git/work/myapp/libs/x
dev myapp commit -q -m "서브모듈과 LFS"; send myapp
wait_for myapp failed 체크아웃; shows myapp.example.test v4
(signet check myapp || true) | grep "libs/x.*logo.bin" || die "check 가 알려 주지 않음"
printf 'libs/x export-ignore\nlogo.bin export-ignore\nbot.txt export-ignore\n' | put myapp .gitattributes
dev myapp add .gitattributes; dev myapp commit -q -m "뺀다"; send myapp
wait_for myapp succeeded
# git archive 는 뺀 경로의 윗폴더(libs)를 빈 폴더로 남긴다
[[ ! -e /srv/myapp/logo.bin && ! -e /srv/myapp/libs/x ]] && ok "뺀 것은 배포 폴더에 없음" || die "뺀 것이 놓임"
[[ -e /srv/myapp/bot.txt ]] && ok "빼기 전에 배포된 파일은 남음(문서대로)" || die "문서와 다름: 전에 배포된 파일이 지워짐"

say "헬스체크가 통과하지 못하는 버전"
printf '[deploy]\nwait_timeout = 40\n' | put myapp signet.config.toml
echo broken | put myapp version.txt; dev myapp add version.txt signet.config.toml; dev myapp commit -q -m "고장"; send myapp
wait_for myapp failed "컨테이너 교체·확인"
[[ $(cat /srv/myapp/version.txt) == v4 ]] && ok "파일은 이전 배포본으로" || die "파일이 되돌려지지 않음"
echo v5 | put myapp version.txt; dev myapp add version.txt; dev myapp commit -q -m "v5"; send myapp
wait_for myapp succeeded; shows myapp.example.test v5

say "CI 가 만든 비공개 이미지"
mkdir "$T/auth"; PW=$(openssl rand -hex 12); htpasswd -Bbn ci "$PW" > "$T/auth/htpasswd"
docker run -d --name registry -p 127.0.0.1:5000:5000 -v "$T/auth:/auth:ro" -e REGISTRY_AUTH=htpasswd \
  -e REGISTRY_AUTH_HTPASSWD_REALM=r -e REGISTRY_AUTH_HTPASSWD_PATH=/auth/htpasswd registry:2 >/dev/null
CI="env HOME=$T"; IMG=localhost:5000/imgapp:latest
for ((i = 0; i < 30; i++)); do curl -s -o /dev/null http://127.0.0.1:5000/v2/ && break; sleep 1; done
printf %s "$PW" | $CI docker login localhost:5000 -u ci --password-stdin >/dev/null 2>&1
release() {     # CI 가 새 이미지를 올린다. 이 서버에는 아무 이름도 남기지 않는다
  mkdir -p "$T/img"; cp /home/git/work/myapp/{Dockerfile,app.py} "$T/img/"; echo "$1" > "$T/img/version.txt"
  local have; have=$(docker image inspect -f '{{.Id}}' $IMG 2>/dev/null || true)
  $CI docker build -q -t "build:$1" "$T/img" >/dev/null; docker tag "build:$1" $IMG; $CI docker push -q $IMG >/dev/null; docker rmi $IMG >/dev/null
  [[ -z $have ]] || docker tag "$have" $IMG
}
release i1
add_stack imgapp --enforce --proxy-network edge-net
[[ $(signet allow imgapp) == "networks: edge-net" ]] && ok "프록시 네트워크를 허용한 채로 추가됨" || die "허용 목록이 다름"
image_compose() { put imgapp compose.yaml <<X
services:
  web:
    image: $IMG
$1
    ports: ["127.0.0.1:3002:8080"]
    healthcheck: {test: ["CMD", "wget", "-qO-", "http://127.0.0.1:8080/healthz"], interval: 2s, retries: 10}
X
}
image_compose ""; push imgapp "이미지"
wait_for imgapp failed "컨테이너 교체·확인"
printf %s "$PW" | env HOME=/var/lib/signet/deploy-home docker login localhost:5000 -u ci --password-stdin >/dev/null 2>&1
push imgapp "로그인한 뒤"
wait_for imgapp succeeded; shows imgapp.example.test i1
release i2; push imgapp "새 이미지, pull_policy 없음"
wait_for imgapp succeeded; shows imgapp.example.test i1        # 성공인데 옛 것이다. 그래서 알려 준다
grep -q pull_policy "$STATE/deploy-logs/$(get $STATE/deploy/imgapp.json last_id).log" && ok "배포 로그가 알려 줌" || die "로그에 없음"
image_compose "    pull_policy: always"; push imgapp "pull_policy: always"
wait_for imgapp succeeded; shows imgapp.example.test i2

say "명령줄 도구로 등록하고 다룬다 (HTTPS 와 API 서버를 거쳐)"
BOB=$(openssl rand -hex 12); printf '%s\n' "$BOB" | signet add-account bob --role deployer >/dev/null
as_git ssh-keygen -q -t ed25519 -N "" -f /home/git/.ssh/id_ed25519; chmod 600 /home/git/.ssh/id_ed25519
install -m 644 $CA "$T/ca.crt"
ctl() { printf '%s\n' "$BOB" | as_git SSL_CERT_FILE="$T/ca.crt" setsid -w python3 "/opt/signet/signet-cli/signetctl.py" "$@" 2>&1; }
ctl enroll https://signet.example.test/ops/v1 --name bob-laptop --user bob
signet approve-signer bob-laptop
for ((i = 0; i < 30; i++)); do ctl status > "$T/status.txt" && break; sleep 2; done
grep -q myapp "$T/status.txt" && ok "승인된 뒤 상태가 보임" || { cat "$T/status.txt"; die "상태를 읽지 못함"; }
ctl pause myapp --reason 테스트; for ((i = 0; i < 20; i++)); do [[ -e $STATE/deploy/myapp.paused ]] && break; sleep 1; done
[[ -e $STATE/deploy/myapp.paused ]] && ok "일시정지" || die "일시정지가 반영되지 않음"
ctl resume myapp; for ((i = 0; i < 20; i++)); do [[ ! -e $STATE/deploy/myapp.paused ]] && break; sleep 1; done
[[ ! -e $STATE/deploy/myapp.paused ]] && ok "재개" || die "재개가 반영되지 않음"

say "갱신"
if ./install.sh --yes --require-signed > "$T/up.txt" 2>&1; then die "--require-signed 가 남의 서명을 받음"; fi
grep -q "직접 서명해" "$T/up.txt" && ok "--require-signed 는 이유를 적고 멈춤" || { cat "$T/up.txt"; die "이유가 없음"; }
./install.sh --yes | tail -n 1
echo v6 | put myapp version.txt; dev myapp add version.txt; dev myapp commit -q -m "v6"; send myapp
wait_for myapp succeeded; shows myapp.example.test v6
signet doctor || true

say "스택 제외"
left() { docker ps -aq --filter "label=com.docker.compose.project=$1"; }
signet remove-stack imgapp --purge; signet remove-stack myapp --down
for ((i = 0; i < 60; i++)); do [[ -z $(left imgapp)$(left myapp) && ! -e /srv/imgapp ]] && break; sleep 2; done
[[ -z $(left imgapp) && ! -e /srv/imgapp ]] && ok "imgapp: 컨테이너와 폴더가 없음" || die "imgapp 이 남음"
[[ -z $(left myapp) && -s /srv/myapp/.env ]] && ok "myapp: 컨테이너만 내려감" || die "myapp 의 상태가 다름"
docker volume ls -q | grep -q '^myapp_db-data$' && ok "볼륨은 남음" || die "볼륨이 없음"

say "모두 통과했습니다"
