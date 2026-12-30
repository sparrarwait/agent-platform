#!/bin/bash
# Set up email and the Azure check in one go (B345, B348, B370). What isn't secret is read from a
# file you keep outside the repository, so you only type IDs and a password, and sign in to Microsoft.
# It skips what is already set up, so it is safe to run again after a failure.
#   ./scripts/email-setup.sh [details file, else ~/Downloads/platform-details.txt] [--again]
#
# It answers the installed commands' questions for you, so it needs no install of its own.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
again=""
answers="$HOME/Downloads/platform-details.txt"
for arg in "$@"; do
  if [[ "$arg" == --again ]]; then again=yes; else answers="$arg"; fi
done
[[ -f "$answers" ]] || { echo "No details file at $answers. Save platform-details.txt there, or give its path." >&2; exit 1; }

value() { sed -n "s/^$1:[[:space:]]*//p" "$answers" | tr -d '\r' | sed 's/[[:space:]]*$//' | head -n 1; }
has() { [[ -z "$again" ]] && sudo -u platform test -f "$1"; }

# The full name on this Mac, unless the file says otherwise.
full_name=$(id -F 2>/dev/null || true)
first=$(value 'First name')
surname=$(value 'Surname')
if [[ "$full_name" == *' '* ]]; then
  first=${first:-${full_name%% *}}
  surname=${surname:-${full_name##* }}
fi
home_ip=$(value 'Home internet (public) address')
[[ -n "$home_ip" ]] || home_ip=$(curl --fail --silent --max-time 15 --proto '=https' https://checkip.amazonaws.com || true)
phone=$(value 'Phone number')
backup=$(value 'Backup phone number')
street=$(value 'Street')
town=$(value 'Town or village')
county=$(value 'County')
postcode=$(value 'Postcode')
tenancy=$(value 'Oracle tenancy name')
private_ip=$(value "The watchman's private address")
tailnet_ip=$(value "The watchman's Tailscale address")
test_address=$(value 'Test email address')
hotmail=$(value 'Hotmail address')
gmail=$(value 'Gmail address')

# Everything missing is named at once, before anything is asked for.
missing=""
need() { [[ -n "$2" ]] || missing="$missing\n  $1"; }
need 'First name' "$first"
need 'Surname' "$surname"
need 'Phone number' "$phone"
need 'Street' "$street"
need 'Town or village' "$town"
need 'County' "$county"
need 'Postcode' "$postcode"
need 'Oracle tenancy name' "$tenancy"
need 'Home internet (public) address' "$home_ip"
need "The watchman's private address" "$private_ip"
need "The watchman's Tailscale address" "$tailnet_ip"
need 'Test email address' "$test_address"
need 'Hotmail address' "$hotmail"
[[ -z "$missing" ]] || { printf 'Nothing was changed. Fill in these lines of %s:%b\n' "$answers" "$missing" >&2; exit 1; }

keys=/Users/platform/agents/mailgate/keys

echo "1 of 5: your details for Oracle's form"
# One answer a line, in the order the installed command asks (agent_platform.pages.notice.PRIVATE).
printf '%s\n' "$first" "$surname" "$phone" "$backup" "$street" "$town" "$county" "$postcode" "$hotmail" \
  "$tenancy" "$home_ip" "$private_ip" "$tailnet_ip" | "$here/mail-account.sh" details | grep -o 'PASS.*'

echo "2 of 5: the address for test emails"
if has "$keys/owner.json"; then
  echo "Already set up."
else
  printf '%s\n' "$test_address" | "$here/mail-account.sh" owner | grep -o 'PASS.*'
fi

echo "3 of 5: Hotmail"
if has "$keys/outlook.json"; then
  echo "Already set up."
else
  echo 'Type the Application (client) ID of "Platform mail". It is at portal.azure.com, Microsoft Entra ID,'
  read -r -p 'App registrations, Platform mail: ' client_id
  echo "(Skip over the two questions on the next line, they are answered. Then do what Microsoft says.)"
  printf '%s\n' "$hotmail" "$client_id" | "$here/mail-account.sh" outlook
fi

echo "4 of 5: Gmail"
if has "$keys/gmail.json"; then
  echo "Already set up."
elif [[ -z "$gmail" ]]; then
  echo "Skipped: the details file has no Gmail address."
else
  echo "Type the Gmail app password from Bitwarden. Nothing shows as you type."
  printf '%s\n' "$gmail" | "$here/mail-account.sh" gmail
fi

echo "5 of 5: the Azure check"
if has /Users/platform/data/azure/watch.json; then
  echo "Already set up."
else
  echo 'It asks for three things you saved in Bitwarden for "Platform watch".'
  "$here/azure-watch.sh"
fi
echo "Done. You can now delete $answers."
