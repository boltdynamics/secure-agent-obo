# Instructions for coding agents (Antigravity, Gemini CLI, Claude Code and others)

This repo is a workshop: **Numbat Bank**, a fictional bank whose AI assistant acts on behalf of the
signed-in customer. People open it in Cloud Shell and ask you to deploy it into their own Google Cloud
project.

## Deploying

Everything needed is preinstalled in Cloud Shell (`gcloud`, `bq`, `docker`, `git`, `openssl`, `curl`).
**Do not install Terraform, Python packages or anything else to deploy.**

1. Check the user is signed in: `gcloud auth list`. If no account is active, or calls fail because
   Application Default Credentials are missing, ask the user to run `gcloud auth login --update-adc`
   themselves in the Cloud Shell terminal (it needs a browser sign-in and a verification code). Never ask
   the user to paste the verification code into the chat.
2. Use the project ID the user gives you in their prompt, and always pass it explicitly
   (`./deploy.sh PROJECT_ID`). Don't rely on `gcloud config get-value project`: your shell may not share
   the Cloud Shell terminal's gcloud settings, so it can show `(unset)` even when the user has set it.
   If the user didn't give an ID, use `$CLOUDSDK_CORE_PROJECT` (or `$PROJECT_ID`) when it is set, and
   say which one you're using. Otherwise ask; do not guess. If gcloud calls fail with auth errors, ask
   the user to run the Cloud Shell exports from the codelab (`AGY_ADC_AUTH=true`,
   `CLOUDSDK_CORE_PROJECT`, `GOOGLE_CLOUD_QUOTA_PROJECT`) and start a new chat.
   Check billing is enabled: `gcloud billing projects describe PROJECT_ID`.
3. Run the deploy, and stream its output to the user:

   ```bash
   ./deploy.sh PROJECT_ID
   ```

   The image is built with Cloud Build by default, for every deploy and redeploy. Never set
   `USE_CLOUD_BUILD=false`: the local Docker build in Cloud Shell fails on pushing the image to
   Artifact Registry.

   It takes about 6 to 8 minutes and is safe to re-run. It prints the web app URL at the end.
4. Give the user the **Web app** URL and the demo logins:
   `alice / alice-demo`, `bob / bob-demo`, `carol / carol-demo`.

Options are environment variables, for example `REGION=us-central1 ./deploy.sh PROJECT_ID`,
`MODEL=gemini-3.5-flash` if Gemini reports the model is not found (or the agent struggles with tool calls), or `MODEL_ARMOR_LOCATION=off`.
See the header of `deploy.sh` for the full list.

## Rules

- Explain what a command will do before you run it. `deploy.sh` enables APIs, creates service accounts,
  secrets, a Firestore database and Cloud Run services in the user's project.
- Never run `./destroy.sh` unless the user explicitly asks. It deletes everything and asks for the
  project ID to confirm.
- Do not change IAM, secrets or security settings outside what `deploy.sh` does. The "shared admin
  credential" mode is deliberately unsafe for teaching; it is turned off with
  `ENABLE_UNSAFE_DEMO=false ./deploy.sh PROJECT_ID`.
- Do not edit the code to make an attack in the workshop "work" or "fail". The point is to show what the
  architecture allows.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Billing is not enabled` | Link a billing account or workshop credits to the project |
| Deploy step retries, then fails on IAM | Wait a minute and re-run `./deploy.sh`; new service accounts take time to propagate |
| `allUsers` / domain restricted sharing error | The project's organisation blocks public Cloud Run; use a personal project |
| Chat returns `404 model not found` | `MODEL=gemini-3.5-flash ./deploy.sh PROJECT_ID` |
| Docker errors | `USE_CLOUD_BUILD` was set to `false`; unset it (Cloud Build is the default) and re-run `./deploy.sh PROJECT_ID` |
| Chat returns `503 kill_switch` | `./scripts/kill-switch.sh off` (also resets today's token usage for everyone) |
| Reply says "Model Armor blocked this message" | Expected for some attack prompts. To demo the admin-key anti-pattern unfiltered, the user can tick **Relax Model Armor** in the web app (one request at a time), or run `./scripts/model-armor-mode.sh monitor` for the whole service (`enforce` to switch back). Ask before changing it. |

## Working on the code

`pip install -r requirements-dev.txt && pytest -q` runs the security tests with a scripted model (no cloud
access needed). `./scripts/dev.sh` runs all four services on localhost.
