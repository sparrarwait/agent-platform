#!/usr/bin/env bash
# Set up the reporting database's nightly load, or run it now (decisions B111 and B112).
#
#   ./scripts/reporting-db.sh setup   create the tables, the loader and its hourly job
#   ./scripts/reporting-db.sh load    load the newest file now and show what is held
#
# Run it from your admin account after `oci session authenticate`. It asks for the database's
# ADMIN password, which is in Bitwarden as `oci-reporting-admin`, and never puts it on a
# command line or in a file. The database only answers through the watchman's proxy (B38).
# Needs: oci CLI, jq, tofu, curl.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
case "${1:-}" in
  setup | load) sql_file="$root/infra/oci/reporting/$1.sql" ;;
  *) echo "usage: scripts/reporting-db.sh setup|load" >&2; exit 2 ;;
esac

host=$(tofu -chdir="$root/infra/oci" output -raw reporting_apex_url | cut -d/ -f3)
namespace=$(oci os ns get --query data --raw-output)
[[ "$host" =~ ^[A-Za-z0-9.-]+\.oraclecloudapps\.com$ ]] || { echo "unexpected database address" >&2; exit 1; }
[[ "$namespace" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "could not read the Object Storage namespace" >&2; exit 1; }
feed="https://objectstorage.uk-london-1.oraclecloud.com/n/$namespace/b/platform-reporting-feed/o/journal/"

printf 'ADMIN password (oci-reporting-admin in Bitwarden): ' >&2
IFS= read -rs password || true
printf '\n' >&2
[ -n "$password" ] || { echo "No password entered. Nothing was sent." >&2; exit 1; }
password=${password//\\/\\\\}
password=${password//\"/\\\"}

sql=$(sed "s|__FEED_URI__|$feed|" "$sql_file")
# The password reaches curl on standard input, so it never shows in a process list.
answer=$(curl -sS --fail-with-body --max-time 300 --proxy http://watchman:3129 --config - \
  -H 'Content-Type: application/sql' --data-binary "$sql" "https://$host/ords/admin/_/sql" \
  <<<"user = \"ADMIN:$password\"") || {
  echo "FAIL  $1: the database refused the request or could not be reached. Its answer was:" >&2
  # A refusal is a web page: show its words, not its markup.
  tr '\n' ' ' <<<"$answer" | sed -e 's/<style[^>]*>.*<\/style>//g' -e 's/<[^>]*>/ /g' | tr -s ' ' | cut -c1-600 >&2
  exit 1
}
unset password

errors=$(jq -r '.items[] | select(.errorCode or .errorDetails) | "statement \(.statementId): \(.errorDetails // .errorCode)"' <<<"$answer")
if [ -n "$errors" ]; then printf 'FAIL  %s\n' "$errors" >&2; exit 1; fi
last=$(jq -c '[.items[] | .resultSet.items // empty] | last | .[0]' <<<"$answer")
if [ "$(jq -r '.status? // empty' <<<"$last")" = "ready" ]; then echo "PASS  $1: $last"
else echo "FAIL  $1: ${last:-no answer}" >&2; exit 1; fi
