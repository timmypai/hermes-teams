#!/usr/bin/env bash
# CI：用與部署相同的 deploy/compose.yml 起一份服務，等健康，把 verify.sh 需要的環境寫進 $GITHUB_ENV
# （本機沒有 GITHUB_ENV 時印到 stdout）。不沿用部署 URL；只有隔離容器啟動並回讀成功後才提供 URL。
# DEVFLOW_SERVICE 空 = 沒有服務（CLI / 函式庫）：不起 compose，health 記 none；有 Dockerfile 就 build 成
# $DEVFLOW_IMAGE 給 shell 情境 docker run。宣告了服務卻沒有 Dockerfile 直接失敗（不再靜默略過驗收）。
# 可覆寫（verify-base.sh 用，避免與 head 那份撞名、撞埠）：DEVFLOW_IMAGE、DEVFLOW_PROJECT、DEVFLOW_UP_PORT。
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . .devflow/config.env; set +a
DEVFLOW_SOURCE_SHA=$(git rev-parse --verify HEAD)
export DEVFLOW_SOURCE_SHA
export DEVFLOW_IMAGE="${DEVFLOW_IMAGE:-devflow-ci/${DEVFLOW_APP}:${DEVFLOW_SOURCE_SHA}}"
project=${DEVFLOW_PROJECT:-ci-${DEVFLOW_APP}}
[[ $project != "devflow-${DEVFLOW_APP}" ]] || { echo "refusing to start acceptance against the deployment project" >&2; exit 2; }
port=${DEVFLOW_UP_PORT:-0}
out=${GITHUB_ENV:-/dev/stdout}

if [[ -z ${DEVFLOW_SERVICE:-} ]]; then
  if [[ ! -f Dockerfile ]]; then
    printf '%s\n' DEVFLOW_IMAGE= DEVFLOW_BASE_URL= DEVFLOW_NET= DEVFLOW_INNER_URL= >>"$out"
    echo "devflow: DEVFLOW_SERVICE 空、沒有 Dockerfile：不起服務，只跑 shell 情境" >&2
    exit 0
  fi
  printf '%s\n' "DEVFLOW_IMAGE=${DEVFLOW_IMAGE}" DEVFLOW_BASE_URL= DEVFLOW_NET= DEVFLOW_INNER_URL= >>"$out"
  docker build -t "$DEVFLOW_IMAGE" . >&2
  echo "devflow: DEVFLOW_SERVICE 空：不起服務；shell 情境可用 ${DEVFLOW_IMAGE}" >&2
  exit 0
fi

: "${DEVFLOW_APP_PORT:?declare the container port}" "${DEVFLOW_HEALTH_PATH:?declare the HTTP health endpoint}"
[[ $DEVFLOW_HEALTH_PATH == /* ]] || { echo "health path must begin with /" >&2; exit 2; }
if [[ ! -f Dockerfile ]]; then
  echo "::error::devflow: config.env 宣告了服務 DEVFLOW_SERVICE=${DEVFLOW_SERVICE}，但 repo 根目錄沒有 Dockerfile；沒有服務的 repo 請設 DEVFLOW_SERVICE=" >&2
  exit 1
fi
export DEVFLOW_PORT=$port
compose=(docker compose -p "$project" -f deploy/compose.yml)
touch deploy/.env
"${compose[@]}" up -d --build >&2
cid=$("${compose[@]}" ps --status running -q "$DEVFLOW_SERVICE")
[[ -n $cid && $cid != *$'\n'* ]] || { echo "expected one running acceptance service" >&2; exit 1; }
image_id=$(docker inspect --type container --format '{{.Image}}' "$cid")
built_image=$(docker image inspect "$DEVFLOW_IMAGE" --format '{{.Id}}')
revision=$(docker image inspect "$image_id" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')
[[ $image_id == "$built_image" && $revision == "$DEVFLOW_SOURCE_SHA" ]] ||
  { echo "isolated service does not run the checkout image/revision" >&2; exit 1; }
bound=$("${compose[@]}" port "$DEVFLOW_SERVICE" "$DEVFLOW_APP_PORT")
[[ $bound =~ ^127\.0\.0\.1:[0-9]+$ ]] || { echo "expected one loopback service binding, got '$bound'" >&2; exit 1; }
url="http://$bound"
for ((i=1; i<=60; i++)); do
  if status=$(curl --noproxy '*' -sS -o /dev/null --max-time 5 -w '%{http_code}' "$url$DEVFLOW_HEALTH_PATH") && [[ $status =~ ^2[0-9][0-9]$ ]]; then
    {
      echo "DEVFLOW_IMAGE=$DEVFLOW_IMAGE"
      echo "DEVFLOW_BASE_URL=$url"
      echo "DEVFLOW_NET=${project}_default"
      # 容器名避免 Chromium 將服務名（例如 app）視為啟用 HSTS 的公開 TLD。
      echo "DEVFLOW_INNER_URL=http://${project}-${DEVFLOW_SERVICE}-1:${DEVFLOW_APP_PORT}"
    } >>"$out"
    exit 0
  fi
  sleep 2
done
"${compose[@]}" logs --tail 80 >&2
echo "::error::devflow: ${DEVFLOW_SERVICE} failed its health check at $url$DEVFLOW_HEALTH_PATH" >&2
exit 1
