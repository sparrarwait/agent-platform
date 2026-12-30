#!/usr/bin/env bash
# Install pinned, checksum-verified CI tools (gitleaks, actionlint, OpenTofu, OPA, OSV-Scanner) into ./.tools/bin (Linux x86_64 only).
# Versions and SHA-256 sums are pinned here; Dependabot cannot update them, so bump by hand.
set -euo pipefail

GITLEAKS_VERSION="8.30.1"
GITLEAKS_SHA256="551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"
ACTIONLINT_VERSION="1.7.12"
ACTIONLINT_SHA256="8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8"
TOFU_VERSION="1.13.11"
TOFU_SHA256="a1a6709a90d0e83a8ad8108df9a1aeec7e9d33127670e5a4ccbe244125a79e44"
OPA_VERSION="1.23.2"
OPA_SHA256="287fd4055e516c612d6beaf04d29413cdea2c3bcbac57d8e0b385f83ec025c5b"
# The same version as the Mac's (osv_scanner_version in mac/ansible/group_vars/all.yml); a test compares them.
OSV_VERSION="2.7.1"
OSV_SHA256="fb7dab19a8bd9bbe5c3189f09d4b7ee1820c9553a23bac202648a56efd2f6ee8"

dest="${PWD}/.tools/bin"
mkdir -p "$dest"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

fetch() { # name url sha256
  local name="$1" url="$2" sum="$3" file="$work/$1.tar.gz"
  curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "$file" "$url"
  echo "$sum  $file" | sha256sum --check --quiet
  tar -xzf "$file" -C "$work" "$name"
  install -m 0755 "$work/$name" "$dest/$name"
}

fetch gitleaks \
  "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz" \
  "$GITLEAKS_SHA256"
fetch actionlint \
  "https://github.com/rhysd/actionlint/releases/download/v${ACTIONLINT_VERSION}/actionlint_${ACTIONLINT_VERSION}_linux_amd64.tar.gz" \
  "$ACTIONLINT_SHA256"
fetch tofu \
  "https://github.com/opentofu/opentofu/releases/download/v${TOFU_VERSION}/tofu_${TOFU_VERSION}_linux_amd64.tar.gz" \
  "$TOFU_SHA256"

# OPA and OSV-Scanner ship as single static binaries rather than tarballs.
curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "$work/opa" \
  "https://github.com/open-policy-agent/opa/releases/download/v${OPA_VERSION}/opa_linux_amd64_static"
echo "$OPA_SHA256  $work/opa" | sha256sum --check --quiet
install -m 0755 "$work/opa" "$dest/opa"
curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "$work/osv-scanner" \
  "https://github.com/google/osv-scanner/releases/download/v${OSV_VERSION}/osv-scanner_linux_amd64"
echo "$OSV_SHA256  $work/osv-scanner" | sha256sum --check --quiet
install -m 0755 "$work/osv-scanner" "$dest/osv-scanner"

if [[ -n "${GITHUB_PATH:-}" ]]; then echo "$dest" >> "$GITHUB_PATH"; fi
echo "installed: $(ls "$dest" | tr '\n' ' ')"
