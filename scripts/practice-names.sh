#!/bin/bash
# Print which Trading 212 share each of ours is, for config/practice-shares.yaml (B193). Run it on
# the Mac, once, before the Trading 212 key moves to the gateway (B163), and not around 06:30, when
# the daily check asks Trading 212 its own questions. It needs the kill switch off, only reads a
# public list, writes nothing and takes about a minute. The execution container does the asking, so
# the key stays with the one agent that holds it, and the gateway and kill switch apply as always.
set -eu
P=/Users/platform
cd /
AS() { sudo -u platform env HOME=$P DOCKER_HOST=unix://$P/.colima/default/docker.sock PATH=/opt/homebrew/bin:/usr/bin:/bin PLATFORM_UID="$(id -u platform)" "$@"; }
# As agent_platform.investment.daily does: the certificate request goes when the container has.
trap 'AS rm -f $P/agents/execution/identity/request/key.pub.pem' EXIT
AS cat $P/data/marketdata/tiingo/shares.txt |
  AS /opt/homebrew/bin/docker-compose --project-directory $P/agents run --rm --no-deps -T execution \
    python -s -m agent_platform.agents.execution --names
