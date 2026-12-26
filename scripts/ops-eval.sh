#!/bin/bash
# Try the ops harness from this checkout on the Mac's own model, without installing (B170). It records
# nothing and sends nothing, and takes a few minutes. Run `git pull` first for the newest harness.
#   ./scripts/ops-eval.sh
set -eu
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD/src"
# -B: no .pyc files, which the installer would take for a change.
exec /opt/agent-platform/venv/bin/python -B -s -m agent_platform.evals.ops \
  --cases config/ops-eval.yaml --config config --prompts prompts "$@"
