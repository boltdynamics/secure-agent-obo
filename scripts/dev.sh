#!/usr/bin/env bash
# Run all four services locally. The agent still needs Gemini on Vertex AI:
#   gcloud auth application-default login && export GOOGLE_CLOUD_PROJECT=<your-project>
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .dev-logs
export AUTH_URL=http://localhost:8001 BANK_URL=http://localhost:8002 AGENT_URL=http://localhost:8003 WEB_URL=http://localhost:8004
export AGENT_CLIENT_SECRET=local-agent-secret BACKOFFICE_CLIENT_SECRET=local-backoffice-secret
# Local only: a stable signing key so restarts don't invalidate tokens
if [[ ! -f .dev-logs/signing.pem ]]; then
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out .dev-logs/signing.pem 2>/dev/null
fi
SIGNING_KEY_PEM="$(cat .dev-logs/signing.pem)"; export SIGNING_KEY_PEM
pids=()
for spec in auth_server:8001 bank_api:8002 agent:8003 web:8004; do
  svc=${spec%%:*}; port=${spec##*:}
  uvicorn "app.${svc}.main:app" --port "$port" >".dev-logs/${svc}.log" 2>&1 &
  pids+=($!)
  echo "started ${svc} on http://localhost:${port} (logs: .dev-logs/${svc}.log)"
done
trap 'kill ${pids[*]} 2>/dev/null' EXIT
echo "Open http://localhost:8004  (Ctrl+C to stop)"
wait
