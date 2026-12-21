# Scheduling the retention job (S9)

The harness has no scheduler of its own (ADR 0087). The retention job runs once per call, and something outside runs it every night. It deletes the contents of every run that ended more than its tenant's window ago and keeps a retention stub per run: its ledger keys, cost total and audit lines (ADR 0089, ADR 0140). It also deletes expired pending MCP OAuth authorizations. Running it again changes nothing, so a retried or doubled schedule does no harm.

## Windows

`HARNESS_RETENTION_DAYS` holds the window overrides as a JSON object of tenant id to days. Any other tenant gets 30 days.

```sh
export HARNESS_RETENTION_DAYS='{"tenant-a": 7, "tenant-b": 90}'
```

The server's `POST /retention` route and `just retention` read the same variable, so give both the same value. In real-data mode, `real_data_retention_days` in the harness settings or `HARNESS_REAL_DATA_RETENTION_DAYS` sets the default for runs recorded in that mode. The default is 30 days. Tenant overrides still take precedence.

## Two ways to run it

- `just retention [--dry-run]` on a machine that can reach the database. It reads `HARNESS_DATABASE` (a `postgresql://` URL or a SQLite file). `--dry-run` lists the runs past their window and deletes nothing.
- `POST /retention` on the server, with any valid caller's credentials (an API key or an OIDC token). It returns `{"status": "ok"}` and writes one audit line. In real-data mode the deployment admin role is required. Configured retention operators also receive the service-wide `deleted` count. It deletes only what each tenant's window already allows, so whoever calls it can't delete anything early.

A run whose thread is busy at that moment is left for the next night.

## Cloud Scheduler

The scheduler can use its existing API key or OIDC identity. To receive the count, register its verified identity with `create_app(retention_operators=[("operations", "retention-scheduler")], ...)`. The tuple contains the tenant ID followed by the user ID. The default is empty.

Call the route with an API key kept in Secret Manager:

```sh
gcloud scheduler jobs create http harness-retention \
  --schedule="30 3 * * *" --time-zone="Etc/UTC" \
  --uri="https://harness.example.internal/retention" --http-method=POST \
  --headers="X-API-Key=$(gcloud secrets versions access latest --secret=harness-retention-key)"
```

When the server accepts Google-signed OIDC tokens for its audience, use `--oidc-service-account-email` and `--oidc-token-audience` instead of a header.

## Kubernetes CronJob

Running `just retention` in the harness image, against the production database:

```yaml
apiVersion: batch/v1
kind: CronJob
metadata:
  name: harness-retention
spec:
  schedule: "30 3 * * *"
  concurrencyPolicy: Forbid
  jobTemplate:
    spec:
      backoffLimit: 2
      template:
        spec:
          restartPolicy: OnFailure
          containers:
            - name: retention
              image: harness:latest
              command: ["just", "retention"]
              env:
                - name: HARNESS_DATABASE
                  valueFrom: {secretKeyRef: {name: harness-db, key: url}}
                - name: HARNESS_RETENTION_DAYS
                  value: '{"tenant-a": 7}'
```

## Encryption at rest

Run data isn't encrypted by the application. Use database encryption at rest (ADR 0089). New run recordings strip recognized secret patterns before saving replay content (ADR 0200). Durable live-execution state has its own storage and retention policy.
