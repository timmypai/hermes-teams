#!/usr/bin/env bash
# Copy the tracked kit into a configured controller. No target is inferred.
# Usage: deploy-kit.sh [--kit-only | --host]
# Required: VM, VM_KEY, HERMES_CONTAINER, HERMES_RUNTIME_UID, HERMES_CONTAINER_USER,
# DEVFLOW_ROOT, DEVFLOW_HERMES_DATA. Installation also needs DEVFLOW_HERMES_PY.
# --host additionally needs HERMES_DATA_HOST (host path of DEVFLOW_HERMES_DATA) and RUNNER_USER.
set -euo pipefail
cd "$(dirname "$0")"
. host/config.sh
(( $# <= 1 )) || config_error 'usage: deploy-kit.sh [--kit-only | --host]'
mode=install
if (( $# )); then
  case $1 in --kit-only|--host) mode=$1 ;; *) config_error 'usage: deploy-kit.sh [--kit-only | --host]' ;; esac
fi
require_remote
[[ $DEVFLOW_ROOT != "$DEVFLOW_HERMES_DATA" ]] || config_error 'DEVFLOW_ROOT must be a dedicated kit directory'
install_env=(-e "HERMES_HOME=$DEVFLOW_HERMES_DATA" -e "DEVFLOW_HERMES_DATA=$DEVFLOW_HERMES_DATA" -e "DEVFLOW_ROOT=$DEVFLOW_ROOT")
if [[ $mode != --kit-only ]]; then
  require_path DEVFLOW_HERMES_PY
  install_env+=(-e "DEVFLOW_HERMES_PY=$DEVFLOW_HERMES_PY")
  if [[ -v DEVFLOW_HERMES_BIN ]]; then require_path DEVFLOW_HERMES_BIN; install_env+=(-e "DEVFLOW_HERMES_BIN=$DEVFLOW_HERMES_BIN"); fi
  if [[ -v DEVFLOW_CODEX_BIN ]]; then require_path DEVFLOW_CODEX_BIN; install_env+=(-e "DEVFLOW_CODEX_BIN=$DEVFLOW_CODEX_BIN"); fi
fi
if [[ -v DEVFLOW_CONFIG ]]; then require_path DEVFLOW_CONFIG; install_env+=(-e "DEVFLOW_CONFIG=$DEVFLOW_CONFIG"); fi
if [[ $mode == --host ]]; then
  require_path HERMES_DATA_HOST
  require_user RUNNER_USER
  [[ $DEVFLOW_ROOT == "$DEVFLOW_HERMES_DATA/"* ]] || config_error '--host requires DEVFLOW_ROOT under DEVFLOW_HERMES_DATA'
  # Confirm the host path using the selected controller; never provision an inferred data tree.
  mount_path=$(controller_docker inspect --type container --format "{{range .Mounts}}{{if eq .Destination \"$DEVFLOW_HERMES_DATA\"}}{{.Source}}{{end}}{{end}}" "$HERMES_CONTAINER")
  [[ $mount_path == "$HERMES_DATA_HOST" ]] || config_error 'HERMES_DATA_HOST does not match the controller data mount'
fi

# Ship only tracked kit sources; runtime state, keys and operator configuration are not kit files.
exclude=(':(exclude)config.json' ':(exclude)state/**' ':(exclude)runner/**' ':(exclude)vendor/**' ':(exclude)roles/**' ':(exclude)diagnose/**')
if [[ ${DEVFLOW_CONFIG-} == "$DEVFLOW_ROOT/"* ]]; then exclude+=(":(exclude,literal)${DEVFLOW_CONFIG#"$DEVFLOW_ROOT"/}"); fi
git -C devflow ls-files -z -- . "${exclude[@]}" |
  tar -czf - -C devflow --null -T - |
  controller_exec "$HERMES_CONTAINER" sh -ec 'mkdir -p -- "$1"; exec tar -xzf - -C "$1"' sh "$DEVFLOW_ROOT"
echo 'kit copied'
[[ $mode != --kit-only ]] || exit 0

if [[ $mode == --host ]]; then
  tar -czf - host/config.sh host/setup-host.sh host/runner-host.sh |
    remote_exec sudo -n -- bash -ec '
      stage=$(mktemp -d)
      trap '\''rm -rf -- "$stage"'\'' EXIT
      tar -xzf - -C "$stage"
      RUNNER_USER=$3 HERMES_RUNTIME_UID=$4 bash "$stage/host/setup-host.sh" "$1" "$2"
    ' bash "$HERMES_DATA_HOST" "${DEVFLOW_ROOT#"$DEVFLOW_HERMES_DATA"/}" "$RUNNER_USER" "$HERMES_RUNTIME_UID"
fi
controller_exec "${install_env[@]}" -e DBUS_SESSION_BUS_ADDRESS=disabled: "$HERMES_CONTAINER" "$DEVFLOW_HERMES_PY" "$DEVFLOW_ROOT/install.py"
