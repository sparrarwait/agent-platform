#!/usr/bin/env bash
# Fetch the Telegram alert credentials ({"token": "...", "chat_id": "..."})
# from OCI Vault using the watchman's instance identity. Root-only file.
set -euo pipefail
umask 077
/opt/oci-cli/bin/oci secrets secret-bundle get-secret-bundle-by-name \
  --auth instance_principal --vault-id "$VAULT_ID" --secret-name telegram-alerts \
  | jq -r '.data."secret-bundle-content".content' | base64 -d > /etc/heartbeat/telegram.json.tmp
jq -e 'has("token") and has("chat_id")' /etc/heartbeat/telegram.json.tmp > /dev/null
mv /etc/heartbeat/telegram.json.tmp /etc/heartbeat/telegram.json
