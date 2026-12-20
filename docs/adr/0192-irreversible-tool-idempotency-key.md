# 0192 · Require the scoped idempotency key for irreversible tools

Status: owner decision, 2026-12-20 (#123)

- The ledger requires an irreversible tool's `ToolContext.idempotency_key` to match the key derived from its effect scope before it claims or sends the call. Reason: a stale holder and its replacement must present the same key to a service that deduplicates requests.
- Tool integrations forward the key using the service's idempotency mechanism where available. Reason: an in-flight request can reach the service after the sender has lost its lock, and a service without idempotency support remains exposed to one duplicate after a lost lock.
- Fencing tokens stay in the storage and execution layers. Reason: the storage fence protects durable state, while service deduplication uses the existing idempotency key.
