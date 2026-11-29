#!/usr/bin/env bash
# Shared validation for host entry points. Configuration is data, never shell code.
config_error() { printf '%s\n' "$*" >&2; exit 2; }

require_path() { # Canonical absolute path, safe in host.env and systemd directives.
  local value=${!1-}
  [[ $value =~ ^/([a-zA-Z0-9_.-]+/)*[a-zA-Z0-9_.-]+$ && /${value#/}/ != */../* && /${value#/}/ != */./* ]] ||
    config_error "$1 must be a normalized absolute path (letters, digits, '.', '_' and '-')"
}

require_user() {
  local value=${!1-}
  [[ $value =~ ^[a-z_][a-z0-9_-]*$ && $value != root ]] || config_error "$1 must name a non-root user"
}

require_hostname() {
  [[ $1 =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ || $1 =~ ^[0-9A-Fa-f:]+:[0-9A-Fa-f:]+$ ]] || config_error 'invalid SSH hostname or address'
}

require_runtime_uid() {
  [[ ${HERMES_RUNTIME_UID-} =~ ^[1-9][0-9]{0,9}$ ]] && (( HERMES_RUNTIME_UID < 4294967295 )) ||
    config_error 'set HERMES_RUNTIME_UID to a nonzero Docker owner UID'
}

require_controller() {
  [[ ${HERMES_CONTAINER-} =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] || config_error 'set HERMES_CONTAINER to a container name'
  require_runtime_uid
  require_user HERMES_CONTAINER_USER
  require_path DEVFLOW_ROOT
}

require_remote() {
  require_controller
  require_path DEVFLOW_HERMES_DATA
  [[ -n ${VM-} ]] || config_error 'set VM to [user@]hostname'
  if [[ $VM == *@* ]]; then
    [[ ${VM%@*} =~ ^[a-zA-Z_][a-zA-Z0-9_.-]*$ ]] || config_error 'invalid VM login'
  fi
  require_hostname "${VM##*@}"
  [[ ${VM_KEY-} == /* && -f $VM_KEY && -r $VM_KEY ]] || config_error 'set VM_KEY to an absolute readable identity file'
}

# OpenSSH transmits one shell command, not an argv. Quote each argument for the remote login shell.
remote_exec() {
  local cmd='cd / && exec' arg
  for arg; do cmd+=" '${arg//\'/\'\\\'\'}'"; done
  ssh -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -i "$VM_KEY" -- "$VM" "$cmd"
}

controller_docker() {
  remote_exec sudo -n -H -u "#$HERMES_RUNTIME_UID" -- /usr/bin/docker --host "unix:///run/user/$HERMES_RUNTIME_UID/docker.sock" "$@"
}

controller_exec() {
  controller_docker exec -i -u "$HERMES_CONTAINER_USER" "$@"
}
