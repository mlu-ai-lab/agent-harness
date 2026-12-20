# 0191 · Back off unsuccessful worker recovery

Status: accepted in the 20 Dec pre-deploy grilling for #235.

- Retry an invocation that raised and left no saved terminal checkpoint. Keep
  the run ID and code version and release the lease in the transaction that
  schedules the retry. Reason: a dropped connection can leave work to resume
  even when the worker process itself survives.
- Count up to three unsuccessful invocations for the same segment. Wait one
  second after the first and two seconds after the second. Reset on a completed
  segment. Reason: allow transient database failures to clear without looping
  indefinitely.
- At the cap, store the failure on the run request and close the inbox.
  Listing shows a failed run and a clear error. If recovery storage itself is
  unavailable, leave expiry takeover in place. Reason: a transient failure
  cannot discard the only recoverable reference to the run.
