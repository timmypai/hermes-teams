#!/usr/bin/env bash
# Prepare a disposable CI image; neither pull a mutable tag nor publish the result.
set -euo pipefail
image=${DEVFLOW_KIT_TEST_IMAGE:-}
python=${DEVFLOW_KIT_TEST_PYTHON:-}
if [[ ! $image =~ ^[[:alnum:]][[:alnum:]./_:-]*@sha256:[a-f0-9]{64}$ || ! $python =~ ^/[[:alnum:]/_.-]+$ ]]; then
  echo 'Not run: configure DEVFLOW_KIT_TEST_IMAGE by digest and DEVFLOW_KIT_TEST_PYTHON as an absolute SDK interpreter path.' >&2
  exit 1
fi
context=$(mktemp -d)
trap 'rm -rf -- "$context"' EXIT
chmod 0755 "$context"
python3 -m pip install --disable-pip-version-check --only-binary=:all: --require-hashes --no-compile \
  --target "$context/test-tools" -r "$(dirname "$0")/requirements-kit.txt" >&2
# pytest's platform-independent wheels are fetched by the runner before building.
# The build and test containers need no network, repo secrets or production mounts.
docker pull "$image" >&2
cat >"$context/Dockerfile" <<'DOCKERFILE'
ARG SDK_IMAGE
FROM ${SDK_IMAGE}
USER 0
COPY test-tools /opt/devflow-test-tools
ARG SDK_PYTHON
RUN ["/bin/bash", "-euc", "site=$(\"$SDK_PYTHON\" -c 'import sysconfig; print(sysconfig.get_path(\"purelib\"))'); printf '%s\\n' /opt/devflow-test-tools >\"$site/devflow-ci.pth\""]
DOCKERFILE
id=$(docker build --network none --quiet --build-arg "SDK_IMAGE=$image" --build-arg "SDK_PYTHON=$python" "$context")
[[ $id =~ ^sha256:[a-f0-9]{64}$ ]]
docker run --rm --pull=never --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --user 65534:65534 --tmpfs /tmp:rw,nosuid,nodev,mode=1777 --env HOME=/tmp --env HERMES_HOME=/tmp \
  --entrypoint /bin/bash "$id" -euc '
  command -v git >&2
  python3 -m pytest --version >&2
  "$1" -c "from hermes_cli import kanban_db as db, kanban_db_connect as connection; assert callable(db.write_txn) and callable(db._append_event) and callable(connection.connect)"
  ' devflow "$python"
printf '%s\n' "$id"
