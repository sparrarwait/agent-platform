#!/bin/bash
# Three steps on your own rough epics, with a record of each step (B272): spelling from code, then questions
# and objectives from the Mac's model, which you mark. It sends nothing, and keeps the records in
# ~/platform-study/trial. The epics are a file outside the checkout.
#   ./scripts/trial.sh ~/Downloads/epics.json      Stopping is safe
set -eu
epics="$(cd "$(dirname "${1:?give the file of epics}")" && pwd)/$(basename "$1")"
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD/src"
# uv takes the spelling checker's version and hash from uv.lock. -B: no .pyc files, which the installer
# would take for a change.
exec uv run --locked --group trial python -B -s -m agent_platform.evals.epics "$epics" --kept "$HOME/platform-study/trial" "${@:2}"
