#!/usr/bin/env bash
# Install pinned, checksum-verified CI tools (gitleaks, actionlint, OpenTofu, OPA) into ./.tools/bin (Linux x86_64 only).
# Versions and SHA-256 sums are pinned here; Dependabot cannot update them, so bump by hand.
set -euo pipefail

GITLEAKS_VERSION="8.30.1"
GITLEAKS_SHA256="551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"
ACTIONLINT_VERSION="1.7.12"
ACTIONLINT_SHA256="8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8"
TOFU_VERSION="1.13.11"
TOFU_SHA256="a1a6709a90d0e83a8ad8108df9a1aeec7e9d33127670e5a4ccbe244125a79e44"
OPA_VERSION="1.23.0"
OPA_SHA256="5a3fe2aee94c370a5cdf59acca2101e2a48ae17d2cf911d45f0af6cdd3fe4e6a"

dest="${PWD}/.tools/bin"
mkdir -p "$dest"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

fetch() { # name url sha256
  local name="$1" url="$2" sum="$3" file="$work/$1.tar.gz"
  curl -fsSL --retry 3 -o "$file" "$url"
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

# OPA ships as a single static binary rather than a tarball.
curl -fsSL --retry 3 -o "$work/opa" \
  "https://github.com/open-policy-agent/opa/releases/download/v${OPA_VERSION}/opa_linux_amd64_static"
echo "$OPA_SHA256  $work/opa" | sha256sum --check --quiet
install -m 0755 "$work/opa" "$dest/opa"

if [ -n "${GITHUB_PATH:-}" ]; then echo "$dest" >> "$GITHUB_PATH"; fi
echo "installed: $(ls "$dest" | tr '\n' ' ')"
