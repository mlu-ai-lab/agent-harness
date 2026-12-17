# 0074 · Memory: a pluggable port, Harness's stores built in, mem0 as the first external provider

Status: proposed for Mi's review in the building-blocks spec PR, 2026-12-17 (building-blocks grilling)

- `MemoryProvider` is a pluggable port. The built-in provider uses Harness's memory stores: SQLite locally, Postgres in production. The first external adapter is mem0 (#164). Reason: open question 3 asked which external provider goes first. mem0 is Apache-2.0 and runs as a library.
- Built-in reads are pinned per run (invariant 10). An external provider's reads can't be pinned, so each is a saved step, recorded for replay. Invariant 10 now says so. Reason: an external service can't show the state at run start, but a saved read still makes resume and replay exact.
- Every write goes through the ledger with an idempotency key, whichever provider runs. Reason: invariant 6. A memory write is a side effect.
- `RunContext.memory_scope` (`user`, `tenant` or `agent`) scopes memory, and tenants never mix. The model uses `remember` and `recall` tools. Reason: K6 reserved the field for this.
- Conformance test M1 runs on the built-in provider and on mem0. Reason: invariant 16.
- Honcho's server is AGPL-3.0, so it may only run as a separate service. It is never vendored. Reason: its licence.

Open edges: none beyond #164.
