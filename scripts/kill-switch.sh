#!/usr/bin/env bash
# Turn the agent's kill switch on or off by writing the Firestore document the agent checks.
#   ./scripts/kill-switch.sh on   |   ./scripts/kill-switch.sh off
set -euo pipefail
STATE="${1:?usage: kill-switch.sh on|off}"
PROJECT_ID="${2:-$(gcloud config get-value project 2>/dev/null)}"
ENABLED=false; [[ "$STATE" == "on" ]] && ENABLED=true
curl -sf -X PATCH \
  -H "Authorization: Bearer $(gcloud auth print-access-token)" -H "Content-Type: application/json" \
  "https://firestore.googleapis.com/v1/projects/${PROJECT_ID}/databases/numbat/documents/guard_config/kill_switch" \
  -d "{\"fields\":{\"enabled\":{\"booleanValue\":${ENABLED}},\"reason\":{\"stringValue\":\"manual switch by $(gcloud config get-value account 2>/dev/null)\"}}}" >/dev/null
echo "Kill switch ${STATE}."
