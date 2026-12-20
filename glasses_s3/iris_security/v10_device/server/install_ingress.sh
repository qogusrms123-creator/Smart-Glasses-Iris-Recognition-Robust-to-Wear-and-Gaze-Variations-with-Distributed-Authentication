#!/bin/bash
# sudo bash install_ingress.sh <role A|B|C> <stage dir>      (2026-12-07, 박민우)
# Stage dir holds: iris_ingress.py server.crt server.key device-ca.crt  (server.key is shredded after install)
# Installs the glasses mTLS ingress as a hardened systemd service listening on 127.0.0.1 only.
# Does NOT touch Tailscale Funnel (done separately, see INGRESS_KO.md).
# Undo:  systemctl disable --now iris-ingress && rm -r /etc/systemd/system/iris-ingress.service /opt/iris-ingress /etc/iris-ingress
set -euo pipefail
R=$1; S=$2
case "$R" in A|B|C) ;; *) echo "role must be A, B or C"; exit 1;; esac
for f in iris_ingress.py server.crt server.key device-ca.crt; do [ -s "$S/$f" ] || { echo "missing $S/$f"; exit 1; }; done
TS=$(tailscale ip -4 | head -1)
[[ "$TS" == 100.* ]] || { echo "no tailscale address"; exit 1; }
PY=$(command -v python3)
"$PY" -c 'import sys; assert sys.version_info >= (3, 11)' || { echo "python >= 3.11 needed"; exit 1; }

install -d -m 755 -o root -g root /opt/iris-ingress /etc/iris-ingress
install -m 644 -o root -g root "$S/iris_ingress.py" /opt/iris-ingress/iris_ingress.py
install -m 644 -o root -g root "$S/server.crt" /etc/iris-ingress/server.crt
install -m 644 -o root -g root "$S/device-ca.crt" /etc/iris-ingress/device-ca.crt
install -m 600 -o root -g root "$S/server.key" /etc/iris-ingress/server.key
shred -u "$S/server.key"
[ -e /etc/iris-ingress/revoked_serials ] || install -m 644 -o root -g root /dev/null /etc/iris-ingress/revoked_serials

LISTEN="{\"listen\":\"127.0.0.1:18443\",\"upstream\":\"$TS:18811\",\"kind\":\"party\"}"
[ "$R" = A ] && LISTEN="$LISTEN,{\"listen\":\"127.0.0.1:18444\",\"upstream\":\"$TS:18810\",\"kind\":\"coordinator\"}"
cat > /etc/iris-ingress/ingress.json <<EOF
{"server_cert":"server.crt","server_key":"server.key","device_ca":"device-ca.crt",
 "revoked_serials":"/etc/iris-ingress/revoked_serials","proxy_protocol":true,
 "listeners":[$LISTEN]}
EOF
chmod 644 /etc/iris-ingress/ingress.json

cat > /etc/systemd/system/iris-ingress.service <<EOF
# 2026-12-07 glasses mTLS ingress (Funnel TCP passthrough -> this proxy -> party/coordinator on $TS)
[Unit]
Description=IRIS glasses mTLS ingress
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
ExecStart=$PY -I /opt/iris-ingress/iris_ingress.py --config /etc/iris-ingress/ingress.json
DynamicUser=yes
LoadCredential=server.crt:/etc/iris-ingress/server.crt
LoadCredential=server.key:/etc/iris-ingress/server.key
LoadCredential=device-ca.crt:/etc/iris-ingress/device-ca.crt
Restart=on-failure
RestartSec=2
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
ProtectProc=invisible
ProcSubset=pid
RestrictSUIDSGID=yes
RestrictRealtime=yes
RestrictNamespaces=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
CapabilityBoundingSet=
AmbientCapabilities=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@privileged @resources
UMask=0077
IPAddressDeny=any
IPAddressAllow=localhost $TS/32
MemoryMax=256M
TasksMax=64
LimitNOFILE=4096

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now iris-ingress
sleep 2
systemctl is-active iris-ingress
ss -ltn | grep -E "127.0.0.1:1844[34] " || { echo "not listening"; exit 1; }
systemd-analyze security iris-ingress 2>/dev/null | tail -1
echo installed
