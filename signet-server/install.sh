#!/bin/bash
# signet-server 설치·갱신. 집 LAN 에서 root 로 직접 실행한다(자동 배포 대상이 아니다).
#   sudo ./install.sh          차이를 보여 주고 물어본 뒤 설치
#   sudo ./install.sh --yes    묻지 않고 설치
# 계정·폴더·유닛을 만들고 코드를 /usr/local/lib/signet 에 복사한다.
# /etc/signet 의 설정(projects.toml, allowed_signers, 키, 토큰)은 없을 때만 만든다 — 덮어쓰지 않는다.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "root 로 실행해야 한다" >&2; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"
LIB=/usr/local/lib/signet
ETC=/etc/signet
VAR=/var/lib/signet

if [[ -d $LIB/signet ]]; then
  echo "== 설치본과의 차이"
  diff -ru "$LIB/signet" "$SRC/signet" --exclude=__pycache__ || true
  for u in "$SRC"/systemd/*; do diff -u "/etc/systemd/system/$(basename "$u")" "$u" || true; done
fi
if [[ ${1:-} != --yes ]]; then
  read -r -p "설치할까요? [y/N] " a; [[ $a == y || $a == Y ]] || exit 1
fi

getent passwd signet     >/dev/null || useradd --system --home-dir $VAR --no-create-home --shell /usr/sbin/nologin signet
getent passwd signet-ops >/dev/null || useradd --system --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin signet-ops

install -d -o root   -g root       -m 755  $LIB $ETC $VAR
install -d -o root   -g signet     -m 750  $ETC/watch
install -d -o signet -g signet     -m 755  $VAR/mirror $VAR/pending
install -d -o root   -g root       -m 755  $VAR/pub
install -d -o root   -g root       -m 700  $VAR/intake
install -d -o root   -g signet-ops -m 2750 $VAR/state $VAR/state/stacks $VAR/state/deploy $VAR/state/deploy-logs
install -d -o root   -g root       -m 755  $VAR/stage
install -d -o root   -g root       -m 700  $VAR/deploy-home $ETC/deploy
install -d -o root   -g root       -m 755  $ETC/stacks.d $LIB/templates
install -d -o root   -g root       -m 755  $VAR/edge $VAR/edge/sites
install -o root -g root -m 755 "$SRC"/templates/*.sh $LIB/templates/
# 계정 관리를 맡길 화면이 있을 때 쓰는 곳(선택). 목록은 root 가 쓰고, requests 의 주인은 그 화면의 uid 로 직접 바꾼다.
install -d -o root -g root -m 755 $VAR/accounts
[[ -d $VAR/accounts/requests ]] || install -d -o root -g root -m 700 $VAR/accounts/requests
[[ -e $ETC/gh-owner ]] || install -o root -g root -m 644 /dev/null $ETC/gh-owner
# 등록 요청을 내려놓는 곳. 없을 때만 만든다. 기본 주인은 창구(signet 에 만든 계정을 쓸 때)이고,
# 계정 확인을 따로 둔 앞단에 맡긴다면 주인을 그 앞단의 uid 로 직접 바꾼다. 이미 있으면 건드리지 않는다.
[[ -d $VAR/enroll ]] || install -d -o signet-ops -g signet-ops -m 700 $VAR/enroll

rm -rf $LIB/signet.new
install -d -m 755 $LIB/signet.new
install -o root -g root -m 644 "$SRC"/signet/*.py $LIB/signet.new/
install -o root -g root -m 644 "$SRC/run.py" $LIB/run.py
# 관리 명령: signet add-account <이름>, signet set-otp <이름> …
printf '#!/bin/sh\nexec /usr/bin/python3 -I -B %s/run.py admin "$@"\n' "$LIB" > /usr/local/bin/signet.new
chown root:root /usr/local/bin/signet.new; chmod 755 /usr/local/bin/signet.new; mv /usr/local/bin/signet.new /usr/local/bin/signet
rm -rf $LIB/signet.old; [[ -d $LIB/signet ]] && mv $LIB/signet $LIB/signet.old
mv $LIB/signet.new $LIB/signet; rm -rf $LIB/signet.old

COMMIT=$(git -c safe.directory='*' -C "$SRC" rev-parse HEAD 2>/dev/null || echo unknown)
DIRTY=$(git -c safe.directory='*' -C "$SRC" status --porcelain -- . 2>/dev/null | grep -q . && echo true || echo false)
printf '{"commit": "%s", "dirty": %s, "installed_at": "%s"}\n' "$COMMIT" "$DIRTY" "$(date -u +%FT%TZ)" > $LIB/VERSION.json

[[ -e $ETC/projects.toml   ]] || install -o root -g root -m 644 "$SRC/etc/projects.example.toml" $ETC/projects.toml
[[ -e $ETC/allowed_signers ]] || install -o root -g root -m 644 "$SRC/etc/allowed_signers" $ETC/
# 배포 절차(/etc/signet/deploy/<스택>.sh)와 projects.toml 은 서버마다 다르다 — 설치가 건드리지 않는다.
# 그 사본은 저장소에 올리지 않는다. 두려면 local/ 아래에 둔다(.signet.env 의 SIGNET_SITE_DIR).
[[ -e $ETC/gh-token ]] && chown root:root $ETC/gh-token && chmod 600 $ETC/gh-token
[[ -e $ETC/ops-tokens      ]] || install -o root -g signet-ops -m 640 /dev/null $ETC/ops-tokens
[[ -e $ETC/accounts.json   ]] && chown root:signet-ops $ETC/accounts.json && chmod 640 $ETC/accounts.json

install -o root -g root -m 644 "$SRC"/systemd/* /etc/systemd/system/
systemctl daemon-reload
systemctl enable -q --now signet-watch.timer signet-collect.timer signet-deploy.timer signet-verify.path signet-enroll.path signet-repos.path
systemctl try-restart signet-verify.path signet-enroll.path signet-repos.path    # 바뀐 감시 경로를 다시 읽힌다
systemctl enable -q signet-ops.service
systemctl restart signet-ops.service
echo "설치 완료: $COMMIT (dirty=$DIRTY)"
