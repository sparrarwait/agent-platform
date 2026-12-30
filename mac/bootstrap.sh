#!/usr/bin/env bash
# Setup-day bootstrap for the Mac mini platform host. Safe to re-run.
#
#   git clone https://github.com/sparrarwait/agent-platform.git
#   cd agent-platform && ./mac/bootstrap.sh
#
# Run as the admin account you created in Setup Assistant (not root). You will be asked
# for your password once by sudo (Ansible's become). See docs/mac-setup.md.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
say() { printf '\n==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[[ "$(uname -s)" = "Darwin" ]] || die "this script is for macOS"
[[ "$(uname -m)" = "arm64" ]] || die "expected Apple Silicon (arm64)"
[[ "$(id -u)" -ne 0 ]] || die "run as your admin user, not root"
id -Gn | tr ' ' '\n' | grep -qx admin || die "$(id -un) is not an administrator"

say "Checking FileVault (must be on before anything else is installed)"
fdesetup status | grep -q "FileVault is On" \
  || die "turn FileVault on first: System Settings > Privacy & Security > FileVault (docs/mac-setup.md step 3)"

say "Command Line Tools"
if ! xcode-select -p >/dev/null 2>&1; then
  xcode-select --install
  die "finish the Command Line Tools installer, then re-run this script"
fi

say "Homebrew"
# Installed by hand from Homebrew's signed, notarised .pkg (docs/mac-setup.md step 5), so this
# script never pipes code from the internet into a shell.
[[ -x /opt/homebrew/bin/brew ]] \
  || die "install Homebrew from its signed .pkg first (docs/mac-setup.md step 5), then re-run"
eval "$(/opt/homebrew/bin/brew shellenv)"
export HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_INSECURE_REDIRECT=1
brew analytics off

say "Packages from mac/Brewfile"
brew bundle --file "$repo/mac/Brewfile"

say "Python environment from uv.lock (includes Ansible)"
cd "$repo"
uv sync --locked --group dev

say "Ansible: hardening, platform user, services"
uv run ansible-playbook -i mac/ansible/inventory.yml mac/ansible/site.yml --ask-become-pass "$@"

say "Attestation: is the door still shut?"
# Runs the root-owned copy that the nightly job uses, from its own directory.
(cd /opt/agent-platform/lib && sudo /Library/Developer/CommandLineTools/usr/bin/python3 -E -s -m agent_platform.host.attest) || {
  echo
  echo "Some checks failed. Fix them (docs/mac-setup.md explains each) and re-run."
  exit 1
}
