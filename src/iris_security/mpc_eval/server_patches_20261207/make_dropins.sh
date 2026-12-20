#!/bin/bash
# usage: sudo bash make_dropins.sh <user> <role A|B|C>   -- writes hardening drop-ins (2026-12-07), does not reload
set -euo pipefail
U=$1; R=$2; r=$(echo "$R" | tr ABC abc); H=/home/$U
common() {
cat <<EOF
# 2026-12-07 security hardening (박민우). Remove this file + daemon-reload + restart to undo.
[Service]
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=read-only
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
ProtectProc=invisible
RestrictSUIDSGID=yes
RestrictRealtime=yes
RestrictNamespaces=yes
LockPersonality=yes
CapabilityBoundingSet=
AmbientCapabilities=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK
SystemCallArchitectures=native
SystemCallFilter=@system-service
UMask=0077
InaccessiblePaths=-$H/.ssh -$H/.bash_history -$H/.config
EOF
}
D=/etc/systemd/system/iris4-party-$r.service.d
mkdir -p "$D"
{ common
cat <<EOF
ReadWritePaths=$H/iris-secure-data/$R $H/MP-SPDZ/Player-Data
InaccessiblePaths=-$H/MP-SPDZ/iris-secure-v10/secrets -$H/.board_backup
# start only once this node's Tailscale address exists (C failed for 6 s after a reboot)
ExecStartPre=/bin/sh -c 'for i in \$\$(seq 1 90); do ip -4 -o addr show dev tailscale0 2>/dev/null | grep -q " inet 100" && exit 0; sleep 1; done; exit 1'
EOF
} > "$D/10-hardening.conf"
if [ "$R" = A ]; then
  D=/etc/systemd/system/iris4-coordinator.service.d
  mkdir -p "$D"
  { common
  cat <<EOF
ReadWritePaths=
InaccessiblePaths=-$H/iris-secure-data -$H/MP-SPDZ/Player-Data
ExecStartPre=/bin/sh -c 'for i in \$\$(seq 1 90); do ip -4 -o addr show dev tailscale0 2>/dev/null | grep -q " inet 100" && exit 0; sleep 1; done; exit 1'
EOF
  } > "$D/10-hardening.conf"
fi
chmod 644 /etc/systemd/system/iris4-*.service.d/10-hardening.conf
systemd-analyze verify /etc/systemd/system/iris4-*.service 2>&1 | grep -v "^$" || true
echo written
