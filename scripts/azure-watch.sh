#!/bin/bash
# Give the Mac the look-only sign-in it uses to check that the Azure account stays empty (B370).
# It asks for your Mac password first, then for the sign-in once. The secret stays on this Mac.
#   ./scripts/azure-watch.sh            --again to type a new sign-in over the kept one
set -eu
[[ $# -eq 0 || ( $# -eq 1 && "$1" == --again ) ]] || { echo 'usage: scripts/azure-watch.sh [--again]' >&2; exit 2; }
cd /opt/agent-platform/lib
exec sudo -u platform /opt/agent-platform/venv/bin/python -E -s -m agent_platform.host.azure_watch setup \
  --file /Users/platform/data/azure/watch.json "$@"
