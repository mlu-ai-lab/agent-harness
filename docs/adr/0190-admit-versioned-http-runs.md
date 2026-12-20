# 0190 · Admit versioned HTTP runs before execution

Status: accepted in the 20 Dec pre-deploy grilling for #234.

- Commit the Postgres request, queued lease, and optional start key settlement in
  one transaction. Reason: a webhook or keyed HTTP retry must find the run even
  if its producer died and no worker has written an event.
- Use the existing thread advisory lock while checking admission. Read the
  lease for admitted work and keep streaming the outbox through execution.
  Reason: competing starts cannot replace a queued run, and the stream can
  connect before the first real event.
- Route pause answers to the run's code version. HTTP producers can opt into a
  colocated worker with `create_app(..., run_worker=True)`. Reason: execution
  can live in its own process or beside the routes.
