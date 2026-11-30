#!/bin/bash
# Host adapter for auto-deploy.py. Receives one JIT configuration line on stdin.
set -euo pipefail

if (( $# != 6 )); then
  echo 'Usage: start-auto-runner.sh ACCOUNT DOCKER_SOCKET PINNED_IMAGE HOST_BROKER_SOCKET JOB_BROKER_SOCKET RUN_ID' >&2
  exit 2
fi
account=$1 docker_socket=$2 image=$3 host_socket=$4 job_socket=$5 run_id=$6
uid=$(/usr/bin/id -u "$account")
[[ $uid != 0 && $docker_socket == "/run/user/$uid/docker.sock" && -S $docker_socket && -S $host_socket &&
   $job_socket == /* && $host_socket == /* && $host_socket != *,* && $job_socket != *,* &&
   $image =~ ^[A-Za-z0-9./_-]+@sha256:[0-9a-f]{64}$ && $run_id =~ ^[1-9][0-9]*$ ]] || {
  echo 'Runner requires a dedicated rootless daemon, broker socket and pinned image' >&2
  exit 2
}
export DOCKER_CONFIG=/nonexistent
engine=(/usr/sbin/runuser -u "$account" -- /usr/bin/docker --host "unix://$docker_socket")
[[ $("${engine[@]}" info --format '{{json .SecurityOptions}}') == *'"name=rootless"'* ]] || {
  echo 'Runner Docker daemon is not rootless' >&2
  exit 2
}
IFS= read -r DEVFLOW_RUNNER_JIT
[[ $DEVFLOW_RUNNER_JIT =~ ^[A-Za-z0-9+/=_-]+$ && ${#DEVFLOW_RUNNER_JIT} -le 65536 ]] || {
  echo 'Invalid GitHub runner JIT configuration' >&2
  exit 2
}
export DEVFLOW_RUNNER_JIT
# Container uid 0 maps to the dedicated non-root host UID; the socket is the only host mount.
exec "${engine[@]}" run --detach --rm --pull never --name "devflow-auto-$run_id" \
  --user 0:0 --cap-drop ALL --security-opt no-new-privileges \
  --mount "type=bind,src=$host_socket,dst=$job_socket,readonly" \
  --env RUNNER_ALLOW_RUNASROOT=1 --env DEVFLOW_RUNNER_JIT \
  "$image" /bin/bash -ec 'jit=$DEVFLOW_RUNNER_JIT; unset DEVFLOW_RUNNER_JIT; exec ./run.sh --jitconfig "$jit"'
