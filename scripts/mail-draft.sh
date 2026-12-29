#!/bin/bash
# Put a draft on the mail page, for you to send or reject there (B347). The message comes on
# standard input. Nothing is sent by this.
#   echo "Testing." | ./scripts/mail-draft.sh platform-test owner "Test from the platform"
set -eu
[[ $# -eq 3 ]] || { echo 'usage: scripts/mail-draft.sh <type> <to> <subject> < message.txt' >&2; exit 2; }
cd /opt/agent-platform/lib
exec sudo -u platform /opt/homebrew/bin/python3.12 -E -s -m agent_platform.host.mailgate draft \
  --outbox /Users/platform/data/pages/outbox --rules /Users/platform/agents/runtime/config/mail.json "$1" "$2" "$3"
