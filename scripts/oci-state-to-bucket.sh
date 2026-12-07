#!/usr/bin/env bash
# Move OpenTofu state for infra/oci from Cloud Shell's disk into the
# platform-tfstate bucket (decision B60). Run once, in OCI Cloud Shell, after the
# first apply has created the bucket and scripts/oci-attest.sh passes.
#
#   cd ~/agent-platform && ./scripts/oci-state-to-bucket.sh
#
# What it does:
#   1. Creates a customer secret key (the S3-compatible credential) for your user
#      and stores it in ~/.aws/credentials as profile "oci-tfstate", readable only
#      by you. Skipped if that profile already exists.
#   2. Writes the backend endpoint (it contains your namespace, so it's never
#      committed) to ~/.config/agent-platform/oci-backend.hcl.
#   3. Removes backend_override.tf and lets OpenTofu copy the state across.
#   4. Checks the bucket has it, then shreds the local copies (the bucket keeps
#      every version, so nothing is lost).
# Needs: oci CLI, jq, ~/bin/tofu, ~/.oci/config from README step 3.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
oci_dir="$repo/infra/oci"
tofu="${TOFU:-$HOME/bin/tofu}"
profile="oci-tfstate"
creds="$HOME/.aws/credentials"
backend_cfg="$HOME/.config/agent-platform/oci-backend.hcl"
region="uk-london-1"

umask 077

if [ ! -f "$oci_dir/terraform.tfstate" ]; then
  echo "no local state in $oci_dir; has it already moved?" >&2
  exit 1
fi

namespace=$(oci os ns get --query data --raw-output)

# 1. Credential. Customer secret keys are shown once, so write it straight to disk.
if ! grep -qx "\[$profile\]" "$creds" 2>/dev/null; then
  user_ocid=$(awk -F= '/^\[/{s=($0=="[DEFAULT]")} s && $1=="user"{print $2; exit}' "$HOME/.oci/config")
  if [ -z "$user_ocid" ]; then echo "no user in ~/.oci/config (README step 3)" >&2; exit 1; fi
  key_json=$(oci iam customer-secret-key create --user-id "$user_ocid" \
    --display-name "opentofu-state (Cloud Shell)")
  mkdir -p "$(dirname "$creds")"
  {
    echo "[$profile]"
    echo "aws_access_key_id = $(jq -r '.data.id' <<<"$key_json")"
    echo "aws_secret_access_key = $(jq -r '.data.key' <<<"$key_json")"
  } >>"$creds"
  unset key_json
  chmod 600 "$creds"
  echo "Created a customer secret key and saved it as profile $profile."
  echo "New keys can take a minute to work; waiting 60 seconds."
  sleep 60
fi

# 2. Endpoint, kept outside the repository.
mkdir -p "$(dirname "$backend_cfg")"
cat >"$backend_cfg" <<HCL
endpoints = {
  s3 = "https://${namespace}.compat.objectstorage.${region}.oraclecloud.com"
}
HCL

# 3. Migrate.
rm -f "$oci_dir/backend_override.tf"
"$tofu" -chdir="$oci_dir" init -migrate-state -force-copy -backend-config="$backend_cfg"

# 4. Verify, then remove the local copies.
oci os object head --namespace "$namespace" --bucket-name platform-tfstate \
  --name oci/terraform.tfstate >/dev/null
count=$("$tofu" -chdir="$oci_dir" state list | wc -l)
if [ "$count" -lt 10 ]; then
  echo "remote state lists only $count resources; leaving local copies in place" >&2
  exit 1
fi
shred -u "$oci_dir/terraform.tfstate" "$oci_dir"/terraform.tfstate.*backup 2>/dev/null || true
echo "State is in the bucket ($count resources). From now on run:"
echo "  ~/bin/tofu -chdir=infra/oci init -backend-config=$backend_cfg"
