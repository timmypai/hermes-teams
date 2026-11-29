#!/usr/bin/env bash
# Real local Docker integration: deploy/readback, failed build, health, image provenance,
# saved release rollback, stale :live tag, legacy snapshots, multi-service cutover.
# Uses a stdlib Go HTTP service and FROM scratch; needs Docker Compose, Go, curl, Python and git.
set -euo pipefail
KIT=$(cd "$(dirname "$0")/.." && pwd)
PORT=${DEVFLOW_TEST_PORT:-$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')}
APP=kittest$$
W=$(mktemp -d)
endpoint=${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')}
[[ $endpoint == unix://* ]] || { echo 'requires a local Docker daemon' >&2; exit 2; }
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
cleanup() {  # 以 compose 專案標籤清除：compose down 需要 config.env 的變數，這裡不依賴它
  docker ps -aq --filter "label=com.docker.compose.project=devflow-$APP" | xargs -r docker rm -f >/dev/null 2>&1 || true
  docker network rm "devflow-${APP}_default" >/dev/null 2>&1 || true
  docker images "devflow/$APP" -q | sort -u | xargs -r docker rmi -f >/dev/null 2>&1 || true
  rm -rf "$W"
}
trap cleanup EXIT

cp -R "$KIT/templates/repo/." "$W/"
cd "$W"
cat >.devflow/config.env <<EOF
DEVFLOW_APP=$APP
DEVFLOW_SERVICE=app
DEVFLOW_PORT=$PORT
DEVFLOW_APP_PORT=8080
DEVFLOW_HEALTH_PATH=/health
DEVFLOW_DEPLOY=true
EOF
export DEVFLOW_HEALTH_TRIES=3 DEVFLOW_LIVE_DIR="$W/live"
image="devflow/$APP"
proof=.devflow/evidence/deployment.json
compose=(docker compose -p "devflow-$APP" -f deploy/compose.yml)
# Keep only the test source and release inputs in the build/git contexts.
printf '%s\n' '*' '!server' '!VERSION' '!STATUS' >.dockerignore
printf '%s\n' 'server' '*.log' '/live*' '/deploy/.env' '/.devflow/diagnostics/' '/.devflow/evidence/' >.gitignore
cat >app.go <<'EOF'
package main
import ("net/http"; "os"; "strconv"; "log"; "strings")
func main() {
  version, err := os.ReadFile("/VERSION"); if err != nil { log.Fatal(err) }
  data, err := os.ReadFile("/STATUS"); if err != nil { log.Fatal(err) }
  status, err := strconv.Atoi(strings.TrimSpace(string(data))); if err != nil { log.Fatal(err) }
  http.HandleFunc("/health", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(status) })
  http.HandleFunc("/version", func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write(version) })
  log.Fatal(http.ListenAndServe(":8080", nil))
}
EOF
GOOS=linux CGO_ENABLED=0 GOTOOLCHAIN=local GOPROXY=off go build -o server app.go
cat >.devflow/deploy-post.sh <<'EOF'
#!/usr/bin/env bash
printf '%s|%s\n' "$DEVFLOW_DEPLOY_PHASE" "$DEVFLOW_SOURCE_SHA" >.git/last-post
EOF
chmod +x .devflow/deploy-post.sh
git init -q && git config user.email t@t && git config user.name t
git config commit.gpgsign false
sed -i '/^    image: /a\    pull_policy: never' deploy/compose.yml

release() {  # version, health HTTP status, optional Dockerfile instruction
  printf '%s' "$1" >VERSION
  printf '%s' "$2" >STATUS
  printf 'FROM scratch\nCOPY server /app\nCOPY VERSION STATUS /\n%s\nCMD ["/app"]\n' "${3:-}" >Dockerfile
  git add . && git commit -qm "$1"
  GITHUB_SHA=$(git rev-parse HEAD); export GITHUB_SHA
}

assert_service() {  # served version and immutable image
  local cid
  cid=$(docker ps -q --filter "label=com.docker.compose.project=devflow-$APP" --filter label=com.docker.compose.service=app)
  [[ $(docker inspect --format '{{.Image}}' "$cid") == "$2" ]]
  [[ $(docker image inspect --format '{{.Id}}' "$image:live") == "$2" ]]
  [[ $(curl --noproxy '*' -fsS --max-time 5 "http://127.0.0.1:$PORT/version") == "$1" ]]
}

success() {
  bash .devflow/deploy.sh
  local cid img
  cid=$(docker ps --no-trunc -q --filter "label=com.docker.compose.project=devflow-$APP" --filter label=com.docker.compose.service=app)
  img=$(docker inspect --format '{{.Image}}' "$cid")
  assert_service "$1" "$img"
  python3 - "$proof" "$GITHUB_SHA" "$cid" "$img" "$PORT" <<'PY'
import json, os, sys
from pathlib import Path
p, sha, cid, img, port = sys.argv[1:]
d = json.loads(Path(p).read_text())
assert d['version'] == 1 and d['kind'] == 'deploy' and d['service'] == 'app', d
assert d['source_sha'] == d['identity']['head_sha'] == sha, d
assert (d['container_id'], d['image_id']) == (cid, img), d
assert (d['health'], d['health_status'], d['health_url']) == ('passed', 200, f'http://127.0.0.1:{port}/health'), d
for key, env in (('repo','GITHUB_REPOSITORY'), ('run_id','GITHUB_RUN_ID'), ('run_attempt','GITHUB_RUN_ATTEMPT'), ('workflow_ref','GITHUB_WORKFLOW_REF')):
    assert d['identity'][key] == os.environ.get(env,''), d
PY
  [[ ! -e .devflow/evidence/scenario-events.jsonl && ! -e .devflow/evidence/acceptance.json ]]
}

failure() {  # diagnostics label, previous served version and image
  rm -f .git/last-post
  local rc=0
  bash .devflow/deploy.sh >failure.log 2>&1 || rc=$?
  if [[ $rc != 1 || -e $proof || ! -d .devflow/diagnostics/$1 ]]; then cat failure.log >&2; exit 1; fi
  assert_service "$2" "$3"
  if [[ $1 == candidate ]]; then [[ -d .devflow/diagnostics/rollback ]]; fi
}

release v1 200; success v1
v1=$(<live/image)
release v2 200 'COPY nonexistent /bad'; failure build-failed v1 "$v1"
release v3 503; failure candidate v1 "$v1"

# An unrelated, healthy image must not count as a successful deployment.
sed -i 's/${DEVFLOW_SOURCE_SHA}/wrong-revision/' deploy/compose.yml
release wrong-revision 200; failure candidate v1 "$v1"
git show HEAD~1:deploy/compose.yml >deploy/compose.yml

# A bad compose command must rollback with the prior compose, not only the prior image.
sed -i '/^    restart: /a\    command: ["/missing"]' deploy/compose.yml
release v5 200; failure candidate v1 "$v1"
v5="$image:${GITHUB_SHA:0:12}"
sed -i 's|^    command: .*|    command: ["/app6"]|' deploy/compose.yml
release v6 200 'COPY server /app6'; success v6
v6=$(<live/image); v6_sha=$GITHUB_SHA
docker tag "$v5" "$image:live"
release stale-tag 503 'COPY server /app6'; failure candidate v6 "$v6"
[[ $(<.git/last-post) == "rollback|$v6_sha" ]]

# No partial snapshot or mutable tag can authorize replacing a healthy service.
rm live/source_sha
release missing-snapshot-sha 503 'COPY server /app6'
if bash .devflow/deploy.sh >failure.log 2>&1; then exit 1; fi
grep -q 'complete known release snapshot required' failure.log
[[ ! -e $proof ]]
assert_service v6 "$v6"
rm live
release no-snapshot 503 'COPY server /app6'
if bash .devflow/deploy.sh >failure.log 2>&1; then exit 1; fi
grep -q 'complete known release snapshot required' failure.log
[[ ! -e $proof ]]
assert_service v6 "$v6"
echo "deploy scenarios: real container readback and rollback assertions passed"
