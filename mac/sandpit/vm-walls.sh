#!/bin/sh
# Runs as root inside the sandpit's virtual machine (B419), fed in by scripts/sandpit.sh.
#
#   seal     refuse every new connection that would leave the machine: to the internet, to your
#            network, and to the Mac itself. Replies to the Mac's own connections still go back.
#   unseal   take those rules away, so that the sandpit's images can be downloaded
#
# The rules don't survive a restart of the machine, so sandpit.sh puts them back at every start.
set -eu
mark=sandpit-wall

unseal() {
  for tool in iptables ip6tables; do
    for chain in OUTPUT DOCKER-USER; do
      while n=$($tool -L "$chain" --line-numbers -n 2>/dev/null | awk -v m="$mark" 'index($0, m) {print $1; exit}'); [ -n "$n" ]; do
        $tool -D "$chain" "$n"
      done
    done
  done
}

seal() {
  unseal
  ways=$({ ip -4 route show default; ip -6 route show default; } |
    awk '{for (i = 1; i < NF; i++) if ($i == "dev") print $(i + 1)}' | sort -u)
  [ -n "$ways" ] || { echo "no way out was found to close" >&2; exit 1; }
  for dev in $ways; do
    iptables -I OUTPUT -o "$dev" -m conntrack --ctstate NEW -m comment --comment "$mark" -j DROP
    iptables -I DOCKER-USER -o "$dev" -m conntrack --ctstate NEW -m comment --comment "$mark" -j DROP
    ip6tables -I OUTPUT -o "$dev" -m conntrack --ctstate NEW -m comment --comment "$mark" -j DROP
    if ip6tables -L DOCKER-USER -n >/dev/null 2>&1; then
      ip6tables -I DOCKER-USER -o "$dev" -m conntrack --ctstate NEW -m comment --comment "$mark" -j DROP
    fi
  done
}

case "${1:-}" in
  seal) seal ;;
  unseal) unseal ;;
  *) echo "seal or unseal" >&2; exit 2 ;;
esac
