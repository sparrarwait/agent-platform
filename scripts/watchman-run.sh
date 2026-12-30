#!/usr/bin/env bash
# Break-glass: run one shell command on the watchman through OCI Run Command
# (decision B58) and print its output. Run in OCI Cloud Shell.
#
#   ./scripts/watchman-run.sh 'systemctl --failed; journalctl -u heartbeat -n 50'
#
# No SSH and no inbound rule: the Oracle Cloud Agent fetches the command outbound.
# Every command is recorded in OCI Audit. Needs: oci CLI, jq.
set -euo pipefail

if [[ $# -ne 1 ]]; then echo "usage: $0 '<command>'" >&2; exit 2; fi
tenancy="${TF_VAR_tenancy_ocid:-${OCI_TENANCY:-}}"
if [[ -z "$tenancy" ]]; then echo "set TF_VAR_tenancy_ocid" >&2; exit 2; fi

comp=$(oci iam compartment list --compartment-id "$tenancy" --all \
  --query "data[?name=='agent-platform' && \"lifecycle-state\"=='ACTIVE'].id | [0]" --raw-output)
instance=$(oci compute instance list --compartment-id "$comp" --display-name watchman \
  --lifecycle-state RUNNING --query 'data[0].id' --raw-output)
if [[ -z "$instance" ]] || [[ "$instance" = "null" ]]; then echo "watchman is not running" >&2; exit 1; fi

content=$(jq -n --arg text "$1" \
  '{source: {sourceType: "TEXT", text: $text}, output: {outputType: "TEXT"}}')
command_id=$(oci instance-agent command create --compartment-id "$comp" \
  --target "{\"instanceId\": \"$instance\"}" --content "$content" \
  --timeout-in-seconds 300 --display-name "breakglass-$(date -u +%Y%m%dT%H%M%SZ)" \
  --query 'data.id' --raw-output)

for _ in $(seq 1 60); do
  result=$(oci instance-agent command-execution get --command-id "$command_id" \
    --instance-id "$instance" 2>/dev/null || true)
  state=$(echo "$result" | jq -r '.data."lifecycle-state" // "PENDING"')
  case "$state" in
    SUCCEEDED|FAILED|TIMED_OUT|CANCELED)
      echo "$result" | jq -r '.data.content.text // ""'
      echo "--- $state (exit $(echo "$result" | jq -r '.data.content."exit-code" // "?"'))" >&2
      [[ "$state" = "SUCCEEDED" ]]; exit $?
      ;;
  esac
  sleep 5
done
echo "no result after 5 minutes (command $command_id)" >&2
exit 1
