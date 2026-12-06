#!/usr/bin/env bash
# Bind squid and node exporter to the tailnet address once Tailscale is up.
set -euo pipefail
for _ in $(seq 1 60); do
  ip=$(tailscale ip -4 2>/dev/null || true)
  [ -n "$ip" ] && break
  sleep 5
done
if [ -z "${ip:-}" ]; then echo "tailscale never came up" >&2; exit 1; fi
sed "s/TAILNET_IP/${ip}/g" /etc/squid/squid.conf.tmpl > /etc/squid/squid.conf
squid -k parse
systemctl restart squid
echo "ARGS=--web.listen-address=${ip}:9100" > /etc/default/prometheus-node-exporter
systemctl restart prometheus-node-exporter
