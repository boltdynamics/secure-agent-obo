#!/usr/bin/env bash
# Remove everything deploy.sh created. Run this after the workshop to stop any charges.
set -uo pipefail
PROJECT_ID="${1:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${REGION:-australia-southeast1}"
MODEL_ARMOR_LOCATION="${MODEL_ARMOR_LOCATION:-asia-southeast1}"
echo "This deletes the Numbat demo from ${PROJECT_ID} (${REGION})."
read -r -p "Type the project id to confirm: " c; [[ "$c" == "$PROJECT_ID" ]] || { echo "aborted"; exit 1; }
gcloud config set project "$PROJECT_ID" >/dev/null 2>&1
for s in web agent bank auth; do gcloud run services delete "numbat-$s" --region "$REGION" --quiet; done
gcloud pubsub subscriptions delete numbat-budget-push --quiet
gcloud pubsub topics delete numbat-budget --quiet
gcloud logging sinks delete numbat-audit --quiet
gcloud logging metrics delete numbat_authz_denied --quiet
bq rm -r -f -d "${PROJECT_ID}:numbat_audit"
for s in numbat-signing-key numbat-agent-secret numbat-backoffice-secret; do gcloud secrets delete "$s" --quiet; done
CLOUDSDK_API_ENDPOINT_OVERRIDES_MODELARMOR="https://modelarmor.${MODEL_ARMOR_LOCATION}.rep.googleapis.com/" \
  gcloud model-armor templates delete numbat-shield --location "$MODEL_ARMOR_LOCATION" --quiet
gcloud firestore databases delete --database=numbat --quiet
gcloud artifacts repositories delete numbat --location "$REGION" --quiet
for s in auth bank agent web budget-push; do
  gcloud iam service-accounts delete "numbat-${s}@${PROJECT_ID}.iam.gserviceaccount.com" --quiet
done
echo "Done. If you set BILLING_ACCOUNT, delete the 'numbat-${PROJECT_ID}' budget in Billing > Budgets & alerts."
