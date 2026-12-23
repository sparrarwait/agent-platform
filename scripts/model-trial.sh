#!/bin/bash
# Test another local model on the Mac, then put the usual one back (B219). It takes one to two hours,
# on a weekday between 10:00 and 19:00, and the agents have no local model for most of it.
#   ./scripts/model-trial.sh qwen3.5-4b-4bit     an id from config/models.yaml
# With the id of the model in use, it only tests that one where it is and stops nothing.
set -eu
P=/Users/platform
cd /opt/agent-platform/lib
exec sudo /opt/agent-platform/venv/bin/python -E -s -m agent_platform.host.model_trial "${1:?give the id of a model in config/models.yaml}" \
  --models $P/agents/runtime/config/models.yaml --config $P/agents/runtime/config --prompts $P/agents/runtime/prompts \
  --cases /opt/agent-platform/config --journal $P/data/journal/journal.db
