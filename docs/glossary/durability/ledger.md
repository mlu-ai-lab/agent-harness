**Ledger**:
The record of every side-effecting tool call, keyed by an idempotency key derived from the run scope. It marks a call started before the tool runs and done with its result after, so a replayed call returns the stored result and a half-finished one becomes an unknown outcome or a retry with the same key. Checked inside the tool's durable step.
_Avoid_: journal, log, cache
