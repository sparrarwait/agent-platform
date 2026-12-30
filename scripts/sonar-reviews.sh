#!/bin/bash
# Mark the SonarQube findings listed in config/sonar-reviews.json on main, from your Mac.
# scripts/update-mac.sh runs this for you at each install, once the key is in the Keychain.
#
#   ~/agent-platform/scripts/sonar-reviews.sh           mark them
#   ~/agent-platform/scripts/sonar-reviews.sh --list    only show what would change
#
# The first run asks for a SonarQube key (sonarcloud.io, My account, Security) and keeps it in your
# Mac's Keychain. It is never written to a file, the repository or a command line.
set -euo pipefail
cd "$(dirname "$0")/.."
python=/opt/homebrew/bin/python3.12
item=agent-platform-sonar

# At an install, do nothing on a Mac that has never been given the key.
if [[ "${1:-}" == --if-stored ]] && ! security find-generic-password -s "$item" >/dev/null 2>&1; then
  exit 0
fi

# Only the list as it is on main is ever applied, because only a merge there counts.
git fetch -q origin main
list=$(mktemp)
trap 'rm -f "$list"' EXIT
git show origin/main:config/sonar-reviews.json >"$list"

if [[ "${1:-}" == --list ]]; then
  "$python" -I scripts/sonar_reviews.py "$list" --list
  exit
fi
if ! security find-generic-password -s "$item" >/dev/null 2>&1; then
  echo "Paste the SonarQube key, then paste it again. Nothing shows as you paste."
  security add-generic-password -s "$item" -a "$USER" -w
fi
security find-generic-password -s "$item" -w | "$python" -I scripts/sonar_reviews.py "$list"
