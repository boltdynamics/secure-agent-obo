#!/usr/bin/env bash
# Switch Model Armor between blocking and monitoring without a full redeploy (about 30 seconds).
#   ./scripts/model-armor-mode.sh monitor   # log matches, let requests through
#   ./scripts/model-armor-mode.sh enforce   # block matches (default)
set -euo pipefail
MODE="${1:?usage: model-armor-mode.sh enforce|monitor}"
[[ "$MODE" == "enforce" || "$MODE" == "monitor" ]] || { echo "mode must be enforce or monitor"; exit 1; }
PROJECT_ID="${2:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${REGION:-$(gcloud run services list --project "$PROJECT_ID" --filter='metadata.name=numbat-agent' --format='value(region)' 2>/dev/null | head -1)}"
[[ -n "$REGION" ]] || { echo "numbat-agent not found in $PROJECT_ID. Set REGION=..."; exit 1; }
gcloud run services update numbat-agent --project "$PROJECT_ID" --region "$REGION" \
  --update-env-vars "MODEL_ARMOR_MODE=${MODE}" --quiet >/dev/null
echo "Model Armor is now in ${MODE} mode on numbat-agent (${REGION})."
