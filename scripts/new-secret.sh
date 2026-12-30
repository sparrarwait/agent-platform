#!/usr/bin/env bash
# Put one of the platform's secrets into OCI Vault, or replace it (setup step 10, B5).
#
#   ./scripts/new-secret.sh mac-telegram-alerts
#
# Run it from your admin account after `oci session authenticate`. It asks for each part,
# shows nothing while you paste, checks the shape before anything is sent, and never puts a
# value on a command line, in a file or in shell history.
# Needs: oci CLI, jq, tofu.
set -euo pipefail

usage() {
  cat >&2 <<'TXT'
usage: scripts/new-secret.sh <name>
  mac-telegram-alerts         the Mac's own Telegram bot (token and chat ID)
  telegram-alerts             the watchman's Telegram bot (token and chat ID)
  anthropic-platform          the Claude API key, from a workspace with a $5 limit
  t212-demo-api               the Trading 212 Practice key (key and secret)
  tailscale-watchman-authkey  the watchman's one-off Tailscale key, tag:watchman
  tiingo-api                  the Tiingo key, from a free account
  reporting-db-reader         made by scripts/reporting-db.sh reader, not by hand
TXT
  exit 2
}
[[ $# -eq 1 ]] || usage
name="$1"

ask() {  # prompt, extended regex for the whole value, what it should look like; sets $answer
  printf '%s: ' "$1" >&2
  IFS= read -rs answer || true
  printf '\n' >&2
  # Pasting often brings a space or a carriage return along.
  answer=$(printf '%s' "$answer" | tr -d '[:space:]')
  if ! [[ "$answer" =~ $2 ]]; then
    echo "That doesn't look right: expected $3. Nothing was saved." >&2
    exit 1
  fi
}

# macOS allows a repeat count of at most 255.
# Every pattern below excludes quotes and backslashes, so the values are safe inside JSON.
case "$name" in
  mac-telegram-alerts | telegram-alerts)
    ask "Bot token from @BotFather" '^[0-9]{5,15}:[A-Za-z0-9_-]{30,64}$' "digits, a colon, then letters and numbers"
    token="$answer"
    ask "Your chat ID" '^-?[0-9]{1,20}$' "a number"
    value="{\"token\":\"$token\",\"chat_id\":\"$answer\"}" ;;
  anthropic-platform)
    ask "Claude API key" '^sk-ant-[A-Za-z0-9_-]{20,200}$' "a key starting sk-ant-"
    value="$answer" ;;
  t212-demo-api)
    ask "Trading 212 Practice API key" '^[A-Za-z0-9_+/=.-]{8,255}$' "letters and numbers, at least 8"
    api_key="$answer"
    ask "Trading 212 Practice API secret" '^[A-Za-z0-9_+/=.-]{8,255}$' "letters and numbers, at least 8"
    value="{\"api_key\":\"$api_key\",\"api_secret\":\"$answer\"}" ;;
  tailscale-watchman-authkey)
    ask "Tailscale auth key" '^tskey-auth-[A-Za-z0-9-]{10,200}$' "a key starting tskey-auth-"
    value="$answer" ;;
  tiingo-api)
    ask "Tiingo API token" '^[A-Za-z0-9]{20,80}$' "letters and numbers, at least 20"
    value="$answer" ;;
  reporting-db-reader)
    ask "Reporting database host" '^[A-Za-z0-9.-]+\.oraclecloudapps\.com$' "a name ending .oraclecloudapps.com"
    host="$answer"
    ask "Read-only password" '^[A-Za-z0-9]{12,30}$' "12 to 30 letters and numbers"
    value="{\"host\":\"$host\",\"password\":\"$answer\"}" ;;
  *) usage ;;
esac
content=$(printf '%s' "$value" | base64 | tr -d '\n')
unset value token api_key answer

oci_dir="$(cd "$(dirname "$0")/.." && pwd)/infra/oci"
comp=$(tofu -chdir="$oci_dir" output -raw compartment_id)
vault=$(tofu -chdir="$oci_dir" output -raw vault_id)

# The CLI prints nothing, or "null", when there is no such secret.
existing=$(oci vault secret list --compartment-id "$comp" --vault-id "$vault" --name "$name" \
  --lifecycle-state ACTIVE --query 'data[0].id' --raw-output)

# The CLI reads the request from standard input, so the value never shows in the process list.
if [[ -n "$existing" ]] && [[ "$existing" != "null" ]]; then
  printf '{"secretId":"%s","secretContentContent":"%s"}' "$existing" "$content" \
    | oci vault secret update-base64 --from-json file:///dev/stdin --force >/dev/null
  echo "Replaced $name. Revoke the old value where it came from."
else
  endpoint=$(oci kms management vault get --vault-id "$vault" --query 'data."management-endpoint"' --raw-output)
  key=$(oci kms management key list --compartment-id "$comp" --endpoint "$endpoint" \
    --query "data[?\"display-name\"=='platform-master' && \"lifecycle-state\"=='ENABLED'].id | [0]" --raw-output)
  if [[ -z "$key" ]] || [[ "$key" = "null" ]]; then
    echo "can't find the master key platform-master" >&2
    exit 1
  fi
  printf '{"compartmentId":"%s","vaultId":"%s","keyId":"%s","secretName":"%s","secretContentContent":"%s"}' \
    "$comp" "$vault" "$key" "$name" "$content" \
    | oci vault secret create-base64 --from-json file:///dev/stdin >/dev/null
  echo "Created $name."
fi
