#!/usr/bin/env bash
# devflow host runner agent: register/refresh per-repo GitHub Actions runners.
# Triggered by devflow-runner-requests.path when the Hermes container drops a
# request file (written by `devflow runner request OWNER/REPO`). Runs as root.
# Everything under the Hermes data dir is controlled by the container (it can plant
# symlinks there), so root never touches it: requests are read and status is written
# as the data dir's owner; root only registers runners as $RUNNER_USER.
set -euo pipefail
. "$(dirname "$0")/config.sh"
. /etc/devflow/host.env   # Installed as root by setup-host.sh.
require_user RUNNER_USER
require_path HERMES_DATA_HOST
require_path RUNNER_TARBALL
[[ -n ${RUNNER_ROOT_REL-} && $RUNNER_ROOT_REL != /* ]] || config_error 'invalid relative kit directory'
kit_host="$HERMES_DATA_HOST/$RUNNER_ROOT_REL" require_path kit_host

# Enter the data directory first in case its parents are not traversable by the owner.
REQ=$RUNNER_ROOT_REL/runner/requests
STATUS=$RUNNER_ROOT_REL/runner/status
OWNER=$(stat -c %u:%g "$HERMES_DATA_HOST")
[[ ${OWNER%:*} != 0 ]] || { echo "refusing: $HERMES_DATA_HOST is owned by root" >&2; exit 1; }
uid=$(id -u "$RUNNER_USER")
[[ $uid != 0 && $uid != "${OWNER%:*}" ]] || config_error 'runner and data owner must be separate non-root accounts'
home=$(getent passwd "$RUNNER_USER" | cut -d: -f6)

# The data dir's parents are host-owned, so root may cd into it; everything below it is the
# container's and is only touched after dropping to its owner.
as_owner() {
  (cd "$HERMES_DATA_HOST" && setpriv --reuid="${OWNER%:*}" --regid="${OWNER#*:}" --clear-groups -- "$@")
}

as_user() {
  sudo -u "$RUNNER_USER" -H env XDG_RUNTIME_DIR="/run/user/$uid" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" "$@"
}

# One line per valid request: key repo token labels. Every request file is deleted
# before its token is used (one-time token), valid or not.
take_requests() {
  as_owner python3 - "$REQ" <<'PY'
import json, os, re, sys
d = sys.argv[1]
for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
    if not name.endswith(".json"):
        continue
    p, key = os.path.join(d, name), name[:-5]
    try:
        with open(p) as f:
            r = json.load(f)
        fields = [key, r["repo"], r["token"], r.get("labels") or "devflow"]
    except Exception:
        fields = None
    try:
        os.unlink(p)
    except OSError:
        continue
    if (fields and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*__[A-Za-z0-9_.-]+", key)
            and isinstance(fields[1], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", fields[1])
            and fields[1].split("/")[1] not in {".", ".."}
            and all(isinstance(x, str) and x and not x.startswith("-") and not re.search(r"[\s\x00-\x1f\x7f]", x)
                    for x in fields[2:])):
        print(*fields)
PY
}

write_status() { # key repo state message
  as_owner python3 - "$STATUS" "$@" <<'PY'
import json, os, sys, time
d, key, repo, state, msg = sys.argv[1:]
os.makedirs(d, exist_ok=True)
# Not tempfile.mkstemp: it makes the path absolute, and the owner cannot traverse the data dir's parents.
tmp = os.path.join(d, f".{key}.{os.getpid()}")
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
with os.fdopen(fd, "w") as f:
    json.dump({"repo": repo, "state": state, "message": msg[-600:], "at": int(time.time())}, f)
os.chmod(tmp, 0o644)
os.replace(tmp, os.path.join(d, key + ".json"))
PY
}

register() { # key repo token labels
  local key=$1 repo=$2 token=$3 labels=$4 dir="$home/runners/$1"
  as_user mkdir -p "$dir" || return 1
  if [[ ! -x "$dir/config.sh" ]]; then as_user tar -xzf "$RUNNER_TARBALL" -C "$dir" || return 1; fi
  if [[ -f "$dir/.runner" ]]; then
    as_user systemctl --user stop "devflow-runner@$key.service" || return 1
    as_user rm -f "$dir/.runner" "$dir/.credentials" "$dir/.credentials_rsaparams" || return 1
  fi
  as_user "$dir/config.sh" --unattended --replace --url "https://github.com/$repo" --token "$token" \
    --name "$(hostname)-$key" --labels "$labels" --work _work || return 1
  as_user systemctl --user enable --now "devflow-runner@$key.service"
}

requests=$(take_requests)
[[ -n $requests ]] || exit 0
while read -r key repo token labels; do
  if [[ "$repo" != "${key/__//}" ]]; then write_status "$key" "$repo" error "repo/key mismatch"; continue; fi
  if register "$key" "$repo" "$token" "$labels" >/dev/null 2>&1; then
    # Only GitHub's runners API can attest that the registered runner is online.
    write_status "$key" "$repo" registered "registered as $(hostname)-$key; service started"
  else
    write_status "$key" "$repo" error "runner registration or service activation failed"
  fi
done <<<"$requests"
