#!/bin/bash
# 정해진 배포 절차 "compose": 저장소의 compose 파일을 그대로 빌드해 올린다.
# signet 의 배포 부품이 root 로, 배포 폴더에서 실행한다. 저장소의 signet.config.toml [deploy] 에
# 적은 단계는 배포 부품이 검사한 뒤 맨 아래의 표시 줄 두 곳에 끼워 넣는다
# (자기 스택의 컨테이너 안에서만 도는 명령이다).
#
# 확인은 docker 에 맡긴다: `up --wait` 는 컨테이너가 실행되고, compose 나 Dockerfile 에
# healthcheck 가 있는 것은 healthy 가 될 때까지 기다린다. 헬스체크는 저장소가 정한다.
#
#   SIGNET_OPTIONAL      끝나도 되는 서비스(공백 구분). 대기 판정에서 뺀다.
#   SIGNET_WAIT_TIMEOUT  대기 한도(초)
#   SIGNET_PRIVATE_LOG   실패했을 때 컨테이너 로그를 쓸 파일(root 만 읽는다). 없으면 배포 기록에 싣는다.
#   SIGNET_COMPOSE_FILE  정책 검사를 통과한 설정(root 만 읽는다). compose 는 이것만 읽는다. 배포 폴더의
#                        compose 파일과 .env 는 검사 뒤에 바뀌었을 수 있어서 다시 읽지 않는다.
#   SIGNET_ENV_FILE      검사할 때 읽은 .env 의 사본(root 만 읽는다). compose 는 배포 폴더의 .env 대신 이것을 읽는다
#   SIGNET_PROJECT       검사한 설정의 프로젝트 이름. .env 의 COMPOSE_PROJECT_NAME 이 이것을 이기지 못하게 직접 넘긴다
#   SIGNET_PRUNE_FILTER  끝날 때 정리할 이미지(이 compose 프로젝트가 빌드한 이름 없는 것). 없으면 정리하지 않는다
#   SIGNET_PRUNE_LATER   있으면 끝날 때 이미지를 정리하지 않는다. 스택을 함께 배포하는 서버에서는 다른 스택이
#                        빌드하는 중일 수 있어서, 배포 부품이 모두 끝난 뒤에 한 번 정리한다.
set -euo pipefail
cd "$DEPLOY_DIR"
: "${SIGNET_COMPOSE_FILE:?검사한 compose 설정이 없음}"
[ -f "$SIGNET_COMPOSE_FILE" ] || { echo "검사한 compose 설정이 없음"; exit 1; }
: "${SIGNET_PROJECT:?검사한 compose 프로젝트 이름이 없음}"
[ -f "${SIGNET_ENV_FILE:-}" ] || { echo "검사한 .env 가 없음"; exit 1; }
# docker 는 정해 둔 환경 변수만 들려서 부른다. compose 파일은 환경 변수에 따라 내용이 달라질 수 있어서
# (${변수:+…}), 정책 검사 때와 지금이 한 글자도 다르지 않아야 한다. 목록은 배포 부품의 compose_env 와 같다.
# 이 스크립트가 받은 다른 변수(SIGNET_*, DEPLOY_DIR)와 bash 가 붙이는 것(PWD, SHLVL)은 넘어가지 않는다.
docker() {
  if [ "$1" = compose ]; then shift; set -- compose --env-file "$SIGNET_ENV_FILE" "$@"; fi
  env -i PATH="$PATH" HOME="$HOME" LANG="$LANG" COMPOSE_FILE="$SIGNET_COMPOSE_FILE" \
    COMPOSE_PROJECT_NAME="$SIGNET_PROJECT" COMPOSE_PATH_SEPARATOR=: \
    DOCKER_CLI_HINTS="$DOCKER_CLI_HINTS" BUILDKIT_PROGRESS="$BUILDKIT_PROGRESS" COMPOSE_ANSI="$COMPOSE_ANSI" \
    docker "$@"
}
# 끝날 때 이름 없는 이미지를 정리한다. 실패했을 때는 단계로 알리지 않는다(실패한 단계 이름이 가려진다).
trap 'rc=$?; if [ -z "${SIGNET_PRUNE_LATER:-}" ] && [ -n "${SIGNET_PRUNE_FILTER:-}" ]; then [ "$rc" -eq 0 ] && echo "::step:: 이미지 정리"; docker image prune -f --filter "$SIGNET_PRUNE_FILTER" || true; fi' EXIT
step() { echo "::step:: $1"; shift; ( set -euo pipefail; "$@" ); }
WAIT="${SIGNET_WAIT_TIMEOUT:-180}"

check_compose() {
  local found=""
  for f in compose.yaml compose.yml docker-compose.yaml docker-compose.yml; do
    [ -f "$f" ] && found="$f" && break
  done
  [ -n "$found" ] || { echo "compose 파일 없음"; exit 1; }
  echo "── 서비스"
  docker compose config --services
}

recreate_stale() {
  # 정의가 그대로면 compose 가 새로 빌드한 이미지를 두고 옛 컨테이너를 그대로 둘 때가 있다.
  # 컨테이너가 물고 있는 이미지와 지금 그 이름의 이미지가 다르면 그 서비스만 다시 만든다.
  local stale=() svc cid name have want
  for svc in $(docker compose config --services); do
    cid=$(docker compose ps -q "$svc" 2>/dev/null | head -1)
    [ -n "$cid" ] || continue
    name=$(docker inspect -f '{{.Config.Image}}' "$cid" 2>/dev/null) || continue
    have=$(docker inspect -f '{{.Image}}' "$cid" 2>/dev/null) || continue
    want=$(docker image inspect -f '{{.Id}}' "$name" 2>/dev/null) || continue
    [ "$want" = "$have" ] || stale+=("$svc")
  done
  if [ "${#stale[@]}" -gt 0 ]; then
    echo "옛 이미지로 남은 컨테이너 다시 만들기: ${stale[*]}"
    docker compose up -d --no-deps --force-recreate "${stale[@]}"
  fi
}

start() {
  local targets=()
  docker compose up -d
  recreate_stale
  if [ -n "${SIGNET_OPTIONAL:-}" ]; then
    while read -r s; do
      case " $SIGNET_OPTIONAL " in *" $s "*) echo "대기 제외: $s" ;; *) targets+=("$s") ;; esac
    done < <(docker compose config --services)
  fi
  if docker compose up -d --wait --wait-timeout "$WAIT" "${targets[@]}"; then
    docker compose ps --format '{{.Service}}: {{.Status}}'
    return 0
  fi
  echo "컨테이너가 준비되지 않음 (${WAIT}초)"
  docker compose ps -a --format '{{.Service}}: {{.Status}}'
  # 컨테이너 로그는 앱의 출력이라 무엇이 찍힐지 모른다. 서버가 따로 내보내라고 하지 않았으면
  # root 만 읽는 파일에 둔다(SIGNET_PRIVATE_LOG).
  if [ -n "${SIGNET_PRIVATE_LOG:-}" ]; then
    docker compose logs --tail 200 >> "$SIGNET_PRIVATE_LOG" 2>&1 || true
    echo "컨테이너 로그는 서버의 $SIGNET_PRIVATE_LOG 에 있음"
  else
    docker compose logs --tail 60
  fi
  exit 1
}

step "Compose 설정 확인" check_compose
step "이미지 빌드" docker compose build
#@BEFORE@
step "컨테이너 교체·확인" start
#@AFTER@
