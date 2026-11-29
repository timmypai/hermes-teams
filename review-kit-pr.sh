#!/usr/bin/env bash
# An independent reviewer may submit a review; approval triggers a merge attempt.
# Run only with explicit authorization to review and merge this PR under the target repository's policy.
# Approval and merge are bound to the head reviewed: a push during review is never merged on it.
#   ./review-kit-pr.sh <PR>
# Configuration: deploy-kit SSH/controller settings plus KIT_REPO, KIT_REVIEWER and KIT_REVIEWER_GH_DIR.
set -euo pipefail

# Produce the exact merge argv only for an authenticated approval of this commit.
plan_merge() { # verdict, GitHub review, reviewed SHA, repo, PR -> merge_args
  merge_args=()
  [[ $3 =~ ^[0-9a-f]{40}$ ]] || return 1
  case $1 in
    approved)
      [[ $2 == "APPROVED $3" ]] || return 1
      merge_args=(pr merge "$5" -R "$4" --merge --match-head-commit "$3") ;;
    changes_requested) return 4 ;;
    *) return 1 ;;
  esac
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  cd "$(dirname "$0")"
  . host/config.sh
  [[ $# == 1 && $1 =~ ^[1-9][0-9]*$ ]] || config_error 'usage: review-kit-pr.sh <positive PR number>'
  pr=$1
  require_remote
  [[ ${KIT_REPO-} =~ ^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+$ && ${KIT_REPO#*/} != . && ${KIT_REPO#*/} != .. ]] || config_error 'set KIT_REPO to owner/repo'
  [[ ${KIT_REVIEWER-} =~ ^[A-Za-z0-9][A-Za-z0-9-]*$ ]] || config_error 'set KIT_REVIEWER to the independent reviewer login'
  require_path KIT_REVIEWER_GH_DIR
  if [[ -v DEVFLOW_HERMES_BIN ]]; then require_path DEVFLOW_HERMES_BIN; fi
  review_env=(-e "HERMES_HOME=$DEVFLOW_HERMES_DATA/profiles/reviewer" -e "GH_CONFIG_DIR=$KIT_REVIEWER_GH_DIR"
    -e "DEVFLOW_HERMES_DATA=$DEVFLOW_HERMES_DATA" -e "DEVFLOW_ROOT=$DEVFLOW_ROOT" -e DBUS_SESSION_BUS_ADDRESS=disabled:)
  if [[ -v DEVFLOW_CONFIG ]]; then require_path DEVFLOW_CONFIG; review_env+=(-e "DEVFLOW_CONFIG=$DEVFLOW_CONFIG"); fi

  head=$(gh pr view "$pr" -R "$KIT_REPO" --json headRefOid -q .headRefOid)
  author=$(gh pr view "$pr" -R "$KIT_REPO" --json author -q .author.login)
  [[ $head =~ ^[0-9a-f]{40}$ && -n $author && ${author,,} != "${KIT_REVIEWER,,}" ]] || config_error 'review requires a pinned head and independent reviewer'
  echo "waiting for CI on $KIT_REPO#$pr ($head)"
  for ((i = 0; ; i++)); do
    (( i < 180 )) || { echo 'CI timed out: not sending to review' >&2; exit 1; }
    rc=0
    buckets=$(gh pr checks "$pr" -R "$KIT_REPO" --json bucket --jq '.[].bucket') || rc=$?
    [[ -n $buckets && ( $rc == 0 || $rc == 8 ) ]] || { echo 'cannot verify CI: not sending to review' >&2; exit 1; }
    if grep -qvxE 'pending|pass' <<<"$buckets"; then echo 'CI did not pass: not sending to review' >&2; exit 1; fi
    if ! grep -qx pending <<<"$buckets"; then (( rc == 0 )) || exit 1; break; fi
    sleep 20
  done
  [[ $(gh pr view "$pr" -R "$KIT_REPO" --json headRefOid -q .headRefOid) == "$head" ]] || { echo 'head moved during CI' >&2; exit 1; }
  login=$(controller_exec "${review_env[@]}" "$HERMES_CONTAINER" gh api user --jq .login </dev/null)
  [[ ${login,,} == "${KIT_REVIEWER,,}" ]] || config_error 'configured reviewer identity does not match the controller'
  prompt="Review kit PR #$pr of $KIT_REPO at head commit $head per devflow-review section 4 (kit PR). Scratch directory: /tmp/kit-review-$pr-$head."
  out=$(controller_exec -w /tmp "${review_env[@]}" "$HERMES_CONTAINER" timeout 3000 "${DEVFLOW_HERMES_BIN-hermes}" chat -Q --oneshot --yolo -s devflow-review -q "$prompt" </dev/null)
  verdict=${out##*$'\n'}
  review=$(gh api --paginate --slurp "repos/$KIT_REPO/pulls/$pr/reviews?per_page=100" --jq \
    "add | [.[] | select((.user.login | ascii_downcase) == \"${KIT_REVIEWER,,}\" and .state != \"COMMENTED\")] | last | (.state // \"\") + \" \" + (.commit_id // \"\")")
  if [[ $verdict != 'VERDICT: '* ]]; then echo 'missing final reviewer verdict' >&2; exit 1; fi
  plan_merge "${verdict#VERDICT: }" "$review" "$head" "$KIT_REPO" "$pr" || { rc=$?; echo "not merging: $verdict; GitHub review: $review" >&2; exit "$rc"; }
  gh "${merge_args[@]}" || { echo 'merge refused' >&2; exit 3; }
  echo "merged $head"
fi
