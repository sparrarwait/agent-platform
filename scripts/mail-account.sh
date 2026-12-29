#!/bin/bash
# Give the mail gate one account's details, on this Mac only (B345): gmail, outlook or owner; or
# `details`, what the Oracle notice says about you, with Oracle's blank form (B348).
# It asks for your Mac password first. Nothing it asks for is sent anywhere, put in the
# repository or put in the backups.
set -eu
usage='usage: scripts/mail-account.sh gmail|outlook|owner  or  details [blank-form.pdf]'
[[ $# -ge 1 ]] || { echo "$usage" >&2; exit 2; }
FORM_URL=https://www.oracle.com/a/ocom/docs/corporate/security-testing-request-form.pdf
if [[ "$1" == details ]]; then
  # A copy the platform account can read, because it can't read your folders.
  copy=$(mktemp /tmp/oracle-form.XXXXXX)
  trap 'rm -f "$copy"' EXIT
  if [[ $# -eq 2 ]]; then
    cp "$2" "$copy"
  else
    curl --fail --silent --show-error --location --proto '=https' --output "$copy" "$FORM_URL" ||
      { echo "Download the form in Safari from $FORM_URL and give its path: scripts/mail-account.sh details <path>" >&2; exit 1; }
  fi
  chmod 644 "$copy"
  cd /opt/agent-platform/lib
  sudo -u platform /opt/agent-platform/venv/bin/python -E -s -m agent_platform.host.mailgate details \
    --private /Users/platform/data/notice --form "$copy"
  exit
fi
[[ $# -eq 1 ]] || { echo "$usage" >&2; exit 2; }
cd /opt/agent-platform/lib
exec sudo -u platform /opt/agent-platform/venv/bin/python -E -s -m agent_platform.host.mailgate account \
  --keys /Users/platform/agents/mailgate/keys "$1"
