#!/usr/bin/env bash
# Move OpenTofu state for infra/oci from local disk into the platform-tfstate
# bucket (decisions B60 and B96). Run once from the Mac's admin account (never the
# platform account), after the first apply and a passing scripts/oci-attest.sh.
#
#   ./scripts/oci-state-to-bucket.sh                     # create credential, migrate
#   ./scripts/oci-state-to-bucket.sh --credential-only   # break-glass: credential and
#                                                        # endpoint file, no migration
#
# Signs in the way the oci CLI is told to: on the Mac that is the browser session
# from `oci session authenticate` (OCI_CLI_AUTH=security_token,
# OCI_CLI_PROFILE=agent-platform); in Cloud Shell, its API key profile.
#
# What it does:
#   1. Creates a customer secret key (the S3-compatible credential) for your user
#      and stores it in ~/.aws/credentials as profile "oci-tfstate", readable only
#      by you. Skipped if that profile already exists.
#   2. Writes the backend endpoint (it contains your namespace, so it's never
#      committed) to ~/.config/agent-platform/oci-backend.hcl.
#   3. Removes backend_override.tf and lets OpenTofu copy the state across.
#   4. Checks the bucket has it, then deletes the local copies (the bucket keeps
#      every version, so nothing is lost).
# Needs: oci CLI, jq, python3, tofu.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
oci_dir="$repo/infra/oci"
tofu="${TOFU:-$(command -v tofu || echo "$HOME/bin/tofu")}"
profile="oci-tfstate"
creds="$HOME/.aws/credentials"
backend_cfg="$HOME/.config/agent-platform/oci-backend.hcl"
region="uk-london-1"
credential_only=false
[[ "${1:-}" = "--credential-only" ]] && credential_only=true

umask 077

if [[ "$(id -un)" = "platform" ]]; then
  echo "run this from your admin account, not the platform account (B96)" >&2
  exit 1
fi
if ! $credential_only && [[ ! -f "$oci_dir/terraform.tfstate" ]]; then
  echo "no local state in $oci_dir; has it already moved?" >&2
  exit 1
fi

config_value() {  # key from the active profile in ~/.oci/config
  awk -F' *= *' -v p="[${OCI_CLI_PROFILE:-DEFAULT}]" -v k="$1" \
    '/^\[/{s=($0==p)} s && $1==k {print $2; exit}' "$HOME/.oci/config"
}

whoami_ocid() {
  # API key profiles name the user; session profiles carry it in the token's subject.
  local user token_file
  user=$(config_value user)
  if [[ -n "$user" ]]; then echo "$user"; return; fi
  token_file=$(config_value security_token_file)
  token_file="${token_file/#\~/$HOME}"
  [[ -n "$token_file" ]] && [[ -f "$token_file" ]] || return 1
  python3 -I -c 'import base64, json, sys
part = open(sys.argv[1]).read().strip().split(".")[1]
print(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["sub"])' "$token_file"
}

namespace=$(oci os ns get --query data --raw-output)

# 1. Credential. Customer secret keys are shown once, so write it straight to disk.
if ! grep -qx "\[$profile\]" "$creds" 2>/dev/null; then
  user_ocid=$(whoami_ocid) || { echo "can't tell who is signed in; run oci session authenticate first" >&2; exit 1; }
  key_json=$(oci iam customer-secret-key create --user-id "$user_ocid" \
    --display-name "opentofu-state ($(hostname -s))")
  mkdir -p "$(dirname "$creds")"
  {
    echo "[$profile]"
    echo "aws_access_key_id = $(jq -r '.data.id' <<<"$key_json")"
    echo "aws_secret_access_key = $(jq -r '.data.key' <<<"$key_json")"
  } >>"$creds"
  unset key_json
  chmod 600 "$creds"
  echo "Created a customer secret key and saved it as profile $profile."
fi

# New keys take a few minutes to be accepted (about five on the first run). Nothing below
# touches the state until this one works. curl reads the key from standard input, so it
# never shows in the process list.
key_status() {
  # The secret itself ends in "=", so cut only the name and the first "=" off each line.
  awk -v p="[$profile]" '/^\[/{s=($0==p)}
    s && sub(/^aws_access_key_id *= */, ""){i=$0}
    s && sub(/^aws_secret_access_key *= */, ""){k=$0}
    END{printf "user = \"%s:%s\"\n", i, k}' "$creds" \
    | curl -sS -o /dev/null -w '%{http_code}' --max-time 20 -K - --head \
        --aws-sigv4 "aws:amz:${region}:s3" \
        "https://${namespace}.compat.objectstorage.${region}.oraclecloud.com/platform-tfstate" || true
}
status=$(key_status)
for _ in $(seq 1 40); do
  [[ "$status" = "200" ]] && break
  echo "Waiting for Oracle to accept the new key (HTTP $status)..."
  sleep 15
  status=$(key_status)
done
if [[ "$status" != "200" ]]; then
  echo "Oracle still refuses the key after 10 minutes. Nothing was moved; run this again later." >&2
  exit 1
fi

# 2. Endpoint, kept outside the repository.
mkdir -p "$(dirname "$backend_cfg")"
cat >"$backend_cfg" <<HCL
endpoints = {
  s3 = "https://${namespace}.compat.objectstorage.${region}.oraclecloud.com"
}
HCL

if $credential_only; then
  echo "Credential and endpoint ready. Run:"
  echo "  $tofu -chdir=infra/oci init -backend-config=$backend_cfg"
  exit 0
fi

# 3. Migrate.
rm -f "$oci_dir/backend_override.tf"
"$tofu" -chdir="$oci_dir" init -migrate-state -force-copy -backend-config="$backend_cfg"

# 4. Verify, then remove the local copies.
oci os object head --namespace "$namespace" --bucket-name platform-tfstate \
  --name oci/terraform.tfstate >/dev/null
count=$("$tofu" -chdir="$oci_dir" state list | wc -l | tr -d ' ')
if [[ "$count" -lt 10 ]]; then
  echo "remote state lists only $count resources; leaving local copies in place" >&2
  exit 1
fi
remove=(shred -u); command -v shred >/dev/null || remove=(rm -f)   # macOS has no shred; FileVault covers the disk
for f in "$oci_dir/terraform.tfstate" "$oci_dir"/terraform.tfstate.*backup; do
  [[ -e "$f" ]] && "${remove[@]}" "$f"
done
echo "State is in the bucket ($count resources). From now on run:"
echo "  $tofu -chdir=infra/oci init -backend-config=$backend_cfg"
