#!/usr/bin/env bash
# Turn the reporting app's source, apex/, into the SQL that installs it (decisions B124 and B177).
#
#   ./scripts/build-reporting-app.sh           write infra/oci/reporting/app-pages.sql
#   ./scripts/build-reporting-app.sh --check   fail if that file is not what apex/ gives (CI)
#
# Run it after any change to apex/, and commit both. It doesn't need the database, and the Mac
# never runs it: scripts/reporting-db.sh app sends the finished file.
# Needs: Java 17 or later, curl, unzip. SQLcl is downloaded once into .tools and checked.
set -euo pipefail

SQLCL_VERSION="26.3.2.330.1443"
SQLCL_SHA256="3b808a192e86b1bba07c9d80c7378c555c6150f72cfe65a7ec3403a873e5bf69"

root=$(cd "$(dirname "$0")/.." && pwd)
out="$root/infra/oci/reporting/app-pages.sql"
sqlcl="$root/.tools/sqlcl-$SQLCL_VERSION"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

if [[ ! -d "$sqlcl" ]]; then
  curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "$work/sqlcl.zip" \
    "https://download.oracle.com/otn_software/java/sqldeveloper/sqlcl-$SQLCL_VERSION.zip"
  echo "$SQLCL_SHA256  $work/sqlcl.zip" | shasum -a 256 --check --quiet
  unzip -q "$work/sqlcl.zip" -d "$work"
  mkdir -p "$root/.tools"
  mv "$work/sqlcl" "$sqlcl"
fi

version=$(sed -n 's/.*"mmdVersion" *: *"\([^"]*\)".*/\1/p' "$root/apex/.apex/apexlang.json")
java -cp "$sqlcl/lib/*:$sqlcl/lib/ext/*" "$root/scripts/CompileReportingApp.java" "$root/apex" "$version" \
  >"$work/app.sql" 2>"$work/compile.log" &
compiling=$!
checked=$(printf 'apex validate -input %s\nexit\n' "$root/apex" | bash "$sqlcl/bin/sql" -S /nolog 2>&1)
grep -q "Validation successful" <<<"$checked" || { printf 'FAIL  apex/ is not valid:\n%s\n' "$checked" >&2; exit 1; }
wait "$compiling" || { cat "$work/compile.log" >&2; echo "FAIL  apex/ did not compile" >&2; exit 1; }
{
  cat <<'SQL'
-- Made from apex/ by scripts/build-reporting-app.sh. Don't edit it: CI checks that the two match.
set define off
BEGIN
  apex_application_install.set_workspace('REPORTING');
  apex_application_install.set_application_id(100);
  apex_application_install.set_schema('REPORTING_APP');
END;
/
SQL
  # The database's web address takes SQL and `set define`, but not SQL*Plus's other settings.
  grep -vE '^(whenever sqlerror|set (define|verify)) ' "$work/app.sql"
  cat <<'SQL'

SELECT CASE WHEN COUNT(*) = 1 THEN 'ready' ELSE 'not ready' END AS status, MAX(pages) AS pages
  FROM apex_applications WHERE application_id = 100 AND owner = 'REPORTING_APP';
SQL
} >"$work/app-pages.sql"

if [[ "${1:-}" = --check ]]; then
  cmp "$work/app-pages.sql" "$out" || { echo "FAIL  run scripts/build-reporting-app.sh and commit app-pages.sql" >&2; exit 1; }
  echo "PASS  app-pages.sql matches apex/"
else
  mv "$work/app-pages.sql" "$out"
  echo "PASS  wrote ${out#"$root"/}"
fi
