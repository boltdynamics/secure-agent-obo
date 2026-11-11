#!/usr/bin/env bash
# Publish a fake Cloud Billing budget notification (cost over budget) to the budget topic.
# The agent receives it via authenticated Pub/Sub push and turns on its kill switch.
set -euo pipefail
PROJECT_ID="${1:-$(gcloud config get-value project 2>/dev/null)}"
gcloud pubsub topics publish numbat-budget --project "$PROJECT_ID" \
  --message='{"budgetDisplayName":"numbat-demo","costAmount":25.00,"budgetAmount":20.00,"currencyCode":"AUD"}'
echo "Published. Within a few seconds the assistant should reply '503 kill_switch'. Undo with ./scripts/kill-switch.sh off"
