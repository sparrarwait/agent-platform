#!/bin/bash
# Try every lock now instead of waiting for 05:00 (B187). Run it on the Mac once `chaos` is
# switched on, after mending a lock or changing the gateway. It needs the kill switch off, changes
# nothing, and takes about a minute. The result also goes to Grafana and the journal.
set -eu
P=/Users/platform
cd /opt/agent-platform/lib
exec sudo -u platform env HOME=$P DOCKER_HOST=unix://$P/.colima/default/docker.sock PATH=/opt/homebrew/bin:/usr/bin:/bin \
  /opt/agent-platform/venv/bin/python -E -s -m agent_platform.host.chaos --now \
  --registry /opt/agent-platform/config/agents.json --journal $P/data/journal/journal.db \
  --killswitch $P/appliance/state/killswitch/data.json --agents-dir $P/agents \
  --docker-compose /opt/homebrew/bin/docker-compose --textfile-dir $P/metrics
