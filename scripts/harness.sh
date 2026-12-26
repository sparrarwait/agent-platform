#!/bin/bash
# Put the Mac's model through every job's harness test, three rounds, from this checkout (B267). It
# records nothing and sends nothing. Run `git pull` first for the newest harness.
#   ./scripts/harness.sh
set -eu
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD/src"
# -B: no .pyc files, which the installer would take for a change.
exec /opt/agent-platform/venv/bin/python -B -s -m agent_platform.evals.series "$@"
