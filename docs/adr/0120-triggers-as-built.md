# 0120 · Triggers as built: a start-key table, standardwebhooks 1.4.2, schedules through Workflows

Status: proposed for Mi's review in the #181 PR, 2026-12-18

ADR 0087 decided no scheduler, one idempotent start route and Standard Webhooks; ADR 0099 fixed `verify_webhook` and `WebhookSource`. This records how #181 builds them.

- Start keys live in one new table, `start_keys` (tenant, key, request hash, thread, the thread's outbox position, run id, claim time), added through `migrations()` on both backends (ADR 0102). Reason: the key must survive restarts and be shared by every server process, and its tenant is part of its primary key (ADR 0105).
- The first request claims the key with one insert, starts the run, then settles the key with the run's id; a failed start deletes its claim. Reason: the run id is only known once `Host.start` saved the run (ADR 0100), and a retry after a 4xx must be able to start.
- A repeat while the claim is unsettled waits for it, up to 30 seconds, then gets a 409. Reason: concurrent repeats must return the first run's id (U68), but a request can't wait forever on a slow start.
- A claim unsettled for 60 seconds belongs to a claimant that died: its run, if it started, is the first `RUN_STARTED` on its thread after the claim and settles the key; otherwise the next request takes the claim over (a compare-and-set on the claim time). Reason: a crash between claim and settle must not block the key forever, and the outbox already knows whether the run started.
- The row keeps the request's sha256, never its body; the hash covers the thread and every body field, so the same key on another thread is a 422. Keys are never deleted, so they are honoured for at least the retention window. Reason: a key reveals no content a retention job must remove (S9), and ADR 0099's "a repeat on the same thread with the same body".
- Start-route keys are stored as `start:<key>` and webhook ids as `webhook:<source>:<id>`. Reason: a caller's own key can never collide with a webhook delivery's.
- `verify_webhook` calls `standardwebhooks` 1.4.2 (`Webhook.verify`, five-minute tolerance, any header case, several signatures); a non-base64 secret or a signed body that isn't JSON is a `ValueError`, the latter a 422. Reason: neither says the sender is unknown, so neither is a 401.
- A `WebhookSource` names its secret itself (`secret`) or by name (`secret_name`), looked up through the harness's credentials resolver for `tenant:<tenant_id>` on each delivery. A delivery acts as the source's user (`Caller.via = "webhook"`), so its audit line names them, with the source and `webhook-id`. Reason: the ticket's "each source's secret comes from the credentials resolver", and rotation without a restart.
- `docs/triggers.md` schedules through Cloud Scheduler → Workflows, a Kubernetes CronJob and GitHub Actions, each deriving the key from the schedule's name and its fire time truncated to its period, on one thread per schedule. Reason: Cloud Scheduler's HTTP target sends fixed headers (its `X-CloudScheduler-ScheduleTime` is unauthenticated and not an `Idempotency-Key`), so a step that computes the key must sit between it and the route.

Open edges: none.
