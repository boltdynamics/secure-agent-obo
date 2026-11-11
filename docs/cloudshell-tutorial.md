# Deploy Numbat Bank

## Welcome

You are about to deploy a fictional bank with an AI assistant that acts **on behalf of** its
customers, into your own Google Cloud project.

You need a project with billing enabled where you are Owner. Nothing else to install: everything is
already in Cloud Shell.

Click **Start**.

## Sign in

This Cloud Shell session was opened from a link, so it may not be signed in yet. In the terminal, run:

```bash
gcloud auth login --update-adc
```

Open the link it prints, sign in, and paste the code back into the terminal.
(Already signed in? `gcloud auth list` shows an active account; skip this step.)

## Choose your project

<walkthrough-project-setup billing="true"></walkthrough-project-setup>

Then point gcloud at it:

```bash
gcloud config set project <walkthrough-project-id/>
```

## Deploy

Either run it yourself:

```bash
./deploy.sh <walkthrough-project-id/>
```

Or open **Antigravity** in the editor's left-hand bar and ask:

> Read AGENTS.md, then deploy this app to my Google Cloud project <walkthrough-project-id/>. Explain each
> step before you run it.

The deploy takes about 6 to 8 minutes and prints the **Web app** URL at the end.

## Done

<walkthrough-conclusion-trophy></walkthrough-conclusion-trophy>

Open the Web app URL and sign in as `alice / alice-demo`. Then carry on with the codelab.

When you finish, run `./destroy.sh` to remove everything.
