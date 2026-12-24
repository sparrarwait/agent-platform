#!/bin/bash
# Choose the password for the roadmap app (B232). Run it on the Mac, once, and again to change it.
# It asks for your Mac password first, then for the new roadmap password twice. Only a hash of it is
# kept, readable by the platform account alone. Changing it signs every browser out.
set -eu
cd /opt/agent-platform/lib
exec sudo -u platform /opt/homebrew/bin/python3.12 -E -s -m agent_platform.pages.signin --out /Users/platform/data/pages/sign-in/password.json
