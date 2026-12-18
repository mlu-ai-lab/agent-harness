# 0144 · Run-scoped HTTP input and cancellation

Status: proposed for #179

- Resolve the named run against the tenant's outbox and check the current server task before calling the thread-scoped Host so a delayed request for an older run leaves the newer run untouched.
- Return the run id and status for accepted controls. Input to a finished run returns 409 because it needs an unfinished run. A repeated cancel is safe and returns the terminal status.
