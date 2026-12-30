#!/bin/bash
# Give the Mac the look-only sign-in it uses to check that the Azure account stays empty (B349).
# It asks for your Mac password first. The secret stays on this Mac.
set -eu
cd /opt/agent-platform/lib
exec sudo -u platform /opt/agent-platform/venv/bin/python -E -s -m agent_platform.host.azure_watch setup \
  --file /Users/platform/data/azure/watch.json
