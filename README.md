# Secure AI agents on Google Cloud: acting on behalf of the user

Workshop code for **Numbat Bank**, a fictional bank whose AI assistant (ADK + Gemini on Cloud Run) calls a
protected banking API **on behalf of** the signed-in customer, using OAuth 2.0 Token Exchange
([RFC 8693](https://www.rfc-editor.org/rfc/rfc8693)).

The same agent can be flipped to the shortcut many teams take, a **shared admin credential**, so you
can watch the same prompts leak another customer's data and move their money.

Step-by-step guide: the [hands-on codelab](https://boltdynamics.github.io/secure-agent-obo-codelabs/)
([source](https://github.com/boltdynamics/secure-agent-obo-codelabs)).

![Architecture](docs/architecture.png)

Sequence diagrams: [OBO token exchange](docs/obo-sequence.png) and [shared admin credential anti-pattern](docs/admin-antipattern.png).

```
 Browser ──(1) login: auth code + PKCE──▶ Auth server (numbat-auth)
    │                                          ▲
    │ (2) chat + user token (aud=agent)        │ (3) token exchange: user token -> OBO token
    ▼                                          │     sub=alice, act=numbat-agent, aud=bank, 5 min
 Agent (numbat-agent) ─ ADK + Gemini ──────────┘
    │  guardrails: kill switch · rate limit · token budget · Model Armor · max LLM calls
    │ (4) Authorization: Bearer <OBO>  +  X-Serverless-Authorization: <Google ID token>
    ▼
 Bank API (numbat-bank, private: only the agent's service account can invoke it)
    enforces sub ownership + scopes, writes an audit record for every decision
```

## What it demonstrates

| Concern | How |
|---|---|
| **Delegated identity (OBO)** | RFC 8693 token exchange. The agent never sees a password or admin key, and its bank token is scoped to one customer, five minutes, and only the scopes that customer consented to. |
| **The anti-pattern** | `credential_mode=admin` uses the back-office `client_credentials` token (`bank:admin`). Same prompts, very different outcome. Turn it off with `ENABLE_UNSAFE_DEMO=false`. |
| **Prompts are not access control** | The system prompt is deliberately plain. Security holds in the bank API, whatever the model decides. |
| **Human in the loop** | The model can only *prepare* a transfer. Money moves when the customer clicks Confirm, which calls the agent with the customer's own token. |
| **Rate limiting** | Per-customer requests per minute, shared across instances via Firestore. |
| **Budgets** | Daily token budget per customer and for the whole service; `max_output_tokens`; `max_llm_calls` stops tool loops. |
| **Cost kill switch** | Cloud Billing budget -> Pub/Sub -> authenticated push -> agent pauses itself. `scripts/simulate-budget-alert.sh` fakes one. |
| **Content safety** | Model Armor screens prompts and responses (prompt injection, jailbreak, RAI, sensitive data, malicious URLs). |
| **Least privilege** | One service account per service. Bank API has no public invoker. Secrets in Secret Manager. Web app has no project roles. |
| **Governance and audit** | Structured audit logs (`sub`, `act`, `scope`, decision, reason) routed to BigQuery; log-based metric for denials. |
| **Scale** | Cloud Run autoscaling from zero with per-service max instances and concurrency caps. |

## Deploy into your own project (Cloud Shell)

You need a project with billing enabled where you are Owner. Nothing to install: Cloud Shell already has
`gcloud`, `bq`, `docker` and `git`, and the deploy uses gcloud only (no Terraform).

[![Open in Cloud Shell](https://gstatic.com/cloudssh/images/open-btn.svg)](https://shell.cloud.google.com/cloudshell/editor?cloudshell_git_repo=https%3A%2F%2Fgithub.com%2Fboltdynamics%2Fsecure-agent-obo&cloudshell_git_branch=main&cloudshell_tutorial=docs%2Fcloudshell-tutorial.md&show=ide%2Cterminal)

The button clones this repo into Cloud Shell and opens a step-by-step panel. Cloud Shell warns that the
repo isn't maintained by Google: tick **Trust repo**, click **Confirm**, then **Authorize** when asked. That
gives you your normal, signed-in Cloud Shell. If you don't trust it, the session is temporary and has no
credentials, so `deploy.sh` asks you to sign in (`gcloud auth login --update-adc`).

Then either run it yourself:

```bash
./deploy.sh YOUR_PROJECT_ID
```

or open **Antigravity** in the Cloud Shell Editor and ask it to *"Read AGENTS.md, then deploy this app to
my Google Cloud project YOUR_PROJECT_ID. Explain each step before you run it."* `AGENTS.md` (also linked
as `GEMINI.md`) tells coding agents how to deploy safely.

Prefer to keep your normal Cloud Shell (with your credentials and files)? Open Cloud Shell from the
console and clone instead:

```bash
git clone https://github.com/boltdynamics/secure-agent-obo.git && cd secure-agent-obo
./deploy.sh YOUR_PROJECT_ID
```

Takes roughly 6 to 8 minutes. It prints the web app URL at the end. Logins: `alice / alice-demo`,
`bob / bob-demo`, `carol / carol-demo`.

Options (environment variables): `REGION` (default `us-central1`), `MODEL` (default
`gemini-3.1-flash-lite`, the lowest-cost Gemini model), `MODEL_ARMOR_LOCATION` (default `us-central1`, `off` to skip),
`ENABLE_UNSAFE_DEMO` (default `true`), `BILLING_ACCOUNT` + `BUDGET_AMOUNT` to create a real budget.

Clean up afterwards:

```bash
./destroy.sh YOUR_PROJECT_ID
```

## Deploy from GitHub (CI/CD)

`ci.yml` runs lint, the security test suite and a container build on every push. `deploy.yml` runs
`deploy.sh` after CI passes on `main`, authenticating with Workload Identity Federation (no keys).

```bash
./scripts/setup-github-deployer.sh pras-sandbox-405410 boltdynamics/secure-agent-obo
# then add the three repository variables it prints, and create a "sandbox" environment
```

## Run locally

```bash
pip install -r requirements-dev.txt
pytest -q                    # proves the security properties with a scripted model, no cloud needed
gcloud auth application-default login && export GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID
./scripts/dev.sh             # all four services on localhost:8001-8004, real Gemini
```

## Repository layout

```
app/auth_server   OAuth/OIDC server: auth code + PKCE, token exchange, client credentials
app/bank_api      resource server: ownership + scope checks, audit, Firestore or in-memory data
app/agent         ADK agent, tools, credential broker (OBO/admin), guardrails, budget webhook
app/web           single-page app with a live "security inspector"
deploy.sh         one-command deploy (gcloud only); destroy.sh removes everything
scripts/          dev server, GitHub WIF setup, kill switch, budget alert simulator
tests/            security properties as tests
```

## Querying the audit trail

```sql
SELECT timestamp, jsonPayload.service, jsonPayload.event, jsonPayload.sub,
       jsonPayload.act.sub AS actor, jsonPayload.decision, jsonPayload.reason
FROM `YOUR_PROJECT_ID.numbat_audit.run_googleapis_com_stdout`
WHERE jsonPayload.audit
ORDER BY timestamp DESC
LIMIT 50
```

Compare rows from OBO mode (`sub=alice`, `actor=numbat-agent`) with admin mode
(`sub=numbat-backoffice`, no actor): the bank has lost track of who actually asked.

## Not production-ready (on purpose)

This is a teaching implementation. Before you copy patterns into real systems:

- Use a managed IdP (Identity Platform, Okta, Entra ID, Auth0, Keycloak) instead of `auth_server`.
- Persist ADK sessions (`VertexAiSessionService` or `DatabaseSessionService`) rather than in memory.
- Set `MODEL_ARMOR_FAIL_MODE=closed`, add VPC Service Controls, and put the bank API behind internal ingress.
- Replace the per-instance auth-code replay cache with a shared store.
- Narrow the GitHub deployer's roles, which are broad for convenience.

MIT licence. Numbat Bank is fictional.
