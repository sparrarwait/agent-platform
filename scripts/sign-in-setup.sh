#!/bin/bash
# Set the password for the one sign-in (B365). Run it on the Mac after the install that brings the
# sign-in, then run the install again. It asks for your Mac password, then the new one twice. The
# address is read from Tailscale, so there is nothing to type for it.
set -eu
address=$(/opt/homebrew/bin/tailscale status --json |
  /opt/homebrew/bin/python3.12 -I -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')
cd /opt/agent-platform/lib
exec sudo -u platform /opt/homebrew/bin/python3.12 -E -s -m agent_platform.pages.front_door \
  --dir /Users/platform/data/front-door --address "$address"
