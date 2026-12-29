#!/bin/bash
# Give the mail gate one account's details, on this Mac only (B345): gmail, outlook or owner.
# It asks for your Mac password first. Nothing it asks for is shown, sent to the repository or
# put in the backups.
set -eu
[[ $# -eq 1 ]] || { echo "usage: scripts/mail-account.sh gmail|outlook|owner" >&2; exit 2; }
cd /opt/agent-platform/lib
exec sudo -u platform /opt/homebrew/bin/python3.12 -E -s -m agent_platform.host.mailgate account \
  --keys /Users/platform/agents/mailgate/keys "$1"
