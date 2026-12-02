#!/usr/bin/env bash
# Turn the agent's kill switch on or off by writing the Firestore document the agent checks.
#   ./scripts/kill-switch.sh on   |   ./scripts/kill-switch.sh off
# `off` also resets today's token usage for every customer (so nobody is left on a 429 user_budget).
set -euo pipefail
STATE="${1:?usage: kill-switch.sh on|off}"
PROJECT_ID="${2:-$(gcloud config get-value project 2>/dev/null)}"
DB="projects/${PROJECT_ID}/databases/numbat/documents"
API="https://firestore.googleapis.com/v1"
TOKEN="$(gcloud auth print-access-token)"

set_kill_switch() {
  local enabled="$1"
  curl -sf -X PATCH \
    -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" \
    "${API}/${DB}/guard_config/kill_switch" \
    -d "{\"fields\":{\"enabled\":{\"booleanValue\":${enabled}},\"reason\":{\"stringValue\":\"manual switch by $(gcloud config get-value account 2>/dev/null)\"}}}" >/dev/null
}

# Names of today's token counters (tok_<date>_<user> and tok_<date>_global). The upper bound uses
# a backtick, the character right after "_", so the range matches exactly the ids with that prefix.
todays_usage_docs() {
  local prefix="tok_$(date -u +%F)_"
  local col="${DB}/guard_counters"
  local ge="{\"fieldFilter\":{\"field\":{\"fieldPath\":\"__name__\"},\"op\":\"GREATER_THAN_OR_EQUAL\",\"value\":{\"referenceValue\":\"${col}/${prefix}\"}}}"
  local lt="{\"fieldFilter\":{\"field\":{\"fieldPath\":\"__name__\"},\"op\":\"LESS_THAN\",\"value\":{\"referenceValue\":\"${col}/${prefix%_}\`\"}}}"
  curl -sf -X POST \
    -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" \
    "${API}/${DB}:runQuery" \
    -d "{\"structuredQuery\":{\"from\":[{\"collectionId\":\"guard_counters\"}],\"where\":{\"compositeFilter\":{\"op\":\"AND\",\"filters\":[${ge},${lt}]}}}}" \
    | jq -r '.[].document.name // empty'
}

reset_usage() {
  local name count=0
  while read -r name; do
    curl -sf -X DELETE -H "Authorization: Bearer ${TOKEN}" "${API}/${name}" >/dev/null
    count=$((count + 1))
  done < <(todays_usage_docs)
  echo "Usage reset: ${count} counter(s) cleared for today."
}

if [[ "$STATE" == "on" ]]; then
  set_kill_switch true
else
  set_kill_switch false
fi
echo "Kill switch ${STATE}."
[[ "$STATE" == "off" ]] && reset_usage
exit 0
