#!/usr/bin/env bash
# Render only. The operator reviews the resulting units before installing them on Oracle.
set -euo pipefail
. "$(dirname "$0")/config.sh"
[[ $# == 6 ]] || config_error 'usage: render-kit-broker-units.sh OUTPUT SERVICE_USER SOCKET_GROUP HELPER_DIR SITE_ENV DATA_PARENT'
output=$1 service_user=$2 socket_group=$3 helper_dir=$4 site_env=$5 data_parent=$6
require_path output
require_path helper_dir
require_path site_env
require_path data_parent
require_user service_user
[[ $socket_group =~ ^[a-z_][a-z0-9_-]*$ && $socket_group != root && $socket_group != "$service_user" ]] ||
  config_error 'socket group must be a separate non-root transport group'
[[ -d $output ]] || config_error 'create a clean output directory first'
# Do not replace preexisting files (including symlinks).
set -o noclobber
cat >"$output/devflow-kit-broker.socket" <<EOF
[Unit]
Description=DevFlow kit deployment broker (Oracle)

[Socket]
ListenStream=/run/devflow-kit-broker.sock
Accept=yes
SocketGroup=$socket_group
SocketMode=0660
MaxConnections=8
RemoveOnStop=yes

[Install]
WantedBy=sockets.target
EOF
cat >"$output/devflow-kit-broker@.service" <<EOF
[Unit]
Description=DevFlow kit deployment request %i

[Service]
Type=exec
User=$service_user
EnvironmentFile=$site_env
Environment=KIT_STATE_DIR=/var/lib/devflow-kit-broker
StateDirectory=devflow-kit-broker
StateDirectoryMode=0700
StandardInput=socket
StandardOutput=socket
StandardError=journal
ExecStart=/usr/bin/python3 -I $helper_dir/kit-broker.py
RuntimeMaxSec=120min
TimeoutStopSec=20min
KillMode=control-group
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=$data_parent
PrivateTmp=yes
EOF
