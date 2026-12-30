#!/usr/bin/env bash
# Set up the reporting database, load it now, or check it (decisions B111, B112, B124, B135, B144 to B147 and B177).
#
#   ./scripts/reporting-db.sh setup    create the tables, the loader and its hourly job
#   ./scripts/reporting-db.sh load     load the newest file now and show what is held
#   ./scripts/reporting-db.sh reader   make the read-only login, or give it a new password
#   ./scripts/reporting-db.sh views    update what that login may see (needs the login first)
#   ./scripts/reporting-db.sh prices   create the price tables, their loader and the sweeps, then do `views`
#   ./scripts/reporting-db.sh app      do `views` and the sweeps' views, then install or update the reporting app
#   ./scripts/reporting-db.sh check    read as that login, and prove it can do nothing else
#
# Run it from your admin account after `oci session authenticate`. All but `check` change the
# database, so they ask for its ADMIN password, which is in Bitwarden as `oci-reporting-admin`.
# `app` also asks for the password its one reader, `reader`, will sign in with (save it in Bitwarden
# as `oci-reporting-app`); press Return to keep the one it has.
# `check` asks for nothing: it reads the read-only login from Vault. No password goes on a
# command line or in a file. The database only answers through the watchman's proxy (B38).
# Needs: oci CLI, jq, tofu, curl, openssl.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
command="${1:-}"
case "$command" in
  setup | load | reader | views | prices | app | check) ;;
  *) echo "usage: scripts/reporting-db.sh setup|load|reader|views|prices|app|check" >&2; exit 2 ;;
esac

ask() {  # login, its path, SQL; prints Oracle's answer. Reads $password.
  local quoted=${password//\\/\\\\} answer
  quoted=${quoted//\"/\\\"}
  # The password and the SQL reach curl on pipes, so neither shows in a process list.
  answer=$(curl -sS --fail-with-body --max-time 300 --proxy http://watchman:3129 --config - \
    -H 'Content-Type: application/sql' --data-binary @<(printf '%s' "$3") "https://$host/ords/$2/_/sql" \
    < <(printf 'user = "%s:%s"\n' "$1" "$quoted")) || {
    echo "FAIL  $command: the database refused the request or could not be reached. Its answer was:" >&2
    # A refusal is a web page: show its words, not its markup.
    tr '\n' ' ' <<<"$answer" | sed -e 's/<style[^>]*>.*<\/style>//g' -e 's/<[^>]*>/ /g' | tr -s ' ' | cut -c1-600 >&2
    return 1
  }
  printf '%s' "$answer"
}

errors_in() {
  jq -r '.items[] | select(.errorCode or .errorDetails) | "statement \(.statementId): \(.errorDetails // .errorCode)"' <<<"$1"
}

pass_if_ready() {  # Oracle's answer: every statement worked and the last row says ready
  local errors last
  errors=$(errors_in "$1")
  if [[ -n "$errors" ]]; then printf 'FAIL  %s\n' "$errors" >&2; exit 1; fi
  last=$(jq -c '[.items[] | .resultSet.items // empty] | last | .[0]' <<<"$1")
  if [[ "$(jq -r '.status? // empty' <<<"$last")" = "ready" ]]; then echo "PASS  $command: $last"
  else echo "FAIL  $command: ${last:-no answer}" >&2; exit 1; fi
}

if [[ "$command" = check ]]; then
  vault=$(tofu -chdir="$root/infra/oci" output -raw vault_id)
  # A secret made a moment ago can't be read yet, so try for up to a minute.
  for try in 1 2 3 4 5 6 7; do
    secret=$(oci secrets secret-bundle get-secret-bundle-by-name --secret-name reporting-db-reader --vault-id "$vault" \
      --stage CURRENT --query 'data."secret-bundle-content".content' --raw-output 2>/dev/null) && break
    if [[ "$try" = 7 ]]; then
      echo "FAIL  check: can't read reporting-db-reader from Vault. Is the Oracle sign-in still valid?" >&2
      exit 1
    fi
    sleep "${VAULT_RETRY_SECONDS:-10}"
  done
  secret=$(jq -Rr '@base64d' <<<"$secret")
  host=$(jq -r .host <<<"$secret")
  password=$(jq -r .password <<<"$secret")
  unset secret
else
  host=$(tofu -chdir="$root/infra/oci" output -raw reporting_apex_url | cut -d/ -f3)
fi
[[ "$host" =~ ^[A-Za-z0-9.-]+\.oraclecloudapps\.com$ ]] || { echo "unexpected database address" >&2; exit 1; }

if [[ "$command" = check ]]; then
  answer=$(ask REPORTING_READER reader 'SELECT * FROM reporting.load_status')
  pass_if_ready "$answer"
  answer=$(ask REPORTING_READER reader "SELECT 'ready' AS status, u.* FROM reporting.database_use u")
  pass_if_ready "$answer"
  # Each of these must be refused. If one weren't, no journal data would change.
  while IFS= read -r sql; do
    answer=$(ask REPORTING_READER reader "$sql")
    # No such table, no privilege, read only, or no such procedure.
    if grep -qE '(ORA-|PLS-)?(00942|01031|41900|28194|00201)' <<<"$(errors_in "$answer")"; then echo "PASS  refused: $sql"
    else echo "FAIL  not refused: $sql" >&2; exit 1; fi
  done <<'SQL'
SELECT seq FROM reporting.journal_events WHERE 1 = 0
DELETE FROM reporting.load_status WHERE 1 = 0
DELETE FROM reporting.feed_loads WHERE 1 = 0
CREATE GLOBAL TEMPORARY TABLE reader_probe (n NUMBER)
BEGIN reporting.load_journal; END;
SQL
  exit 0
fi

printf 'ADMIN password (oci-reporting-admin in Bitwarden): ' >&2
IFS= read -rs password || true
printf '\n' >&2
[[ -n "$password" ]] || { echo "No password entered. Nothing was sent." >&2; exit 1; }

if [[ "$command" = app ]]; then
  printf 'Password for the report (save it in Bitwarden as oci-reporting-app; Return keeps the present one): ' >&2
  IFS= read -rs app_password || true
  printf '\n' >&2
  if [[ -n "$app_password" ]] && [[ ! "$app_password" =~ ^[[:print:]]{12,100}$ ]]; then
    echo "The report's password needs 12 to 100 ordinary characters. Nothing was sent." >&2; exit 1
  fi
  # The app is APEX 26.1 source, so an older APEX must be left alone.
  answer=$(ask ADMIN admin "SELECT CASE WHEN TO_NUMBER(REGEXP_SUBSTR(version_no, '^[0-9]+')) * 100
    + TO_NUMBER(REGEXP_SUBSTR(version_no, '[0-9]+', 1, 2)) >= 2601 THEN 'ready' ELSE 'APEX 26.1 or later is needed' END AS status,
    version_no AS apex_version FROM apex_release")
  pass_if_ready "$answer" >/dev/null
fi

sql=$(<"$root/infra/oci/reporting/$command.sql")
case "$command" in
  setup | prices | app)
    namespace=$(oci os ns get --query data --raw-output)
    [[ "$namespace" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "could not read the Object Storage namespace" >&2; exit 1; }
    feed="https://objectstorage.uk-london-1.oraclecloud.com/n/$namespace/b/platform-reporting-feed/o"
    sql=${sql//__FEED_URI__/$feed/journal/}
    sql=${sql//__PRICES_URI__/$feed/prices/}
    sql=${sql//__FACTS_URI__/$feed/facts/}
    # Together, so ADMIN's password is typed once.
    if [[ "$command" = prices ]]; then
      sweeps=$(<"$root/infra/oci/reporting/sweeps.sql")
      sweep_views=$(<"$root/infra/oci/reporting/sweep-views.sql")
      sweeps=${sweeps//__SWEEP_VIEWS__/"$sweep_views"}
      sweeps=${sweeps//__QUESTIONS_URI__/$feed/questions/}
      sql+=$'\n'$(<"$root/infra/oci/reporting/views.sql")$'\n'${sweeps//__RESULTS_URI__/${feed/reporting-feed/sweeps}/results/}
    elif [[ "$command" = app ]]; then
      workspace=$(<"$root/infra/oci/reporting/workspace.sql")
      quote="'"
      app_password=${app_password//$quote/$quote$quote}
      # `set define off` first: without it an & in the app or the password would be read as a variable.
      app_sql=$sql
      sql="set define off"$'\n'$(<"$root/infra/oci/reporting/views.sql")$'\n'
      sql+=$(<"$root/infra/oci/reporting/sweep-views.sql")$'\n'$app_sql$'\n'
      sql+=${workspace//__APP_PASSWORD__/"$app_password"}$'\n'$(<"$root/infra/oci/reporting/app-pages.sql")
    fi ;;
  reader)
    # 104 random bits, with the capital letter and digit Oracle insists on.
    reader_password="Rb1$(openssl rand -hex 13)"
    sql=${sql//__READER_PASSWORD__/$reader_password}$'\n'$(<"$root/infra/oci/reporting/views.sql") ;;
esac
answer=$(ask ADMIN admin "$sql")
unset password sql app_password workspace
pass_if_ready "$answer"

if [[ "$command" = reader ]]; then
  saved=$(printf '%s\n%s\n' "$host" "$reader_password" | "$root/scripts/new-secret.sh" reporting-db-reader 2>&1) || {
    printf '%s\nFAIL  the login exists but its password is not in Vault. Run this again.\n' "$saved" >&2
    exit 1
  }
  unset reader_password
  exec "$root/scripts/reporting-db.sh" check
fi
