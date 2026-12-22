#!/usr/bin/env bash
# Post-apply attestation for the OCI base: "is the door still shut?" (decision X2).
# Run in OCI Cloud Shell (or anywhere the oci CLI is signed in) after each apply,
# and on a schedule once the watchman exists. Exits non-zero on any failure.
#
#   ./scripts/oci-attest.sh
#
# Needs: oci CLI, jq. Reads TF_VAR_tenancy_ocid (or OCI_TENANCY).
set -uo pipefail

tenancy="${TF_VAR_tenancy_ocid:-${OCI_TENANCY:-}}"
if [ -z "$tenancy" ]; then echo "set TF_VAR_tenancy_ocid" >&2; exit 2; fi

failures=0
pass() { printf 'PASS  %s\n' "$1"; }
fail() { printf 'FAIL  %s\n' "$1"; failures=$((failures + 1)); }

# The oci CLI prints nothing at all for an empty list, so turn that into an empty JSON
# list. A failed call returns non-zero and prints nothing, so its check fails (closed).
list() {
  local out
  out=$(oci "$@" --all) || return 1
  if [ -n "$out" ]; then printf '%s\n' "$out"; else echo '{"data": []}'; fi
}

comp=$(oci iam compartment list --compartment-id "$tenancy" --all \
  --query "data[?name=='agent-platform' && \"lifecycle-state\"=='ACTIVE'].id | [0]" --raw-output)
if [ -z "$comp" ] || [ "$comp" = "null" ]; then
  fail "compartment agent-platform exists"; exit 1
fi
pass "compartment agent-platform exists"

ingress=$(list network security-list list --compartment-id "$comp" \
  | jq '[.data[]."ingress-security-rules" | length] | add // 0')
if [ "$ingress" = 0 ]; then pass "no ingress rules in any security list"
else fail "found ${ingress:-unknown} ingress rule(s) in security lists"; fi

nsg_ingress=0
if nsgs=$(list network nsg list --compartment-id "$comp"); then
  for nsg in $(jq -r '.data[].id' <<<"$nsgs"); do
    if rules=$(list network nsg rules list --nsg-id "$nsg" --direction INGRESS); then
      nsg_ingress=$((nsg_ingress + $(jq '.data | length' <<<"$rules")))
    else
      nsg_ingress=unknown; break
    fi
  done
else
  nsg_ingress=unknown
fi
if [ "$nsg_ingress" = 0 ]; then pass "no ingress rules in network security groups"
else fail "found $nsg_ingress ingress rule(s) in network security groups"; fi

igw=$(list network internet-gateway list --compartment-id "$comp" | jq '.data | length')
if [ "$igw" = 0 ]; then pass "no internet gateway"
else fail "found ${igw:-unknown} internet gateway(s)"; fi

public_subnets=$(list network subnet list --compartment-id "$comp" \
  | jq '[.data[] | select(."prohibit-public-ip-on-vnic" != true)] | length')
if [ "$public_subnets" = 0 ]; then pass "every subnet forbids public IPs"
else fail "${public_subnets:-unknown} subnet(s) allow public IPs"; fi

budget=$(list budgets budget list --compartment-id "$tenancy" \
  | jq '[.data[] | select(."display-name" == "free-tier-tripwire")] | length')
if [ "$budget" = 1 ]; then pass "budget tripwire exists"
else fail "budget tripwire missing"; fi

# Each bucket must be private and keep past copies. State is versioned. Backups have a
# 30-day retention rule instead, because OCI doesn't allow both on one bucket.
for b in platform-tfstate platform-backups; do
  info=$(oci os bucket get --bucket-name "$b" 2>/dev/null) || { fail "bucket $b exists"; continue; }
  access=$(jq -r '.data."public-access-type"' <<<"$info")
  if [ "$b" = platform-backups ]; then
    want="retention of 30 days or more"
    # The rules come back as a list, or as an object holding one, depending on the CLI.
    kept=$(list os retention-rule list --bucket-name "$b" | jq '
      [(.data | if type == "object" then .items else . end // [])[].duration
       | select(. != null)
       | (."time-amount" | tonumber) * (if ."time-unit" == "YEARS" then 365 else 1 end)]
      | any(. >= 30)')
  else
    want="versioning"
    kept=$(jq '.data.versioning == "Enabled"' <<<"$info")
  fi
  if [ "$access" = "NoPublicAccess" ] && [ "$kept" = true ]; then
    pass "bucket $b is private and has $want"
  else
    fail "bucket $b: access=$access, has $want: ${kept:-unknown}"
  fi
done

echo
if [ "$failures" -eq 0 ]; then echo "All checks passed."; else echo "$failures check(s) failed."; fi
exit "$failures"
