#!/bin/bash
# 조회 토큰 발급·폐기. 서버에는 해시만 남는다. 토큰은 한 번만 출력된다.
#   sudo ./token.sh add <기기 이름>
#   sudo ./token.sh list
#   sudo ./token.sh revoke <기기 이름>
set -euo pipefail
F=/etc/signet/ops-tokens
# 한 줄은 '<sha256> <기기 이름> [등록한 계정 [키의 지문]]'. 앱으로 등록한 기기는 셋째 칸이 있으므로 둘째 칸만 견준다.
name_ok() { [[ ${1:-} =~ ^[A-Za-z0-9._-]+$ ]] || { echo "기기 이름: 영문·숫자·._-" >&2; exit 1; }; }
row() { printf '^[0-9a-f]\{64\}[[:space:]]\{1,\}%s\([[:space:]]\|$\)' "${1//./\\.}"; }
case ${1:-} in
  add)
    name_ok "${2:-}"
    grep -q "$(row "$2")" $F && { echo "이미 있는 이름: $2" >&2; exit 1; }
    T="sgt_$(head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n')"
    printf '%s %s\n' "$(printf %s "$T" | sha256sum | cut -d' ' -f1)" "$2" >> $F
    echo "$T" ;;
  list)   awk '!/^#/ && NF>=2 {print $2, substr($1,1,12)"…"}' $F ;;
  revoke)
    name_ok "${2:-}"
    grep -q "$(row "$2")" $F || { echo "그런 기기의 조회 토큰이 없습니다: $2" >&2; exit 1; }
    sed -i "/$(row "$2")/d" $F; echo "폐기: $2" ;;
  *) sed -n '2,5p' "$0"; exit 1 ;;
esac
