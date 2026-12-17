# 0087 · Triggers: no scheduler inside the harness; one idempotent start route; Standard Webhooks

Status: proposed for Mi's review in the M2 spec PR, 2026-12-17 (M2 grilling)

- The harness has no scheduler. One "start a run" route honours an `Idempotency-Key`, so a trigger fired twice starts one run (#181). Reason: schedulers are a solved problem, and idempotency is the part only we can provide.
- Schedules come from outside tools: Cloud Scheduler, a Kubernetes CronJob or GitHub Actions, calling the route with an API key. Reason: whichever the deployment already runs.
- Webhooks are checked with the Standard Webhooks library, behind one adapter module; the `webhook-id` is the idempotency key. Reason: a maintained signature scheme, and a redelivery starts nothing new.
- The retention job (S9) is started the same way. Reason: one way to run anything on a timer.

Open edges: none beyond #181.
