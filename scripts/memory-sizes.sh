#!/bin/bash
# What the containers and the model need of the Mac's memory, and the sizes that would fit (B433). Only looks.
# Asks for your Mac password, because the log of what each job used is closed to other accounts.
#   ./scripts/memory-sizes.sh
set -eu
cd "$(dirname "$0")/.."
given() { sed -nE "s/^$1: ([0-9]+).*/\1/p" mac/ansible/group_vars/all.yml; }
export PYTHONPATH="$PWD/src"
# Only the reading is done as root, never this folder's code.
sudo cat /var/log/agent-platform/jobs.log | /opt/homebrew/bin/python3.12 -B -s -m agent_platform.host.sizing --log /dev/stdin \
  --total-gb "$(given total_memory_gb)" --macos-gb "$(given macos_reserve_gb)" \
  --model-gb "$(given model_budget_gb)" --containers-gb "$(given colima_memory_gb)" --sandpit-gb "$(given sandpit_memory_gb)"
