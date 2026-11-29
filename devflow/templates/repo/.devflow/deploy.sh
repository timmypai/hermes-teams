#!/usr/bin/env bash
# 在目標 runner 建置、啟動 compose 服務，回讀運行中容器、實際映像版本與健康端點。
# 不執行產品驗收情境。啟動或後驗證失敗時先採證到 .devflow/diagnostics/ 再回滾；
# 只有成功才寫 .devflow/evidence/deployment.json，供 workflow 上傳。
# release = 部署成功的確切映像 ID + 當時的 deploy/compose.yml、deploy/.env、.devflow/config.env。
# 每個 release 寫成 $DEVFLOW_LIVE_DIR.d/<sha>-<時間>（0700），寫完才把 $DEVFLOW_LIVE_DIR 這個 symlink
# 原子換過去（預設 runner 使用者的 ~/.devflow-live/<app>）；回滾只讀這一份，不看 :live tag，所以不會
# 新版 compose 配舊映像。只換回映像不夠：新版改壞的 compose（command、port、env）會讓舊映像也起不來。
# 回滾不使用可變 tag。資料（volume、migration）不在 release 內，不會回復。
set -euo pipefail
cd "$(dirname "$0")/.."

proof=.devflow/evidence/deployment.json
rm -f "$proof"
rm -rf .devflow/diagnostics
set -a; . .devflow/config.env; set +a
_deploy_flag="${DEVFLOW_DEPLOY:-false}"
_deploy_flag="${_deploy_flag#"${_deploy_flag%%[![:space:]]*}"}"
_deploy_flag="${_deploy_flag%"${_deploy_flag##*[![:space:]]}"}"
case "${_deploy_flag,,}" in
  false|0|no|off)
    echo "DEVFLOW_DEPLOY=${_deploy_flag}; not deployed" >&2; exit 1 ;;
  true|1|yes|on) ;;
  *) echo "::error::invalid DEVFLOW_DEPLOY: $_deploy_flag" >&2; exit 1 ;;
esac

: "${DEVFLOW_APP:?}" "${DEVFLOW_SERVICE:?}" "${DEVFLOW_PORT:?}" "${DEVFLOW_APP_PORT:?}" "${DEVFLOW_HEALTH_PATH:?}"
[[ $DEVFLOW_HEALTH_PATH == /* ]] || { echo "::error::health path must begin with /" >&2; exit 1; }
SHA=$(git rev-parse --verify HEAD)
if [[ -v GITHUB_SHA && $GITHUB_SHA != "$SHA" ]]; then
  echo "::error::checkout HEAD differs from GITHUB_SHA; not deploying" >&2; exit 1
fi
REPO_IMAGE="devflow/${DEVFLOW_APP}"
export DEVFLOW_IMAGE="${REPO_IMAGE}:${SHA:0:12}"
export DEVFLOW_SOURCE_SHA="$SHA"
export DEVFLOW_RELEASE_DIR="$PWD"
PROJECT="devflow-${DEVFLOW_APP}"
COMPOSE=(docker compose -p "$PROJECT" -f deploy/compose.yml)
LIVE="${DEVFLOW_LIVE_DIR:-$HOME/.devflow-live/$DEVFLOW_APP}"
if [[ -n "${DEVFLOW_LOCK_FILE:-}" ]]; then
  (umask 077; mkdir -p "$(dirname "$DEVFLOW_LOCK_FILE")"; touch "$DEVFLOW_LOCK_FILE")
  exec 9>"$DEVFLOW_LOCK_FILE"
  flock 9
fi
touch deploy/.env   # 由 workflow 從 DEVFLOW_APP_ENV secret 寫入；沒有就空檔
SINCE=$(date -u +%Y-%m-%dT%H:%M:%SZ)   # 診斷只收這次部署開始之後的 log

capture() { bash .devflow/capture.sh "$PROJECT" "$1" "$SINCE"; }

# 只接受實際 HTTP 2xx，不把重新導向、沒有 health endpoint 或任一 sidecar 正在跑算成健康。
healthy() {
  local tries="${DEVFLOW_HEALTH_TRIES:-60}" i
  for ((i = 1; i <= tries; i++)); do
    if health_probe; then return 0; fi
    if ((i < tries)); then sleep 2; fi
  done
  return 1
}

health_probe() {
  [[ ${DEVFLOW_HEALTH_PATH:-} == /* ]] || return 1
  HEALTH_URL="http://127.0.0.1:${DEVFLOW_PORT}${DEVFLOW_HEALTH_PATH}"
  HEALTH_STATUS=$(curl --noproxy '*' -sS --max-time 5 -o /dev/null -w '%{http_code}' "$HEALTH_URL") &&
    [[ $HEALTH_STATUS =~ ^2[0-9][0-9]$ ]]
}

read_target() {
  local cid properties running binding
  cid=$("${COMPOSE[@]}" ps --status running -q "$DEVFLOW_SERVICE") || return 1
  [[ -n $cid && $cid != *$'\n'* ]] || return 1
  properties=$(docker inspect --type container --format '{{.Id}} {{.Image}} {{.State.Running}}' "$cid") || return 1
  read -r CONTAINER_ID IMAGE_ID running <<<"$properties"
  [[ $running == true && $CONTAINER_ID =~ ^[0-9a-f]{64}$ &&
     $IMAGE_ID =~ ^sha256:[0-9a-f]{64}$ && $IMAGE_ID == "$BUILT_IMAGE" ]] || return 1
  SOURCE_SHA=$(docker image inspect "$IMAGE_ID" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}') || return 1
  [[ $SOURCE_SHA == "$SHA" ]] || return 1
  binding=$(docker port "$CONTAINER_ID" "$DEVFLOW_APP_PORT/tcp") || return 1
  [[ $binding == "127.0.0.1:$DEVFLOW_PORT" ]] || return 1
  health_probe
}

write_proof() {
  mkdir -p "$(dirname "$proof")"
  python3 - "$proof" "$DEVFLOW_SERVICE" "$CONTAINER_ID" "$IMAGE_ID" "$SOURCE_SHA" "$HEALTH_URL" "$HEALTH_STATUS" <<'PY'
import json
import os
import sys
from pathlib import Path

path, service, container_id, image_id, revision, url, status = sys.argv[1:]
identity = {key: os.environ.get(env, "") for key, env in (
    ("repo", "GITHUB_REPOSITORY"), ("run_id", "GITHUB_RUN_ID"),
    ("run_attempt", "GITHUB_RUN_ATTEMPT"), ("workflow_ref", "GITHUB_WORKFLOW_REF"))}
identity["head_sha"] = revision
data = {"version": 1, "kind": "deploy", "identity": identity, "service": service,
        "container_id": container_id, "image_id": image_id, "source_sha": revision,
        "health": "passed", "health_url": url, "health_status": int(status)}
Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
}

# 失敗：先採證（回滾會重建容器，候選版本的 log 就不在了），印出遮罩後的 log 尾端，再回滾。
fail() {
  echo "::error::devflow: ${DEVFLOW_APP} ${SHA:0:12} $1" >&2
  capture candidate || true   # 採證失敗也要回滾
  local f
  for f in .devflow/diagnostics/candidate/logs/*.log; do
    [[ -f $f ]] || continue
    echo "--- ${f##*/}（最後 80 行，已遮罩）" >&2
    tail -n 80 "$f" >&2
  done
  local img=""
  if [[ -f $LIVE/image ]]; then img=$(<"$LIVE/image"); fi
  if [[ -n $img ]] && docker image inspect "$img" >/dev/null 2>&1; then
    echo "devflow: rolling back to release $(basename "$(readlink "$LIVE")") (image ${img#sha256:})" >&2
    local rb_sha
    rb_sha=$(<"$LIVE/source_sha")
    if rollback_release "$img" "$rb_sha" && healthy_release; then
      echo "devflow: rollback healthy" >&2
      if [[ -x .devflow/deploy-post.sh ]]; then
        DEVFLOW_DEPLOY_PHASE=rollback DEVFLOW_SOURCE_SHA="$rb_sha" bash .devflow/deploy-post.sh || true
      fi
    else
      echo "::error::devflow: rollback also unhealthy" >&2
    fi
    capture rollback || true
  else
    echo "::error::devflow: no verified release snapshot to roll back to" >&2
  fi
  exit 1
}

# 上一個成功的 release：它的映像 ID（重新標成 :live）配它的 compose、.env、config.env 與 source_sha。
rollback_release() {
  local prev_sha="$2"
  docker tag "$1" "${REPO_IMAGE}:live" || return 1
  cp "$LIVE/.env" deploy/.env || return 1
  (set -a; . "$LIVE/config.env"; set +a
    DEVFLOW_IMAGE="$1" DEVFLOW_RELEASE_DIR="$LIVE" \
      DEVFLOW_SOURCE_SHA="$prev_sha" \
      docker compose -p "$PROJECT" -f "$LIVE/compose.yml" --project-directory deploy \
      up -d --no-build --pull never --remove-orphans)
}

# 用那個 release 的 config.env（埠、健康路徑）檢查。
healthy_release() {
  (set -a; . "$LIVE/config.env"; set +a
    COMPOSE=(docker compose -p "$PROJECT" -f "$LIVE/compose.yml" --project-directory deploy); healthy)
}

# 發布成功的 release：整組寫進新目錄，再用 rename 一步把 $LIVE 指過去；中斷時 $LIVE 仍指向完整的舊 release。
save_release() {
  local dir rel
  local -a _rel_files=()
  dir="$LIVE.d/${SHA:0:12}-$(date -u +%Y%m%dT%H%M%SZ)-$$"
  mkdir -p "$LIVE.d"
  (umask 077; mkdir "$dir")
  cp deploy/compose.yml deploy/.env .devflow/config.env "$dir/"
  if [[ -n "${DEVFLOW_RELEASE_FILES:-}" ]]; then
    IFS=',' read -r -a _rel_files <<<"$DEVFLOW_RELEASE_FILES"
    for rel in "${_rel_files[@]}"; do
      rel="${rel#"${rel%%[![:space:]]*}"}"
      rel="${rel%"${rel##*[![:space:]]}"}"
      [[ -n "$rel" && -f "$rel" ]] || continue
      mkdir -p "$dir/$(dirname "$rel")"
      cp "$rel" "$dir/$rel"
    done
  fi
  echo "$IMAGE_ID" >"$dir/image"
  echo "$SOURCE_SHA" >"$dir/source_sha"
  ln -sfn "$dir" "$LIVE.new"
  mv -Tf "$LIVE.new" "$LIVE"
  find "$LIVE.d" -mindepth 1 -maxdepth 1 ! -path "$dir" -exec rm -rf {} +
}

echo "::group::build ${DEVFLOW_IMAGE}"
build_ok=true
if [[ -x .devflow/deploy-build.sh ]]; then
  bash .devflow/deploy-build.sh || build_ok=false
else
  "${COMPOSE[@]}" build --pull || build_ok=false
fi
if ! $build_ok; then
  echo "::endgroup::"
  # build 不動到執行中的容器，不需回滾；仍記下目前（舊版）狀態。
  echo "::error::devflow: ${DEVFLOW_APP} ${SHA:0:12} build failed; running version unchanged" >&2
  capture build-failed
  exit 1
fi
echo "::endgroup::"
BUILT_IMAGE=$(docker image inspect "$DEVFLOW_IMAGE" --format '{{.Id}}')

# 不用現行映像或 :live 推測 rollback 的 Compose、env 或 SHA。
running=$("${COMPOSE[@]}" ps --status running -q "$DEVFLOW_SERVICE")
if [[ -e $LIVE || -L $LIVE || -n $running ]]; then
  [[ -L $LIVE && -f $LIVE/image && -f $LIVE/source_sha && -f $LIVE/compose.yml &&
     -f $LIVE/.env && -f $LIVE/config.env ]] || {
    echo "::error::devflow: complete known release snapshot required before replacing an existing service" >&2
    exit 1
  }
  prior_image=$(<"$LIVE/image")
  prior_sha=$(<"$LIVE/source_sha")
  [[ $prior_image =~ ^sha256:[0-9a-f]{64}$ && $prior_sha =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ &&
     $(docker image inspect "$prior_image" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}') == "$prior_sha" ]] || {
    echo "::error::devflow: known release image/revision mismatch" >&2
    exit 1
  }
fi

echo "::group::up"
up_ok=true
"${COMPOSE[@]}" up -d --remove-orphans || up_ok=false
echo "::endgroup::"
$up_ok || fail "up failed"
healthy || fail "failed health check"
read_target || fail "deployed container, immutable image, revision or health does not match candidate"
if [[ -x .devflow/deploy-post.sh ]]; then
  DEVFLOW_DEPLOY_PHASE=deploy bash .devflow/deploy-post.sh || fail "post-deploy hook failed"
fi
read_target || fail "deployed container, immutable image, revision or health does not match candidate"
docker tag "$IMAGE_ID" "${REPO_IMAGE}:live"
save_release
write_proof
echo "devflow: ${DEVFLOW_APP} ${SOURCE_SHA} image=${IMAGE_ID} health=${HEALTH_STATUS}"
# 保留 live 與最近 3 個版本
docker images "${REPO_IMAGE}" --format '{{.Tag}}' | grep -vx live | tail -n +4 \
  | xargs -r -I{} docker rmi "${REPO_IMAGE}:{}" >/dev/null 2>&1 || true
