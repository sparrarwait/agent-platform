#!/bin/bash
# Install everything that has been merged, on the Mac, from your admin account (B220 to B222).
#
#   ~/agent-platform/scripts/update-mac.sh           show what is new, then install it after your yes
#   ~/agent-platform/scripts/update-mac.sh --list    only show what is new
#   ~/agent-platform/scripts/update-mac.sh --again   install even if nothing is new (after a repair)
#   ~/agent-platform/scripts/update-mac.sh --then baseline    install, then run a model trial on the same password
#
# Your yes is your Mac password. If a check fails it stops there and leaves the kill switch on.
set -eu
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD/src"
# -B: no .pyc files, because the playbook copies this folder and would take them for a change.
exec /opt/homebrew/bin/python3.12 -B -s -m agent_platform.host.update "$@"
