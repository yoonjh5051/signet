#!/bin/bash
# signet-server 설치·갱신. 집 LAN 에서 root 로 직접 실행한다(자동 배포 대상이 아니다).
#   sudo ./install.sh          차이를 보여 주고 물어본 뒤 설치
#   sudo ./install.sh --yes    묻지 않고 설치
#   sudo ./install.sh --require-signed   받은 커밋(HEAD)이 이 서버가 허용한 키로 서명돼 있을 때만 설치
#   --no-start                 유닛을 켜지 않는다(이미 꺼 둔 서버를 갱신할 때)
# 계정·폴더·유닛을 만들고 코드를 /usr/local/lib/signet 에 복사한다.
# /etc/signet 의 설정(projects.toml, allowed_signers, 키, 토큰)은 없을 때만 만든다 — 덮어쓰지 않는다.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "root 로 실행해야 한다" >&2; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"
LIB=/usr/local/lib/signet
ETC=/etc/signet
VAR=/var/lib/signet

# ── 사전 점검: 빠진 것이 있으면 아무것도 바꾸지 않고 멈춘다 ──
# (여기서 걸러 두지 않으면 설치는 끝나는데 유닛이 전부 죽은 채로 남는다)
miss=()
if ! /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
  miss+=("python3 3.11 이상 (/usr/bin/python3 은 $(/usr/bin/python3 -V 2>&1 || echo 없음))")
fi
for t in git ssh-keygen rsync setpriv tar systemctl; do
  command -v "$t" >/dev/null || miss+=("$t")
done
if command -v git >/dev/null; then
  gv=$(git --version | sed -E 's/^git version ([0-9]+)\.([0-9]+).*/\1 \2/')
  read -r gmaj gmin <<<"$gv"
  (( gmaj > 2 || (gmaj == 2 && gmin >= 34) )) || miss+=("git 2.34 이상 (지금 $(git --version))")
fi
if (( ${#miss[@]} )); then
  echo "설치하기 전에 아래가 필요합니다:" >&2
  printf '  - %s\n' "${miss[@]}" >&2
  echo "  Debian·Ubuntu 예:  sudo apt install python3 git openssh-client rsync util-linux" >&2
  exit 1
fi
# 배포(enforce)에만 필요한 것. 없어도 관찰 모드는 돈다.
PATH="$PATH:/snap/bin"
if ! command -v docker >/dev/null; then
  echo "참고: docker 가 없습니다. 관찰 모드는 되지만 배포에는 docker 와 compose 플러그인이 필요합니다."
elif ! docker compose version >/dev/null 2>&1; then
  echo "참고: docker compose 플러그인이 없습니다 (Debian·Ubuntu: sudo apt install docker-compose-plugin)."
fi

if [[ -d $LIB/signet ]]; then
  echo "== 설치본과의 차이"
  diff -ru "$LIB/signet" "$SRC/signet" --exclude=__pycache__ || true
  for u in "$SRC"/systemd/*; do diff -u "/etc/systemd/system/$(basename "$u")" "$u" || true; done
fi
YES=0; NEED_SIG=0; START=1
for arg in "$@"; do
  case $arg in
    --yes) YES=1 ;;
    --require-signed) NEED_SIG=1 ;;
    --no-start) START=0 ;;
    *) echo "모르는 옵션: $arg" >&2; exit 2 ;;
  esac
done

# ── 받은 코드의 서명. 이 서버의 허용 키(없으면 저장소에 든 것)로 HEAD 를 확인한다 ──
# signet 은 서명한 커밋만 배포한다. signet 자신도 같은 기준으로 설치할 수 있게 한다.
# root 가 남의 저장소에서 git 을 돌리면 그 저장소의 .git/config(core.fsmonitor, gpg.ssh.program …)가 root 로
# 프로그램을 실행할 수 있다. 소스 저장소는 root 소유여야 하고, 그래도 실행에 닿는 설정은 끈다.
GITDIR=$(cd "$SRC" && git -c safe.directory='*' -c core.fsmonitor=false rev-parse --absolute-git-dir 2>/dev/null || true)
if [[ -n $GITDIR ]] && [[ $(stat -c %u "$GITDIR") != 0 || $(stat -c %u "$GITDIR/config" 2>/dev/null || echo 0) != 0 ]]; then
  echo "소스 저장소($GITDIR)의 소유자가 root 가 아닙니다. root 로 git 을 돌리면 그 설정이 root 로 프로그램을 실행할 수 있어 설치하지 않습니다." >&2
  echo "  sudo chown -R root:root $(dirname "$GITDIR")   또는 root 로 다시 clone 하세요." >&2
  exit 1
fi
G=(env GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git -c safe.directory='*' -c core.fsmonitor=false
   -c core.hooksPath=/dev/null -c gpg.ssh.program=ssh-keygen -C "$SRC")
VERSION=$(tr -d ' \n' < "$SRC/VERSION" 2>/dev/null || echo "?")
# 서명은 이 서버가 허용한 키로만 확인한다. 저장소에 든 키로 확인하면 받은 코드가 자기 자신을 보증하는 것과 같다.
SIGNERS=$ETC/allowed_signers
if [[ ! -s $SIGNERS ]]; then
  SIGNERS="$SRC/etc/allowed_signers"
  if (( NEED_SIG )); then
    echo "--require-signed: 이 서버에 허용한 키($ETC/allowed_signers)가 없어 서명을 확인할 수 없습니다. 설치하지 않습니다." >&2
    exit 1
  fi
fi
SIGNED=none
if "${G[@]}" rev-parse HEAD >/dev/null 2>&1; then
  # 출력을 다 받아서 본다. grep -q 로 이으면 먼저 끝난 grep 때문에 git 이 실패한 것이 되고(pipefail), 바뀐 파일이
  # 아주 많을 때 깨끗하다고 볼 수 있다. git 이 답하지 못해도 깨끗하다고 보지 않는다.
  if ! CHANGES=$("${G[@]}" status --porcelain -- . 2>/dev/null) || [[ -n $CHANGES ]]; then
    SIGNED=dirty
  elif "${G[@]}" -c gpg.format=ssh -c gpg.ssh.allowedSignersFile="$SIGNERS" verify-commit HEAD >/dev/null 2>&1; then
    SIGNED=valid
  fi
fi
case $SIGNED in
  valid) echo "서명 확인: HEAD 는 이 서버가 허용한 키로 서명돼 있습니다." ;;
  dirty) echo "서명 확인: 커밋하지 않은 변경이 있어 서명으로 보증되지 않는 코드입니다." ;;
  *)     echo "서명 확인: HEAD 에 이 서버가 허용한 키의 서명이 없습니다." ;;
esac
if (( NEED_SIG )) && [[ $SIGNED != valid ]]; then
  echo "--require-signed: 설치하지 않습니다." >&2
  echo "  이 옵션은 마지막 커밋을 이 서버에 등록한 키로 직접 서명해 올리는 경우에 씁니다. 남이 만든 signet 을 받아 쓰거나" >&2
  echo "  마지막 커밋이 GitHub 의 병합 커밋이면 항상 여기서 멈춥니다. 그때는 옵션 없이 실행해 차이를 보고 설치하세요." >&2
  exit 1
fi

if (( ! YES )); then
  read -r -p "설치할까요? [y/N] " a; [[ $a == y || $a == Y ]] || exit 1
fi

getent passwd signet     >/dev/null || useradd --system --home-dir $VAR --no-create-home --shell /usr/sbin/nologin signet
getent passwd signet-ops >/dev/null || useradd --system --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin signet-ops
getent passwd signet-notify >/dev/null || useradd --system --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin signet-notify

install -d -o root   -g root       -m 755  $LIB $ETC $VAR
install -d -o root   -g signet     -m 750  $ETC/watch
install -d -o signet -g signet     -m 750  $VAR/mirror $VAR/pending
install -d -o root   -g root       -m 755  $VAR/pub
install -d -o root   -g root       -m 700  $VAR/intake
install -d -o root   -g signet-ops -m 2750 $VAR/state $VAR/state/stacks $VAR/state/deploy $VAR/state/deploy-logs
install -d -o root   -g root       -m 755  $VAR/stage
install -d -o signet-notify -g signet-notify -m 755 $VAR/notify
[[ -e $ETC/notify-url ]] && chown root:signet-notify $ETC/notify-url && chmod 640 $ETC/notify-url
install -d -o root   -g root       -m 700  $VAR/deploy-home $ETC/deploy
install -d -o root   -g root       -m 755  $ETC/stacks.d $LIB/templates
install -o root -g root -m 755 "$SRC"/templates/*.sh $LIB/templates/
# 감시가 GitHub 에 붙을 때 확인하는 호스트 키. 없을 때만 넣는다.
[[ -e $ETC/watch/known_hosts ]] || install -o root -g root -m 644 "$SRC/etc/github_known_hosts" $ETC/watch/known_hosts
# 0.13 에서 관리 화면의 계정 요청을 없앴다. 예전 폴더가 남아 있으면 알린다(외부 화면이 마운트했을 수 있어 지우지 않는다).
[[ -d $VAR/accounts ]] && echo "참고: $VAR/accounts 는 더 쓰지 않습니다. 이 폴더를 마운트한 컨테이너에서 빼고 지워 주세요 (UPGRADING.md 0.13.0)."
[[ -e $ETC/gh-owner ]] || install -o root -g root -m 644 /dev/null $ETC/gh-owner
# 이 서버의 식별자(무작위). 앱이 서버 여러 대를 구분하는 데 쓴다. 없을 때만 만든다.
if [[ ! -s $ETC/server-id ]]; then
  ( umask 022; head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n' > $ETC/server-id.new; echo >> $ETC/server-id.new )
  chown root:root $ETC/server-id.new; chmod 644 $ETC/server-id.new; mv $ETC/server-id.new $ETC/server-id
fi
# API 서버가 계정 확인을 마친 요청을 내려놓는 곳. 없을 때만 만든다(이미 있으면 소유자를 건드리지 않는다).
[[ -d $VAR/enroll ]] || install -d -o signet-ops -g signet-ops -m 700 $VAR/enroll

rm -rf $LIB/signet.new
install -d -m 755 $LIB/signet.new
install -o root -g root -m 644 "$SRC"/signet/*.py $LIB/signet.new/
install -o root -g root -m 644 "$SRC/run.py" $LIB/run.py
# 기본 웹 화면의 정적 파일 셋. [ops] web = true 를 적은 서버에서만 나간다.
install -d -o root -g root -m 755 $LIB/web
install -o root -g root -m 644 "$SRC"/web/index.html "$SRC"/web/app.js "$SRC"/web/app.css $LIB/web/
# 관리 명령: signet add-account <이름>, signet set-otp <이름> …
printf '#!/bin/sh\nexec /usr/bin/python3 -I -B %s/run.py admin "$@"\n' "$LIB" > /usr/local/bin/signet.new
chown root:root /usr/local/bin/signet.new; chmod 755 /usr/local/bin/signet.new; mv /usr/local/bin/signet.new /usr/local/bin/signet
rm -rf $LIB/signet.old; [[ -d $LIB/signet ]] && mv $LIB/signet $LIB/signet.old
mv $LIB/signet.new $LIB/signet; rm -rf $LIB/signet.old

COMMIT=$("${G[@]}" rev-parse HEAD 2>/dev/null || echo unknown)
DIRTY=$([[ $SIGNED == dirty ]] && echo true || echo false)
TAG=$("${G[@]}" describe --tags --exact-match HEAD 2>/dev/null || true)
printf '{"version": "%s", "tag": "%s", "commit": "%s", "dirty": %s, "signed": %s, "installed_at": "%s"}\n' \
  "$VERSION" "$TAG" "$COMMIT" "$DIRTY" "$([[ $SIGNED == valid ]] && echo true || echo false)" "$(date -u +%FT%TZ)" > $LIB/VERSION.json

[[ -e $ETC/projects.toml   ]] || install -o root -g root -m 644 "$SRC/etc/projects.example.toml" $ETC/projects.toml
[[ -e $ETC/allowed_signers ]] || install -o root -g root -m 644 "$SRC/etc/allowed_signers" $ETC/
# 배포 절차(/etc/signet/deploy/<스택>.sh)와 projects.toml 은 서버마다 다르다 — 설치가 건드리지 않는다.
# 그 사본은 저장소에 올리지 않는다. 두려면 local/ 아래에 둔다(.signet.env 의 SIGNET_SITE_DIR).
[[ -e $ETC/gh-token ]] && chown root:root $ETC/gh-token && chmod 600 $ETC/gh-token
[[ -e $ETC/ops-tokens      ]] || install -o root -g signet-ops -m 640 /dev/null $ETC/ops-tokens
[[ -e $ETC/accounts.json   ]] && chown root:signet-ops $ETC/accounts.json && chmod 640 $ETC/accounts.json

install -o root -g root -m 644 "$SRC"/systemd/* /etc/systemd/system/
systemctl daemon-reload
if (( ! START )); then
  echo "설치 완료: $VERSION $COMMIT (dirty=$DIRTY). 유닛은 건드리지 않았습니다(--no-start)."
  exit 0
fi
systemctl enable -q --now signet-watch.timer signet-collect.timer signet-deploy.timer signet-notify.timer signet-verify.path signet-enroll.path signet-repos.path
systemctl try-restart signet-verify.path signet-enroll.path signet-repos.path    # 바뀐 감시 경로를 다시 읽힌다
systemctl enable -q signet-ops.service
systemctl restart signet-ops.service

# API 서버가 실제로 떴는지 본다. 떠 있지 않으면 설치가 끝났다고 말하지 않는다.
sleep 2
if ! systemctl is-active -q signet-ops.service; then
  echo "API 서버(signet-ops)가 뜨지 않았습니다. 아래 기록을 확인해 주세요." >&2
  journalctl -u signet-ops -n 15 --no-pager >&2 || true
  echo "흔한 원인: [ops] listen 의 주소가 아직 없거나(docker 네트워크) 포트를 다른 프로그램이 쓰고 있습니다." >&2
  exit 1
fi
# API 서버는 기본으로 이 서버 안(localhost)에서 오는 요청만 받는다. 다른 주소에서 듣게 해 두고
# 허용 대역을 더하지 않으면 요청이 아무 알림 없이 버려진다(접속하는 쪽은 시간 초과만 본다).
LISTEN=$(/usr/bin/python3 -I -c 'import tomllib,sys
print((tomllib.load(open(sys.argv[1],"rb")).get("ops") or {}).get("listen","127.0.0.1:3300"))' $ETC/projects.toml 2>/dev/null || echo "?")
if [[ $LISTEN != 127.* && $LISTEN != "?" ]] && ! grep -qs '^IPAddressAllow=' /etc/systemd/system/signet-ops.service.d/*.conf; then
  echo "주의: API 서버가 $LISTEN 에서 듣지만 허용 대역이 localhost 뿐입니다."
  echo "      /etc/systemd/system/signet-ops.service.d/local.conf 에 [Service] IPAddressAllow=<대역> 을 더해야 합니다."
fi
echo "설치 완료: $VERSION $COMMIT (dirty=$DIRTY)"
if [[ ! -s $ETC/accounts.json ]] && ! id signet-deploy >/dev/null 2>&1; then
  echo "처음 설치했다면 이어서:  sudo signet init"
fi
