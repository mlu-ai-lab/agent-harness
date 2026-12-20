# Triggers: schedules and webhooks (S5)

The harness has no scheduler (ADR 0087). A run starts on a timer when a scheduler
you already run calls the start route, and on an event when a sender delivers a
signed webhook. Both are safe to fire twice: each start names a key, and one key
starts one run.

## The start route with an `Idempotency-Key`

```
POST /threads/{thread_id}/runs
X-API-Key: hk_...                      # an API key (S3), or an OIDC bearer token
Idempotency-Key: daily-report-2026-12-17
{"agent": "report", "task": "Daily report"}
```

- The first request with a key returns `{run_id, status}`. On versioned
  Postgres, admission returns `queued` and saves the run ID with the key before
  any worker needs to run it. Listing and streaming accept that run immediately.
  Webhook deliveries use the same transaction.
- A repeat with the same key and the same request (thread, agent, task, caps)
  starts nothing and returns the first run's id, even when both arrive at once.
  A repeat that arrives while the first is still starting waits for it; after
  30 seconds it gets a `409` and should try again.
- The same key with another request is a `422`.
- Keys belong to the caller's tenant: another tenant's key never collides.
- A start that fails (a `404`, `409` or `422`) frees its key, so a retry with
  the same key starts afresh.

To include an image, send a user message as `task`. Each image part takes either
canonical base64 in `data` or an HTTPS `url`. The API accepts PNG, JPEG, WebP and
GIF, up to four images and 5 MiB of inline image data per message. The run saves
the parts under the authenticated tenant, and the parts count toward the
idempotency key's request comparison.

```json
{
  "agent": "repo_qa",
  "task": {
    "role": "user",
    "parts": [
      {"type": "text", "text": "What does this error mean?"},
      {"type": "image", "media_type": "image/png", "url": "https://example.org/screenshot.png"}
    ]
  }
}
```

**Choose the key from the schedule and its fire time**: the schedule's name and
its nominal fire time, truncated to the schedule's period, such as
`daily-report-2026-12-17` for a daily job or `hourly-sync-2026-12-17T09` for an
hourly one. Every retry of one firing then sends the same key, and the next
firing a new one. Never send one fixed key: every later firing would return the
first run.

**Give the schedule a thread**: create it once with `POST /threads` and keep its
id in the scheduler's config. Each firing starts a run on it, and each run
continues the thread's transcript (ADR 0095). A firing while the previous run
is still running or paused is a `409`; the run waits for its answers first.

The three schedulers below each call the route daily at 06:00 UTC. They need the
harness's URL, the thread id and an API key, kept in the scheduler's own secret
store.

### Cloud Scheduler (through Workflows)

Cloud Scheduler sends fixed headers, so it can't put the fire time in
`Idempotency-Key` itself. It starts a Workflows execution, and the workflow
derives the key from the day it runs in and calls the route; its retries reuse
the key.

```yaml
# daily-report.workflows.yaml
main:
  steps:
    - init:
        assign:
          - day: ${text.substring(time.format(sys.now()), 0, 10)}
    - api_key:
        call: googleapis.secretmanager.v1.projects.secrets.versions.accessString
        args:
          secret_id: harness-api-key
        result: api_key
    - start:
        try:
          call: http.post
          args:
            url: https://harness.example.com/threads/THREAD_ID/runs
            headers:
              X-API-Key: ${api_key}
              Idempotency-Key: ${"daily-report-" + day}
            body:
              agent: report
              task: Daily report
          result: started
        retry: ${http.default_retry}
    - done:
        return: ${started.body}
```

```sh
gcloud workflows deploy daily-report --source=daily-report.workflows.yaml \
  --location=europe-west1 --service-account=harness-scheduler@PROJECT.iam.gserviceaccount.com
gcloud scheduler jobs create http daily-report --location=europe-west1 \
  --schedule="0 6 * * *" --time-zone=Etc/UTC \
  --uri="https://workflowexecutions.googleapis.com/v1/projects/PROJECT/locations/europe-west1/workflows/daily-report/executions" \
  --http-method=POST --message-body='{}' \
  --oauth-service-account-email=harness-scheduler@PROJECT.iam.gserviceaccount.com
```

### Kubernetes CronJob

A CronJob may create two Jobs for one schedule, and a Job retries its pod; the
key derived from the day makes either start one run.

```yaml
apiVersion: batch/v1
kind: CronJob
metadata:
  name: daily-report
spec:
  schedule: "0 6 * * *"
  timeZone: Etc/UTC
  concurrencyPolicy: Forbid
  jobTemplate:
    spec:
      backoffLimit: 3
      template:
        spec:
          restartPolicy: Never
          containers:
            - name: start
              image: curlimages/curl:8.11.1
              env:
                - name: HARNESS_API_KEY
                  valueFrom:
                    secretKeyRef: {name: harness-api-key, key: key}
                - name: THREAD_ID
                  value: THREAD_ID
              command: ["sh", "-c"]
              args:
                - >-
                  curl --fail-with-body -sS -X POST
                  "https://harness.example.com/threads/$THREAD_ID/runs"
                  -H "X-API-Key: $HARNESS_API_KEY"
                  -H "Idempotency-Key: daily-report-$(date -u +%F)"
                  -H "Content-Type: application/json"
                  -d '{"agent": "report", "task": "Daily report"}'
```

### GitHub Actions schedule

GitHub may run a scheduled workflow late, and a re-run repeats it; both send the
same day's key.

```yaml
# .github/workflows/daily-report.yml
name: daily report
on:
  schedule:
    - cron: "0 6 * * *"
  workflow_dispatch:
jobs:
  start:
    runs-on: ubuntu-latest
    steps:
      - name: Start the daily report run
        env:
          HARNESS_API_KEY: ${{ secrets.HARNESS_API_KEY }}
          THREAD_ID: ${{ vars.REPORT_THREAD_ID }}
        run: |
          curl --fail-with-body -sS --retry 3 --retry-all-errors -X POST \
            "https://harness.example.com/threads/$THREAD_ID/runs" \
            -H "X-API-Key: $HARNESS_API_KEY" \
            -H "Idempotency-Key: daily-report-$(date -u +%F)" \
            -H "Content-Type: application/json" \
            -d '{"agent": "report", "task": "Daily report"}'
```

## Webhooks

`POST /webhooks/{source}` takes a [Standard Webhooks](https://www.standardwebhooks.com)
delivery: the `webhook-id`, `webhook-timestamp` and `webhook-signature` headers,
checked with the `standardwebhooks` library (`ports/webhooks.py`).

- A bad or missing signature, or a timestamp more than five minutes off, is a
  `401` and starts nothing. An unknown source is a `404`; a signed body that
  isn't JSON a `422`.
- A valid delivery starts the source's agent on a new thread, with the body's
  JSON as the task, acting as the source's user in its tenant, and returns
  `{thread_id, run_id, status}`.
- The `webhook-id` is the start key: a redelivery, signed anew, starts nothing
  and returns the first delivery's thread and run.

Each source is configured where the app is built:

```python
from server.app import WebhookSource, create_app

app = create_app(
    harness,
    auth=auth,
    webhooks={
        "ci": WebhookSource(
            secret_name="CI_WEBHOOK_SECRET",  # or secret="whsec_..."
            agent="report",
            user_id="ci-bot",
            tenant_id="acme",
        )
    },
)
```

`secret_name` is looked up through the harness's credentials resolver
(`EnvCredentials`, or the broker's secret manager, S4) for the handle
`tenant:<tenant_id>` on each delivery, so a rotated secret takes effect without
a restart.
