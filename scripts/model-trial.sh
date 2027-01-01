#!/bin/bash
# Test another local model on the Mac, then put the usual one back (B219). It takes one to two hours,
# and the agents have no local model for most of it, so it won't start within two hours of a job that needs one.
#   ./scripts/model-trial.sh qwen3.5-4b-4bit     an id from config/models.yaml
#   ./scripts/model-trial.sh first               the model in use, then every candidate
#   ./scripts/model-trial.sh second              thinking on, then the model in use with less memory
#   ./scripts/model-trial.sh retest              questions about the domain files in three sizes, on two models (B376)
#   ./scripts/model-trial.sh baseline            every test on each candidate, the ops days again with no reasoning,
#                                                then the harness on the best (B426)
# A round takes several hours, and needs no watching after the password.
# With the id of the model in use, it only tests that one where it is and stops nothing.
set -eu
P=/Users/platform
cd /opt/agent-platform/lib
# The installer's --then hands over the password this way. -k: neither use nor leave a remembered one.
sudo=(sudo)
[[ "${2:-}" != --password-on-stdin ]] || sudo=(sudo -k -S -p "")
exec "${sudo[@]}" /opt/agent-platform/venv/bin/python -E -s -m agent_platform.host.model_trial "${1:?give first, second, retest, baseline or the id of a model in config/models.yaml}" \
  --models $P/agents/runtime/config/models.yaml --config $P/agents/runtime/config --prompts $P/agents/runtime/prompts \
  --cases /opt/agent-platform/config --journal $P/data/journal/journal.db \
  --harness /opt/agent-platform/harness
