#!/usr/bin/env bash
# One-off: let GitHub Actions deploy to your project with Workload Identity Federation (no JSON keys).
#   ./scripts/setup-github-deployer.sh <project-id> <github-owner/repo>
set -euo pipefail
PROJECT_ID="${1:?project id}"; REPO="${2:?owner/repo, e.g. boltdynamics/secure-agent-obo}"
POOL=github; PROVIDER=github-oidc; SA_NAME=numbat-deployer
SA="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
gcloud services enable iamcredentials.googleapis.com sts.googleapis.com --project "$PROJECT_ID"

gcloud iam workload-identity-pools describe "$POOL" --location=global --project "$PROJECT_ID" >/dev/null 2>&1 ||
  gcloud iam workload-identity-pools create "$POOL" --location=global --project "$PROJECT_ID" --display-name="GitHub Actions"
gcloud iam workload-identity-pools providers describe "$PROVIDER" --workload-identity-pool="$POOL" --location=global \
  --project "$PROJECT_ID" >/dev/null 2>&1 ||
  gcloud iam workload-identity-pools providers create-oidc "$PROVIDER" --workload-identity-pool="$POOL" \
    --location=global --project "$PROJECT_ID" --issuer-uri="https://token.actions.githubusercontent.com" \
    --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
    --attribute-condition="assertion.repository=='${REPO}' && assertion.ref=='refs/heads/main'"

gcloud iam service-accounts describe "$SA" --project "$PROJECT_ID" >/dev/null 2>&1 ||
  gcloud iam service-accounts create "$SA_NAME" --project "$PROJECT_ID" --display-name="Numbat GitHub deployer"

# Roles deploy.sh needs. Review before using outside a sandbox.
for role in roles/run.admin roles/iam.serviceAccountAdmin roles/iam.serviceAccountUser \
    roles/resourcemanager.projectIamAdmin roles/secretmanager.admin roles/artifactregistry.admin \
    roles/datastore.owner roles/logging.configWriter roles/bigquery.admin roles/pubsub.admin \
    roles/modelarmor.admin roles/serviceusage.serviceUsageAdmin roles/cloudbuild.builds.editor roles/storage.admin; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${SA}" --role="$role" \
    --condition=None --quiet >/dev/null
  echo "  granted $role"
done

gcloud iam service-accounts add-iam-policy-binding "$SA" --project "$PROJECT_ID" \
  --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}/attribute.repository/${REPO}" >/dev/null

WIF="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}/providers/${PROVIDER}"
cat <<OUT

Add these as GitHub repository *variables* (Settings > Secrets and variables > Actions > Variables):
  GCP_PROJECT_ID     = ${PROJECT_ID}
  GCP_WIF_PROVIDER   = ${WIF}
  GCP_DEPLOYER_SA    = ${SA}

Or with the GitHub CLI:
  gh variable set GCP_PROJECT_ID   --repo ${REPO} --body ${PROJECT_ID}
  gh variable set GCP_WIF_PROVIDER --repo ${REPO} --body ${WIF}
  gh variable set GCP_DEPLOYER_SA  --repo ${REPO} --body ${SA}
OUT
