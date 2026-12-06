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

comp=$(oci iam compartment list --compartment-id "$tenancy" --all \
  --query "data[?name=='agent-platform' && \"lifecycle-state\"=='ACTIVE'].id | [0]" --raw-output)
if [ -z "$comp" ] || [ "$comp" = "null" ]; then
  fail "compartment agent-platform exists"; exit 1
fi
pass "compartment agent-platform exists"

ingress=$(oci network security-list list --compartment-id "$comp" --all \
  | jq '[.data[]."ingress-security-rules" | length] | add // 0')
if [ "$ingress" -eq 0 ]; then pass "no ingress rules in any security list"
else fail "found $ingress ingress rule(s) in security lists"; fi

nsg_ingress=0
for nsg in $(oci network nsg list --compartment-id "$comp" --all | jq -r '.data[].id'); do
  n=$(oci network nsg rules list --nsg-id "$nsg" --direction INGRESS --all | jq '.data | length')
  nsg_ingress=$((nsg_ingress + n))
done
if [ "$nsg_ingress" -eq 0 ]; then pass "no ingress rules in network security groups"
else fail "found $nsg_ingress ingress rule(s) in network security groups"; fi

igw=$(oci network internet-gateway list --compartment-id "$comp" --all | jq '.data | length')
if [ "$igw" -eq 0 ]; then pass "no internet gateway"
else fail "found $igw internet gateway(s)"; fi

public_subnets=$(oci network subnet list --compartment-id "$comp" --all \
  | jq '[.data[] | select(."prohibit-public-ip-on-vnic" != true)] | length')
if [ "$public_subnets" -eq 0 ]; then pass "every subnet forbids public IPs"
else fail "$public_subnets subnet(s) allow public IPs"; fi

budget=$(oci budgets budget list --compartment-id "$tenancy" --all \
  | jq '[.data[] | select(."display-name" == "free-tier-tripwire")] | length')
if [ "$budget" -eq 1 ]; then pass "budget tripwire exists"
else fail "budget tripwire missing"; fi

for b in platform-tfstate platform-backups; do
  info=$(oci os bucket get --bucket-name "$b" 2>/dev/null) || { fail "bucket $b exists"; continue; }
  access=$(echo "$info" | jq -r '.data."public-access-type"')
  versioning=$(echo "$info" | jq -r '.data.versioning')
  if [ "$access" = "NoPublicAccess" ] && [ "$versioning" = "Enabled" ]; then
    pass "bucket $b is private and versioned"
  else
    fail "bucket $b: access=$access versioning=$versioning"
  fi
done

echo
if [ "$failures" -eq 0 ]; then echo "All checks passed."; else echo "$failures check(s) failed."; fi
exit "$failures"
