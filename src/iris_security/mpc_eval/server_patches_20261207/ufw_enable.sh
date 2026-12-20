#!/bin/bash
# sudo bash ufw_enable.sh  -- default deny inbound; allow Tailnet, Tailscale UDP, SSH (2026-12-07).
# A dead-man timer disables ufw again after 240 s unless 'systemctl stop ufw-deadman-20261207.timer' runs first.
set -euo pipefail
[ "$(ufw status | head -1)" = "Status: inactive" ] || { echo "ufw already active - stop"; exit 1; }
iptables-save > /root/iptables_before_ufw_20261207.rules
ip6tables-save > /root/ip6tables_before_ufw_20261207.rules
systemd-run --quiet --on-active=240 --unit=ufw-deadman-20261207 /usr/sbin/ufw disable
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw allow in on tailscale0 comment 'tailnet: MPC API 18810/18811, MP-SPDZ 5000-5002, SSH' >/dev/null
ufw allow 41641/udp comment 'tailscale direct WireGuard' >/dev/null
ufw allow 22/tcp comment 'public SSH (key only) - close after console access is confirmed' >/dev/null
ufw logging low >/dev/null
ufw --force enable
ufw status verbose
