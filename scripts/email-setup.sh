#!/bin/bash
# Set up email and the Azure check in one go (B345, B348, B370). What isn't secret is read from a
# file you keep outside the repository, so it only asks for IDs, passwords and Microsoft's sign-in.
# It skips what is already set up, so it is safe to run again after a failure.
#   ./scripts/email-setup.sh [details file, else ~/Downloads/platform-details.txt] [--again]
set -eu
again=()
answers="$HOME/Downloads/platform-details.txt"
for arg in "$@"; do
  if [[ "$arg" == --again ]]; then again=(--again); else answers="$arg"; fi
done
[[ "$answers" == /* ]] || answers="$PWD/$answers"  # it is read from another folder below
if [[ ! -f "$answers" ]]; then
  echo "No details file at $answers. It holds one 'Label: value' per line, with these labels:" >&2
  printf '  %s\n' 'Test email address' 'Hotmail address' 'Gmail address' 'First name' 'Surname' 'Phone number' \
    'Backup phone number' 'Street' 'Town or village' 'County' 'Postcode' 'Oracle tenancy name' \
    'Home internet (public) address' "The watchman's private address" "The watchman's Tailscale address" >&2
  exit 1
fi
FORM_URL=https://www.oracle.com/a/ocom/docs/corporate/security-testing-request-form.pdf
# A copy of the blank form that the platform account can read. Your details go in by standard
# input, so no copy of them is made.
form=$(mktemp /tmp/oracle-form.XXXXXX)
trap 'rm -f "$form"' EXIT
curl --fail --silent --show-error --location --proto '=https' --output "$form" "$FORM_URL" ||
  { echo "Couldn't download Oracle's form from $FORM_URL. Try again in a minute." >&2; exit 1; }
chmod 644 "$form"
full_name=$(id -F 2>/dev/null || true)
(
  cd /opt/agent-platform/lib
  sudo -u platform /opt/agent-platform/venv/bin/python -E -s -m agent_platform.host.mailgate setup \
    --keys /Users/platform/agents/mailgate/keys --private /Users/platform/data/notice --form "$form" \
    --full-name "$full_name" ${again[@]+"${again[@]}"} < "$answers"
)
"$(dirname "$0")/azure-watch.sh" ${again[@]+"${again[@]}"}
echo "Done. You can now delete $answers."
