#!/bin/bash
# Put a draft on the mail page, for you to send or reject there (B347). The message comes on
# standard input. Only Oracle's notice sends itself (below).
#   echo "Testing." | ./scripts/mail-draft.sh platform-test owner "Test from the platform"
# The Oracle notice has its own words and takes no message; a start date is optional (B348).
# It goes by itself, without your Send, so running this for it is sending it (B349).
#   ./scripts/mail-draft.sh oracle-test-notice owner 2027-01-18
set -eu
[[ $# -eq 3 || ( $# -eq 2 && "$1" == oracle-test-notice ) ]] ||
  { echo 'usage: scripts/mail-draft.sh <type> <to> <subject> < message.txt' >&2; exit 2; }
cd /opt/agent-platform/lib
exec sudo -u platform /opt/agent-platform/venv/bin/python -E -s -m agent_platform.host.mailgate draft \
  --outbox /Users/platform/data/pages/outbox --rules /Users/platform/agents/runtime/config/mail.json "$@"
