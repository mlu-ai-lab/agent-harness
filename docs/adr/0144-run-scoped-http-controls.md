# 0144 · Run-scoped HTTP input and cancellation

Status: proposed for #179

- Resolve the named run against the tenant's outbox and check the current server task before calling the thread-scoped Host. Reason: a delayed request for an older run must leave the newer run untouched.
- Return the run id and status for accepted controls. Input to a finished run returns 409, and cancelling a finished run returns its terminal status. Reason: input needs an unfinished run, while a repeated cancel is safe.
