# CI's Google identity for the nightly live checks

This page is a template. `<your-gcp-project>` and `<project-number>` stand for your own Google Cloud project id and number; the real values live in the repository's Actions variables (below), not in this file.

This path is optional: the nightly also runs on provider API keys, which need no Google Cloud admin (docs/setup/live-keys.md, ADR 0064). Its `live (vertex)` job is skipped until the three variables below exist.

`.github/workflows/nightly.yml` runs `just live -k vertex` with a Google identity from Workload Identity Federation (CI1, ADR 0058). GitHub gives the job a short-lived OIDC token, Google swaps it for a token of a service account that may only call Vertex AI, and no key file exists anywhere. This page is the Google Cloud side. Someone with IAM admin on the project runs it once.

## What it creates

| Thing | Name | Allows |
|---|---|---|
| Workload identity pool | `agent-harness-gh` | nothing on its own; holds the provider |
| OIDC provider | `github` in that pool | only tokens GitHub issues to `mlu-ai-lab/agent-harness` (checked by repository id and name) |
| Service account | `agent-harness-ci@<your-gcp-project>.iam.gserviceaccount.com` | `roles/aiplatform.user` on the project, nothing else |
| Binding | `roles/iam.workloadIdentityUser` on that service account | workflows of `mlu-ai-lab/agent-harness` may act as it |

If the project already has a pool named `github` used by others, this one is separate so its condition and its removal touch nobody else.

If the provider and binding were set up before the repository transfer, update the provider's repository-name condition and the service account's repository binding to use `mlu-ai-lab/agent-harness`. The repository ID stayed the same.

## Commands

Run as a project IAM admin (`gcloud auth login` first). Each step fails harmlessly if its resource already exists.

```sh
PROJECT_ID=<your-gcp-project>  # replace with your project id
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')  # prints <project-number>
REPO=mlu-ai-lab/agent-harness
REPO_ID=1433925628  # gh api repos/mlu-ai-lab/agent-harness --jq .id
POOL=agent-harness-gh
PROVIDER=github
SA_EMAIL=agent-harness-ci@$PROJECT_ID.iam.gserviceaccount.com

# 1. The APIs the token exchange uses (already on in this project; enabling again is a no-op)
gcloud services enable iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com aiplatform.googleapis.com \
  --project="$PROJECT_ID"

# 2. The pool
gcloud iam workload-identity-pools create "$POOL" \
  --project="$PROJECT_ID" --location=global \
  --display-name="agent-harness GitHub Actions"

# 3. The GitHub OIDC provider, accepting only this repository's tokens
gcloud iam workload-identity-pools providers create-oidc "$PROVIDER" \
  --project="$PROJECT_ID" --location=global --workload-identity-pool="$POOL" \
  --display-name="mlu-ai-lab/agent-harness" \
  --issuer-uri="https://token.actions.githubusercontent.com" \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.repository_id=assertion.repository_id" \
  --attribute-condition="assertion.repository_id == '$REPO_ID' && assertion.repository == '$REPO'"

# 4. The service account
gcloud iam service-accounts create agent-harness-ci \
  --project="$PROJECT_ID" \
  --display-name="agent-harness nightly live checks"

# 5. Vertex AI calls only
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:$SA_EMAIL" --role="roles/aiplatform.user" --condition=None

# 6. Let this repository's workflows act as the service account
gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" \
  --project="$PROJECT_ID" --role="roles/iam.workloadIdentityUser" \
  --member="principalSet://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/$POOL/attribute.repository/$REPO"

# 7. The provider's full name, for the first variable below
gcloud iam workload-identity-pools providers describe "$PROVIDER" \
  --project="$PROJECT_ID" --location=global --workload-identity-pool="$POOL" --format='value(name)'
```

## Repo Actions variables

None of these is secret, so they are Actions **variables**, not secrets (Settings → Secrets and variables → Actions → Variables). A repo admin sets them, in the same shell as above:

```sh
gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER -R "$REPO" \
  --body "projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/$POOL/providers/$PROVIDER"
gh variable set GCP_SERVICE_ACCOUNT -R "$REPO" --body "$SA_EMAIL"
gh variable set GCP_PROJECT_ID -R "$REPO" --body "$PROJECT_ID"
```

| Variable | Value |
|---|---|
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | `projects/<project-number>/locations/global/workloadIdentityPools/agent-harness-gh/providers/github` |
| `GCP_SERVICE_ACCOUNT` | `agent-harness-ci@<your-gcp-project>.iam.gserviceaccount.com` |
| `GCP_PROJECT_ID` | `<your-gcp-project>` (becomes `ANTHROPIC_VERTEX_PROJECT_ID`) |

## Check it

```sh
gh workflow run nightly.yml -R mlu-ai-lab/agent-harness   # once the workflow is on main
gh run watch -R mlu-ai-lab/agent-harness
```

The run's summary shows `live cost: $… over N answered model calls` and pytest's totals. A new IAM binding can take a few minutes to apply; a `Permission 'iam.serviceAccounts.getAccessToken' denied` right after step 6 usually clears on a rerun.

## Undo

A deleted pool's id stays reserved for 30 days.

```sh
gcloud iam workload-identity-pools delete agent-harness-gh --project=<your-gcp-project> --location=global
gcloud projects remove-iam-policy-binding <your-gcp-project> \
  --member="serviceAccount:agent-harness-ci@<your-gcp-project>.iam.gserviceaccount.com" --role="roles/aiplatform.user" --condition=None
gcloud iam service-accounts delete agent-harness-ci@<your-gcp-project>.iam.gserviceaccount.com --project=<your-gcp-project>
gh variable delete GCP_WORKLOAD_IDENTITY_PROVIDER -R mlu-ai-lab/agent-harness
gh variable delete GCP_SERVICE_ACCOUNT -R mlu-ai-lab/agent-harness
gh variable delete GCP_PROJECT_ID -R mlu-ai-lab/agent-harness
```
