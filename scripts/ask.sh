#!/bin/bash
# Ask the Mac's own model about the platform, from this checkout (B266). It can only look.
#   ./scripts/ask.sh "is anything wrong?"      or just ./scripts/ask.sh to keep asking
set -eu
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD/src"
# -B: no .pyc files, which the installer would take for a change.
exec /opt/agent-platform/venv/bin/python -B -s -m agent_platform.host.ask "$@"
