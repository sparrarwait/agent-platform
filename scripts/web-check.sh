#!/bin/bash
# Can crazy-dave still read its sites through the gateway (B350)? Run it after an install, with the
# kill switch off. It takes about half a minute, uses no model and writes nothing.
set -u
cd /
P=/Users/platform
sudo -u platform env DOCKER_HOST="unix://$P/.colima/default/docker.sock" HOME="$P" PLATFORM_UID="$(id -u platform)" \
  /opt/homebrew/bin/docker-compose --project-directory "$P/agents" run --rm --no-deps -T crazy-dave \
  python -s -m agent_platform.agents.crazy_dave.site_check
code=$?
# Its key went with the box, so stop the issuer renewing a certificate nobody can use.
sudo -u platform rm -f "$P/agents/crazy-dave/identity/request/key.pub.pem"
exit $code
