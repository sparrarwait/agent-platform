#!/bin/bash
# Put the owner's own ideas about one domain to the Mac's model, from this checkout, without installing (B271).
# It sends nothing, and keeps the answers in ~/platform-study. The ideas are a file outside the checkout.
#   ./scripts/domain-trial.sh ~/platform-study/round-1.json      Stopping is safe
set -eu
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD/src"
# -B: no .pyc files, which the installer would take for a change.
exec /opt/agent-platform/venv/bin/python -B -s -m agent_platform.evals.path --kept "$HOME/platform-study" "$@"
