#!/usr/bin/env bash
# Prove that Oracle refuses to delete or overwrite a backup (decisions B37 and B132).
# oci-attest.sh checks that the retention rule is set; this checks that it works.
#
#   ./scripts/oci-retention-test.sh
#
# It tries on a one-line test file under drill/, never on a real backup. The file can't be
# removed for 30 days, which is the point, so later runs use the same one while it is still
# protected and a new one is made about once a month.
#
# Run it signed in as an administrator, who has permission to delete, so that the retention
# rule is the only thing in the way. On the Mac:
#   oci session authenticate --region uk-london-1 --profile-name agent-platform
#   export OCI_CLI_AUTH=security_token OCI_CLI_PROFILE=agent-platform
#
# Needs: oci CLI, jq. Exits non-zero unless both attempts are refused by the rule.
set -uo pipefail

bucket="platform-backups"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

listing=$(oci os object list --bucket-name "$bucket" --prefix drill/retention-test- --all) \
  || { echo "FAIL  could not list $bucket; are you signed in?" >&2; exit 2; }

# With nothing to list the CLI leaves "data" out and prints only "prefixes". A file made in
# the last 28 days is still protected.
name=$(jq -er '(now - 28 * 86400 | strftime("%Y%m%d")) as $oldest
    | [(if keys == ["prefixes"] then empty else .data[].name end) | select(capture("^drill/retention-test-(?<day>[0-9]{8})(T[0-9]{6}Z)?\\.txt$").day > $oldest)]
    | max // ""' <<<"$listing") || { echo "FAIL  unexpected answer when listing $bucket" >&2; exit 2; }
if [[ -z "$name" ]]; then
  name="drill/retention-test-$(date -u +%Y%m%d).txt"
  echo "Test file for scripts/oci-retention-test.sh. It holds nothing." >"$work/test.txt"
  oci os object put --bucket-name "$bucket" --name "$name" --file "$work/test.txt" --no-overwrite >/dev/null \
    || { echo "FAIL  could not create $name" >&2; exit 2; }
  echo "Created $name"
fi

failures=0
refused() {  # what was tried, then the command
  local what="$1" status; shift
  if "$@" >/dev/null 2>"$work/err"; then
    echo "FAIL  Oracle allowed $what of $name"; failures=$((failures + 1)); return
  fi
  # Any other error (signed out, no permission, network) proves nothing about the rule.
  if grep -q 'RetentionRuleViolation' "$work/err"; then
    echo "PASS  Oracle refused $what of $name because of the retention rule"
  else
    status=$(grep -oE '"(status|code)": *"?[A-Za-z0-9]+' "$work/err" | tr -d '" ' | tr '\n' ' ')
    echo "FAIL  $what of $name failed, but not because of the retention rule (${status:-no status})"
    failures=$((failures + 1))
  fi
}

echo "Changed by scripts/oci-retention-test.sh" >"$work/changed.txt"
refused "overwriting" oci os object put --bucket-name "$bucket" --name "$name" --file "$work/changed.txt" --force
refused "deletion" oci os object delete --bucket-name "$bucket" --name "$name" --force
if oci os object head --bucket-name "$bucket" --name "$name" >/dev/null 2>&1; then
  echo "PASS  $name is still there"
else
  echo "FAIL  $name is gone or can't be read"; failures=$((failures + 1))
fi
exit $((failures > 0))
