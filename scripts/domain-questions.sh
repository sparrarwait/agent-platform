#!/bin/bash
# Ask the Mac's model 20 questions about the Gateway, from its file (B273). You mark whether each answer's
# wording is right. It sends nothing, and keeps the records in ~/platform-study/trial.
#   ./scripts/domain-questions.sh      Stopping is safe
set -eu
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD/src"
# -B: no .pyc files, which the installer would take for a change.
exec /opt/agent-platform/venv/bin/python -B -s -m agent_platform.evals.questions --kept "$HOME/platform-study/trial" "$@"
