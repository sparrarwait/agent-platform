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
if [[ -z "$tenancy" ]]; then echo "set TF_VAR_tenancy_ocid" >&2; exit 2; fi

failures=0
pass() { printf 'PASS  %s\n' "$1"; }
fail() { printf 'FAIL  %s\n' "$1"; failures=$((failures + 1)); }

comp=$(oci iam compartment list --compartment-id "$tenancy" --all \
  --query "data[?name=='agent-platform' && \"lifecycle-state\"=='ACTIVE'].id | [0]" --raw-output)
if [[ -z "$comp" ]] || [[ "$comp" = "null" ]]; then
  fail "compartment agent-platform exists"; exit 1
fi
pass "compartment agent-platform exists"

# The CLI prints nothing at all, not an empty list, when there is nothing to list. rows prints
# the listed items one per line and fails if the command fails, so an error never passes a check.
rows() {
  local out
  out=$("$@") || return 1
  [[ -z "$out" ]] || jq -ce '.data | if type == "object" then .items else . end | arrays' <<<"$out" >/dev/null || return 1
  [[ -z "$out" ]] || jq -c '.data | if type == "object" then .items else . end | .[]' <<<"$out"
}
total() { jq -s "map($1) | add // 0"; }  # adds an expression up over the rows on stdin

expect_none() {  # description of what must not exist, count (empty means the check itself failed)
  if [[ "$2" = "0" ]]; then pass "no $1"
  elif [[ -z "$2" ]]; then fail "could not check: $1"
  else fail "found $2: $1"; fi
}

n=""
if list=$(rows oci network security-list list --compartment-id "$comp" --all); then
  n=$(total '."ingress-security-rules" | length' <<<"$list")
fi
expect_none "ingress rules in security lists" "$n"

n=0
if list=$(rows oci network nsg list --compartment-id "$comp" --all); then
  for nsg in $(jq -r '.id' <<<"$list"); do
    if rules=$(rows oci network nsg rules list --nsg-id "$nsg" --direction INGRESS --all); then
      n=$((n + $(total 1 <<<"$rules")))
    else n=""; break; fi
  done
else n=""; fi
expect_none "ingress rules in network security groups" "$n"

n=""
if list=$(rows oci network internet-gateway list --compartment-id "$comp" --all); then
  n=$(total 1 <<<"$list")
fi
expect_none "internet gateways" "$n"

n=""
if list=$(rows oci network subnet list --compartment-id "$comp" --all); then
  n=$(total 'if ."prohibit-public-ip-on-vnic" == true then 0 else 1 end' <<<"$list")
fi
expect_none "subnets that allow public IPs" "$n"

n=""
if list=$(rows oci budgets budget budget list --compartment-id "$tenancy" --all); then
  n=$(total 'if ."display-name" == "free-tier-tripwire" then 1 else 0 end' <<<"$list")
fi
if [[ "$n" = "1" ]]; then pass "budget tripwire exists"
else fail "budget tripwire missing"; fi

ns=$(oci os ns get --query data --raw-output)
for b in platform-tfstate platform-backups; do
  info=$(oci os bucket get --bucket-name "$b" 2>/dev/null) || { fail "bucket $b exists"; continue; }
  access=$(jq -r '.data."public-access-type"' <<<"$info")
  if [[ "$access" = "NoPublicAccess" ]]; then pass "bucket $b is private"
  else fail "bucket $b: access=$access"; fi
  if [[ "$b" = "platform-tfstate" ]]; then
    versioning=$(jq -r '.data.versioning' <<<"$info")
    if [[ "$versioning" = "Enabled" ]]; then pass "bucket $b keeps every version"
    else fail "bucket $b: versioning=$versioning"; fi
  else
    # OCI doesn't allow versioning and retention rules on one bucket; backups use retention.
    n=""
    if list=$(rows oci os retention-rule list --namespace "$ns" --bucket-name "$b" --all); then
      n=$(total 'if .duration."time-unit" == "DAYS" and (.duration."time-amount" | tonumber) >= 30 then 1 else 0 end' <<<"$list")
    fi
    if [[ "${n:-0}" -ge 1 ]]; then pass "bucket $b can't be overwritten or deleted for 30 days"
    else fail "bucket $b has no 30-day retention rule"; fi
    n=""
    if list=$(rows oci os object-lifecycle-policy get --bucket-name "$b"); then
      n=$(total 'if .action == "DELETE" and ."is-enabled" == true and ."time-unit" == "DAYS" and (."time-amount" | tonumber) == 90 then 1 else 0 end' <<<"$list")
    fi
    if [[ "${n:-0}" -ge 1 ]]; then pass "bucket $b is emptied of copies over 90 days old"
    else fail "bucket $b has no 90-day delete rule"; fi
  fi
done

n=""
if list=$(rows oci events rule list --compartment-id "$tenancy" --all); then
  n=$(total 'if ."display-name" == "platform-alerts" and ."is-enabled" == true then 1 else 0 end' <<<"$list")
fi
if [[ "$n" = "1" ]]; then pass "Oracle emails changes worth knowing"
else fail "the alert rule platform-alerts is missing or switched off"; fi

n=""
if list=$(rows oci ons subscription list --compartment-id "$comp" --all); then
  n=$(total 'if .protocol == "EMAIL" and ."lifecycle-state" == "ACTIVE" then 1 else 0 end' <<<"$list")
fi
if [[ "${n:-0}" -ge 1 ]]; then pass "the alert email address is confirmed"
else fail "no confirmed alert email: click the link in Oracle's confirmation email"; fi

n=""
if list=$(rows oci compute instance list --compartment-id "$comp" --lifecycle-state RUNNING --all); then
  n=$(total 'if ."display-name" == "watchman" then 1 else 0 end' <<<"$list")
fi
if [[ "$n" = "1" ]]; then pass "watchman is running"
else fail "watchman is not running (expected until setup step 11)"; fi

echo
if [[ "$failures" -eq 0 ]]; then echo "All checks passed."; else echo "$failures check(s) failed."; fi
exit "$failures"
