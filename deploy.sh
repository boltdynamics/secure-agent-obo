#!/usr/bin/env bash
# Deploy the Numbat Bank secure-agent demo into YOUR Google Cloud project.
#
#   ./deploy.sh                      # uses the current gcloud project
#   ./deploy.sh my-project-id        # or name it
#
# Optional environment variables:
#   REGION=us-central1        Cloud Run, Firestore, Artifact Registry, BigQuery
#   MODEL=gemini-3.1-flash-lite        Gemini model on Vertex AI (global endpoint); lowest-cost Gemini
#   MODEL_ARMOR_LOCATION=us-central1   set to "off" to skip Model Armor
#   MODEL_ARMOR_MODE=enforce           "monitor" logs Model Armor matches but lets requests through
#   MODEL_ARMOR_PI_CONFIDENCE=medium-and-above   prompt-injection threshold: low-and-above | medium-and-above | high
#   ENABLE_UNSAFE_DEMO=true            demo switches: the shared admin secret and the "Relax Model Armor" box
#   USE_CLOUD_BUILD=true               build the image with Cloud Build (default); "false" builds with local Docker
#   BILLING_ACCOUNT=XXXXXX-XXXXXX-XXXXXX   create a billing budget wired to the kill switch
#   BUDGET_AMOUNT=20                   budget amount in your billing account's currency
#   RATE_LIMIT_PER_MINUTE=10  USER_DAILY_TOKEN_BUDGET=50000  GLOBAL_DAILY_TOKEN_BUDGET=2000000
#
# Safe to re-run: every step creates-if-missing and Cloud Run deploys a new revision.
set -euo pipefail
cd "$(dirname "$0")"

PROJECT_ID="${1:-${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}}"
REGION="${REGION:-us-central1}"
MODEL="${MODEL:-gemini-3.1-flash-lite}"
MODEL_ARMOR_LOCATION="${MODEL_ARMOR_LOCATION:-us-central1}"
MODEL_ARMOR_MODE="${MODEL_ARMOR_MODE:-enforce}"
MODEL_ARMOR_PI_CONFIDENCE="${MODEL_ARMOR_PI_CONFIDENCE:-medium-and-above}"
ENABLE_UNSAFE_DEMO="${ENABLE_UNSAFE_DEMO:-true}"
BUDGET_AMOUNT="${BUDGET_AMOUNT:-20}"
RATE_LIMIT_PER_MINUTE="${RATE_LIMIT_PER_MINUTE:-10}"
USER_DAILY_TOKEN_BUDGET="${USER_DAILY_TOKEN_BUDGET:-50000}"
GLOBAL_DAILY_TOKEN_BUDGET="${GLOBAL_DAILY_TOKEN_BUDGET:-2000000}"
TAG="${TAG:-$(git rev-parse --short HEAD 2>/dev/null || date +%s)}"

PREFIX=numbat
REPO=numbat
DB=numbat
TOPIC=numbat-budget
DATASET=numbat_audit
ARMOR_TEMPLATE=numbat-shield

bold() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
ok()   { printf '    \033[32m✓\033[0m %s\n' "$*"; }
die()  { printf '\033[31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

# ------------------------------------------------------------------ 0. Preflight
# "Open in Cloud Shell" on a non-Google repo starts a temporary Cloud Shell with no credentials,
# so sign in first if needed. --update-adc also gives tools such as Antigravity the same login.
if [[ -z "$(gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null)" ]]; then
  [[ -t 0 ]] || die "gcloud is not signed in. Run: gcloud auth login --update-adc"
  echo "gcloud is not signed in (normal after 'Open in Cloud Shell'). Opening sign-in..."
  gcloud auth login --update-adc
fi
if [[ -z "$PROJECT_ID" ]]; then
  [[ -t 0 ]] || die "No project. Run: ./deploy.sh <project-id>"
  echo "Your projects:"; gcloud projects list --format='table(projectId,name)' --limit=20
  read -r -p "Project ID to deploy into: " PROJECT_ID
  [[ -n "$PROJECT_ID" ]] || die "No project. Run: ./deploy.sh <project-id>"
fi
for tool in gcloud bq openssl curl; do command -v "$tool" >/dev/null || die "$tool is missing (it is preinstalled in Cloud Shell)"; done
gcloud config set project "$PROJECT_ID" >/dev/null \
  || die "Can't set project $PROJECT_ID. If the error above mentions invalid_grant, run: gcloud auth login --update-adc"
if [[ "$(gcloud billing projects describe "$PROJECT_ID" --format='value(billingEnabled)' 2>/dev/null)" == "False" ]]; then
  die "Billing is not enabled on $PROJECT_ID. Link a billing account (or your workshop credits) first."
fi
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')" \
  || die "Can't read project $PROJECT_ID. Is billing enabled and are you an Owner?"

# Cloud Run URLs are deterministic: https://SERVICE-PROJECT_NUMBER.REGION.run.app
url() { echo "https://${PREFIX}-$1-${PROJECT_NUMBER}.${REGION}.run.app"; }
AUTH_URL="$(url auth)"; BANK_URL="$(url bank)"; AGENT_URL="$(url agent)"; WEB_URL="$(url web)"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/numbat:${TAG}"
sa() { echo "${PREFIX}-$1@${PROJECT_ID}.iam.gserviceaccount.com"; }

echo "Project:  $PROJECT_ID ($PROJECT_NUMBER)"
echo "Region:   $REGION"
echo "Model:    $MODEL"
echo "Image:    $IMAGE"

# ------------------------------------------------------------------ 1. APIs
bold "Enabling APIs (first run takes a minute or two)"
APIS=(run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com aiplatform.googleapis.com
      firestore.googleapis.com secretmanager.googleapis.com iam.googleapis.com iamcredentials.googleapis.com
      logging.googleapis.com bigquery.googleapis.com pubsub.googleapis.com)
[[ "$MODEL_ARMOR_LOCATION" != "off" ]] && APIS+=(modelarmor.googleapis.com)
[[ -n "${BILLING_ACCOUNT:-}" ]] && APIS+=(billingbudgets.googleapis.com)
gcloud services enable "${APIS[@]}"
ok "APIs enabled"

# ------------------------------------------------------------------ 2. Image
bold "Building the container image"
if ! gcloud artifacts repositories describe "$REPO" --location "$REGION" >/dev/null 2>&1; then
  gcloud artifacts repositories create "$REPO" --repository-format=docker --location "$REGION" \
    --description="Numbat Bank workshop images" --quiet
fi
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1 && [[ "${USE_CLOUD_BUILD:-true}" == "false" ]]; then
  gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet >/dev/null 2>&1
  docker build --platform linux/amd64 -t "$IMAGE" .
  docker push "$IMAGE"
else
  gcloud builds submit --tag "$IMAGE" --region "$REGION" .
fi
ok "Pushed $IMAGE"

# ------------------------------------------------------------------ 3. Data + identities
bold "Firestore, service accounts and least-privilege IAM"
if ! gcloud firestore databases describe --database="$DB" >/dev/null 2>&1; then
  gcloud firestore databases create --database="$DB" --location="$REGION" --type=firestore-native --quiet
fi
ok "Firestore database '$DB'"

for s in auth bank agent web budget-push; do
  if ! gcloud iam service-accounts describe "$(sa "$s")" >/dev/null 2>&1; then
    gcloud iam service-accounts create "${PREFIX}-${s}" --display-name="Numbat ${s} (workshop)" --quiet
  fi
done
sleep 5  # new service accounts take a moment to become usable in IAM policies

grant() { # grant <sa-name> <role>
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$(sa "$1")" --role="$2" \
    --condition=None --quiet >/dev/null
  ok "$1 -> $2"
}
grant agent roles/aiplatform.user        # call Gemini
grant agent roles/datastore.user         # rate limits, budgets, kill switch
grant bank  roles/datastore.user         # bank data
[[ "$MODEL_ARMOR_LOCATION" != "off" ]] && grant agent roles/modelarmor.user
# auth and web need no project roles at all

# ------------------------------------------------------------------ 4. Secrets
bold "Secrets"
secret() { # secret <name> <generator-command>
  if ! gcloud secrets describe "$1" >/dev/null 2>&1; then
    eval "$2" | gcloud secrets create "$1" --data-file=- --replication-policy=automatic --quiet >/dev/null
    ok "created $1"
  else
    ok "$1 exists"
  fi
}
access() { # access <secret> <sa-name>
  gcloud secrets add-iam-policy-binding "$1" --member="serviceAccount:$(sa "$2")" \
    --role=roles/secretmanager.secretAccessor --condition=None --quiet >/dev/null
}
secret numbat-signing-key      "openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 2>/dev/null"
secret numbat-agent-secret     "openssl rand -base64 32 | tr -d '\n'"
secret numbat-backoffice-secret "openssl rand -base64 32 | tr -d '\n'"
access numbat-signing-key auth
access numbat-agent-secret auth
access numbat-agent-secret agent
access numbat-backoffice-secret auth
if [[ "$ENABLE_UNSAFE_DEMO" == "true" ]]; then
  access numbat-backoffice-secret agent
  ok "UNSAFE DEMO ON: agent can read the back-office admin secret"
else
  gcloud secrets remove-iam-policy-binding numbat-backoffice-secret --member="serviceAccount:$(sa agent)" \
    --role=roles/secretmanager.secretAccessor --quiet >/dev/null 2>&1 || true
  ok "unsafe demo off: agent cannot read the back-office secret"
fi

# ------------------------------------------------------------------ 5. Model Armor
ARMOR_NAME=""
if [[ "$MODEL_ARMOR_LOCATION" != "off" ]]; then
  bold "Model Armor template ($MODEL_ARMOR_LOCATION)"
  export CLOUDSDK_API_ENDPOINT_OVERRIDES_MODELARMOR="https://modelarmor.${MODEL_ARMOR_LOCATION}.rep.googleapis.com/"
  # Limited-support regions (data-residency mode) reject the Malicious URI filter, so only request it elsewhere.
  # https://docs.cloud.google.com/model-armor/feature-availability-by-region
  URI_FILTER=(--malicious-uri-filter-settings-enforcement=enabled)
  case "$MODEL_ARMOR_LOCATION" in
    asia-*|australia-*|northamerica-*|southamerica-*|europe-west2)
      URI_FILTER=(); echo "    (no Malicious URI filter: not supported in $MODEL_ARMOR_LOCATION)" ;;
  esac
  if ! gcloud model-armor templates describe "$ARMOR_TEMPLATE" --location="$MODEL_ARMOR_LOCATION" >/dev/null 2>&1; then
    # ${arr[@]+...} keeps an empty array from tripping `set -u` on macOS's bash 3.2
    gcloud model-armor templates create "$ARMOR_TEMPLATE" --location="$MODEL_ARMOR_LOCATION" \
      --rai-settings-filters='[{"filterType":"HATE_SPEECH","confidenceLevel":"MEDIUM_AND_ABOVE"},{"filterType":"HARASSMENT","confidenceLevel":"MEDIUM_AND_ABOVE"},{"filterType":"DANGEROUS","confidenceLevel":"MEDIUM_AND_ABOVE"},{"filterType":"SEXUALLY_EXPLICIT","confidenceLevel":"MEDIUM_AND_ABOVE"}]' \
      --pi-and-jailbreak-filter-settings-enforcement=enabled \
      --pi-and-jailbreak-filter-settings-confidence-level="$MODEL_ARMOR_PI_CONFIDENCE" \
      ${URI_FILTER[@]+"${URI_FILTER[@]}"} \
      --basic-config-filter-enforcement=enabled --quiet \
      || echo "    ! Model Armor template not created (older gcloud? try: gcloud components update)."
  else
    # Re-runs apply the current prompt-injection threshold to the existing template
    gcloud model-armor templates update "$ARMOR_TEMPLATE" --location="$MODEL_ARMOR_LOCATION" \
      --pi-and-jailbreak-filter-settings-enforcement=enabled \
      --pi-and-jailbreak-filter-settings-confidence-level="$MODEL_ARMOR_PI_CONFIDENCE" --quiet >/dev/null \
      || echo "    ! Could not update the Model Armor template; keeping its current settings."
  fi
  # Only wire the template into the agent if it really exists; otherwise run without Model Armor
  if gcloud model-armor templates describe "$ARMOR_TEMPLATE" --location="$MODEL_ARMOR_LOCATION" >/dev/null 2>&1; then
    ARMOR_NAME="projects/${PROJECT_ID}/locations/${MODEL_ARMOR_LOCATION}/templates/${ARMOR_TEMPLATE}"
    ok "$ARMOR_NAME (mode: ${MODEL_ARMOR_MODE}, prompt injection: ${MODEL_ARMOR_PI_CONFIDENCE})"
  else
    echo "    ! Model Armor template missing. The agent will run WITHOUT Model Armor."
  fi
  unset CLOUDSDK_API_ENDPOINT_OVERRIDES_MODELARMOR
fi

# ------------------------------------------------------------------ 6. Cloud Run
bold "Deploying Cloud Run services"
COMMON_ENV="AUTH_URL=${AUTH_URL},BANK_URL=${BANK_URL},AGENT_URL=${AGENT_URL},WEB_URL=${WEB_URL},GOOGLE_CLOUD_PROJECT=${PROJECT_ID}"

deploy() { # deploy <name> <module> <extra-env> <flags...>  (retries for IAM propagation)
  local name="$1" module="$2" env="$3"; shift 3
  for attempt in 1 2 3; do
    if gcloud run deploy "${PREFIX}-${name}" --image "$IMAGE" --region "$REGION" --quiet \
        --service-account "$(sa "$name")" --cpu 1 --cpu-boost --min-instances 0 \
        --labels "app=numbat,workshop=secure-agent-obo" \
        --set-env-vars "SERVICE=${module},${COMMON_ENV}${env:+,$env}" "$@" >/dev/null; then
      ok "${PREFIX}-${name} -> $(url "$name")"; return 0
    fi
    echo "    retrying in 15s (attempt ${attempt}; IAM changes can take a moment to propagate)..."; sleep 15
  done
  die "deploy of ${PREFIX}-${name} failed"
}

deploy auth auth_server "" --allow-unauthenticated --memory 512Mi --max-instances 3 --concurrency 80 \
  --set-secrets "SIGNING_KEY_PEM=numbat-signing-key:latest,AGENT_CLIENT_SECRET=numbat-agent-secret:latest,BACKOFFICE_CLIENT_SECRET=numbat-backoffice-secret:latest"

# Bank API: NOT public. Only the agent's service account may invoke it.
deploy bank bank_api "STORE=firestore,FIRESTORE_DATABASE=${DB}" \
  --no-allow-unauthenticated --memory 512Mi --max-instances 3 --concurrency 80
gcloud run services add-iam-policy-binding "${PREFIX}-bank" --region "$REGION" \
  --member="serviceAccount:$(sa agent)" --role=roles/run.invoker --quiet >/dev/null
ok "only $(sa agent) can invoke the bank API"

AGENT_SECRETS="AGENT_CLIENT_SECRET=numbat-agent-secret:latest"
[[ "$ENABLE_UNSAFE_DEMO" == "true" ]] && AGENT_SECRETS+=",BACKOFFICE_CLIENT_SECRET=numbat-backoffice-secret:latest"
AGENT_ENV="STORE=firestore,FIRESTORE_DATABASE=${DB},BANK_REQUIRES_IAM=true,MODEL=${MODEL}"
AGENT_ENV+=",GOOGLE_GENAI_USE_VERTEXAI=TRUE,GOOGLE_CLOUD_LOCATION=global,ALLOW_UNSAFE_ADMIN_MODE=${ENABLE_UNSAFE_DEMO},ALLOW_MODEL_ARMOR_RELAX=${ENABLE_UNSAFE_DEMO}"
AGENT_ENV+=",RATE_LIMIT_PER_MINUTE=${RATE_LIMIT_PER_MINUTE},USER_DAILY_TOKEN_BUDGET=${USER_DAILY_TOKEN_BUDGET}"
AGENT_ENV+=",GLOBAL_DAILY_TOKEN_BUDGET=${GLOBAL_DAILY_TOKEN_BUDGET},BUDGET_PUSH_SA=$(sa budget-push)"
[[ -n "$ARMOR_NAME" ]] && AGENT_ENV+=",MODEL_ARMOR_TEMPLATE=${ARMOR_NAME},MODEL_ARMOR_MODE=${MODEL_ARMOR_MODE}"
# --set-secrets replaces the full list, so turning the unsafe demo off really removes the admin secret
deploy agent agent "$AGENT_ENV" --allow-unauthenticated --memory 1Gi --max-instances 5 --concurrency 20 \
  --timeout 120 --session-affinity --set-secrets "$AGENT_SECRETS"

deploy web web "" --allow-unauthenticated --memory 256Mi --max-instances 2 --concurrency 200

# ------------------------------------------------------------------ 7. Governance: audit trail
bold "Audit trail: Cloud Logging -> BigQuery"
if ! bq --location="$REGION" show "${PROJECT_ID}:${DATASET}" >/dev/null 2>&1; then
  bq --location="$REGION" mk --dataset --description "Numbat agent audit log" "${PROJECT_ID}:${DATASET}" >/dev/null
fi
FILTER='resource.type="cloud_run_revision" AND jsonPayload.audit=true'
if ! gcloud logging sinks describe numbat-audit >/dev/null 2>&1; then
  gcloud logging sinks create numbat-audit "bigquery.googleapis.com/projects/${PROJECT_ID}/datasets/${DATASET}" \
    --log-filter="$FILTER" --use-partitioned-tables --quiet
fi
WRITER="$(gcloud logging sinks describe numbat-audit --format='value(writerIdentity)')"
# SQL GRANT instead of `bq add-iam-policy-binding`, which fails with "requires allowlisting". GRANT is idempotent.
bq --location="$REGION" query --use_legacy_sql=false --project_id="$PROJECT_ID" \
  "GRANT \`roles/bigquery.dataEditor\` ON SCHEMA \`${PROJECT_ID}.${DATASET}\` TO '${WRITER}'" >/dev/null \
  || die "Could not let the log sink write to ${DATASET}"
ok "sink numbat-audit -> ${DATASET} (tables appear after the first audited request)"
if ! gcloud logging metrics describe numbat_authz_denied >/dev/null 2>&1; then
  gcloud logging metrics create numbat_authz_denied --description="Bank API denied an agent request" \
    --log-filter='jsonPayload.event="authz_denied"' --quiet >/dev/null
fi
ok "log-based metric numbat_authz_denied"

# ------------------------------------------------------------------ 8. Cost control: budget -> kill switch
bold "Cost control: budget alerts -> Pub/Sub -> agent kill switch"
gcloud pubsub topics describe "$TOPIC" >/dev/null 2>&1 || gcloud pubsub topics create "$TOPIC" --quiet >/dev/null
gcloud iam service-accounts add-iam-policy-binding "$(sa budget-push)" \
  --member="serviceAccount:service-${PROJECT_NUMBER}@gcp-sa-pubsub.iam.gserviceaccount.com" \
  --role=roles/iam.serviceAccountTokenCreator --quiet >/dev/null 2>&1 || true  # needed on older projects
if ! gcloud pubsub subscriptions describe numbat-budget-push >/dev/null 2>&1; then
  gcloud pubsub subscriptions create numbat-budget-push --topic "$TOPIC" \
    --push-endpoint="${AGENT_URL}/internal/budget-alert" \
    --push-auth-service-account="$(sa budget-push)" \
    --push-auth-token-audience="${AGENT_URL}/internal/budget-alert" --quiet >/dev/null
fi
ok "topic $TOPIC pushes to the agent (try: ./scripts/simulate-budget-alert.sh)"
if [[ -n "${BILLING_ACCOUNT:-}" ]]; then
  if ! gcloud billing budgets list --billing-account="$BILLING_ACCOUNT" --format='value(displayName)' 2>/dev/null | grep -qx "numbat-${PROJECT_ID}"; then
    gcloud billing budgets create --billing-account="$BILLING_ACCOUNT" --display-name="numbat-${PROJECT_ID}" \
      --budget-amount="$BUDGET_AMOUNT" --filter-projects="projects/${PROJECT_ID}" \
      --threshold-rule=percent=0.5 --threshold-rule=percent=0.9 --threshold-rule=percent=1.0 \
      --notifications-rule-pubsub-topic="projects/${PROJECT_ID}/topics/${TOPIC}" --quiet >/dev/null
  fi
  ok "billing budget numbat-${PROJECT_ID} (${BUDGET_AMOUNT})"
else
  echo "    (skipped billing budget: set BILLING_ACCOUNT to create one)"
fi

# ------------------------------------------------------------------ 9. Smoke test
bold "Smoke test"
# Not /healthz: Cloud Run reserves top-level paths ending in "z" and answers them with a 404 from the Google front end
for name in auth agent web; do
  for _ in {1..10}; do curl -sf "$(url "$name")/health" >/dev/null && break; sleep 3; done
  curl -sf "$(url "$name")/health" >/dev/null && ok "$name healthy" || echo "    ! $name not answering yet"
done
code=$(curl -s -o /dev/null -w '%{http_code}' "${BANK_URL}/health")
[[ "$code" == "403" ]] && ok "bank API refuses anonymous callers (HTTP 403)" || echo "    ! bank API returned HTTP $code"

cat <<EOF

  Numbat Bank is live

  Web app:        ${WEB_URL}
  Auth server:    ${AUTH_URL}/.well-known/openid-configuration
  Agent API:      ${AGENT_URL}/api/config
  Bank API:       ${BANK_URL}   (private: agent only)

  Logins: alice / alice-demo, bob / bob-demo, carol / carol-demo
EOF
