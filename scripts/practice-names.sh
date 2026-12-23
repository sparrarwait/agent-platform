#!/bin/bash
# Print which Trading 212 share each of ours is, for config/practice-shares.yaml (B193). Run it on
# the Mac, once, before the Trading 212 key moves to the gateway (B163), and not around 06:30, when
# the daily check asks Trading 212 its own questions. It needs the kill switch off, only reads a
# public list, writes nothing and takes about a minute. The execution container does the asking, so
# the key stays with the one agent that holds it, and the gateway and kill switch apply as always.
set -eu
P=/Users/platform
cd /opt/agent-platform/lib
exec sudo -u platform env HOME=$P DOCKER_HOST=unix://$P/.colima/default/docker.sock PATH=/opt/homebrew/bin:/usr/bin:/bin \
  /opt/agent-platform/venv/bin/python -E -s -m agent_platform.investment.daily --names $P/data/marketdata/tiingo/shares.txt \
  --registry /opt/agent-platform/config/agents.json --journal $P/data/journal/journal.db \
  --killswitch $P/appliance/state/killswitch/data.json --agents-dir $P/agents \
  --docker-compose /opt/homebrew/bin/docker-compose --textfile-dir $P/metrics
