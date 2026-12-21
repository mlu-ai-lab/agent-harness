# 0267 · Keep erasure receipts pending until verified

Status: proposed for review (R1, owner decision of 21 December 2026).

The tenant-scoped, admin-only erase action calls every registered store through
erase by code. A store can confirm its removals immediately or report that it
accepted the request and verification is pending. The receipt shows the result
per store and stays pending while any store awaits verification. Keep confirmed
counts and the pending work durable on SQLite and Postgres, using the stand-in
code in place of the original identifier.

A recheck job verifies pending stores after a configurable delay of 24 hours by
default. It deletes any matching data that remains or has reappeared and
verifies absence before confirming that store. If matching data still exists
or verification is inconclusive, keep the receipt open and raise an alert.
Audit the recheck outcome with the stand-in code and record completion only
when every store has confirmed. A recheck resumes after a crash on both
databases. Retries preserve confirmed counts and avoid duplicate completion
records.

The generic GCP profile uses this path for Langfuse trace erasure through the
tracing adapter. CI exercises it with an asynchronous stand-in and synthetic
readers. The kernel is unchanged.

Reason: Langfuse accepts trace deletions asynchronously and supplies no completion signal for this path, so the receipt needs a later check before it can confirm erasure. [Langfuse trace deletion documentation](https://langfuse.com/docs/administration/data-deletion#trace-deletion-limitations)

Refines the [erase-by-code contract in ADR 0250](0250-require-erase-by-code-on-storage-add-ons.md)
and the [admin receipt in ADR 0251](0251-erase-one-person-and-return-a-receipt.md).
[ADR 0258](0258-erase-matching-sessions-with-durable-store-counts.md) defines
tenant scope, thread-level session deletion and durable counts.

Tickets: [#460](https://github.com/mlu-ai-lab/agent-harness/issues/460),
[#479](https://github.com/mlu-ai-lab/agent-harness/issues/479).
