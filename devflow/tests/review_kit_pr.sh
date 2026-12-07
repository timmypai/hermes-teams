#!/usr/bin/env bash
# Exercise the local approval/merge policy and configuration boundaries without gh, ssh or credentials.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
. "$root/review-kit-pr.sh"
H1=1111111111111111111111111111111111111111
H2=2222222222222222222222222222222222222222
plan_merge approved "APPROVED $H1" "$H1" owner/repo 7
# Count and compare the argv boundaries, not an approximation of a shell command.
expected_args=(pr merge 7 -R owner/repo --merge --match-head-commit "$H1")
[[ ${#merge_args[@]} == "${#expected_args[@]}" ]]
for i in "${!expected_args[@]}"; do [[ ${merge_args[i]} == "${expected_args[i]}" ]]; done
denied() {
  local expected=$1 rc=0; shift
  plan_merge "$@" || rc=$?
  [[ $rc == "$expected" && ${#merge_args[@]} == 0 ]] || { echo 'invalid merge decision' >&2; exit 1; }
}
denied 1 approved "APPROVED $H2" "$H1" owner/repo 7
denied 1 approved "" "$H1" owner/repo 7
denied 1 approved "APPROVED invalid" invalid owner/repo 7
denied 4 changes_requested "CHANGES_REQUESTED $H1" "$H1" owner/repo 7
denied 1 unknown "APPROVED $H1" "$H1" owner/repo 7

# No network executables on PATH even if validation regresses. The regular file below is not a key.
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
ln -s "$(command -v dirname)" "$t/dirname"
base=(VM=worker VM_KEY="$root/host/config.sh" HERMES_CONTAINER=controller HERMES_CONTAINER_USER=operator
  HERMES_RUNTIME_UID=2001 DEVFLOW_HERMES_DATA=/data DEVFLOW_ROOT=/data/kit DEVFLOW_HERMES_PY=/bin/python3)
invalid() {
  local message=$1 rc=0; shift
  env -i PATH="$t" "$@" >"$t/out" 2>&1 || rc=$?
  [[ $rc == 2 ]] && grep -Fq -- "$message" "$t/out" || { echo "wrong refusal (rc=$rc): expected $message" >&2; cat "$t/out"; exit 1; }
}
invalid usage /bin/bash "$root/review-kit-pr.sh" 7 extra
invalid usage /bin/bash "$root/review-kit-pr.sh" 0
invalid usage /bin/bash "$root/deploy-kit.sh" --typo
invalid usage /bin/bash "$root/deploy-kit.sh" --host --kit-only
invalid HERMES_CONTAINER /bin/bash "$root/deploy-kit.sh" --kit-only
invalid 'SSH hostname' "${base[@]}" 'VM=-option' /bin/bash "$root/deploy-kit.sh" --kit-only
invalid VM_KEY "${base[@]}" VM_KEY= /bin/bash "$root/deploy-kit.sh" --kit-only
invalid HERMES_RUNTIME_UID "${base[@]}" HERMES_RUNTIME_UID=0 /bin/bash "$root/deploy-kit.sh" --kit-only
invalid HERMES_CONTAINER "${base[@]}" 'HERMES_CONTAINER=bad;command' /bin/bash "$root/deploy-kit.sh" --kit-only
invalid HERMES_CONTAINER_USER "${base[@]}" HERMES_CONTAINER_USER=root /bin/bash "$root/deploy-kit.sh" --kit-only
invalid DEVFLOW_ROOT "${base[@]}" DEVFLOW_ROOT=/data/../kit /bin/bash "$root/deploy-kit.sh" --kit-only
invalid DEVFLOW_HERMES_PY "${base[@]}" DEVFLOW_HERMES_PY= /bin/bash "$root/deploy-kit.sh"
invalid HERMES_DATA_HOST "${base[@]}" /bin/bash "$root/deploy-kit.sh" --host
invalid KIT_REPO "${base[@]}" /bin/bash "$root/review-kit-pr.sh" 7
invalid KIT_REVIEWER "${base[@]}" KIT_REPO=owner/repo /bin/bash "$root/review-kit-pr.sh" 7
invalid KIT_REVIEWER_GH_DIR "${base[@]}" KIT_REPO=owner/repo KIT_REVIEWER=reviewer /bin/bash "$root/review-kit-pr.sh" 7
python3 "$here/lint_plan_rules.py"
python3 "$here/lint_isolation_policy.py"
echo 'local kit approval policy and configuration checks passed (no review, merge or deployment performed)'
