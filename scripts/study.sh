#!/bin/bash
# Put the Mac's model through the big test of ideas from this checkout, without installing (B270). It
# sends nothing, and keeps the answers in ~/platform-study. Run `git pull` first for the newest questions.
#   ./scripts/study.sh --first 10     a quick look: the first ten of each set
#   ./scripts/study.sh --steps        each step by itself, in every wording there is
#   ./scripts/study.sh                the same, then all 250 tests with the best wordings. It takes many hours.
#                                     Stopping is safe
set -eu
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD/src"
# -B: no .pyc files, which the installer would take for a change.
exec /opt/agent-platform/venv/bin/python -B -s -m agent_platform.evals.study --kept "$HOME/platform-study" "$@"
