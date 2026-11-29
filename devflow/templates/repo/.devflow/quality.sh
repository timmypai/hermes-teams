#!/usr/bin/env bash
# 必過：只執行本 repo 明訂的原生 lint。advisory 指標在獨立 workflow。
set -euo pipefail
cd "$(dirname "$0")/.."
unset DEVFLOW_LINT_CMD
. .devflow/config.env
if [[ ! ${DEVFLOW_LINT_CMD:-} =~ [^[:space:]] ]]; then
  echo "devflow: configure DEVFLOW_LINT_CMD in .devflow/config.env" >&2
  exit 2
fi
exec bash -euo pipefail -c "$DEVFLOW_LINT_CMD"
