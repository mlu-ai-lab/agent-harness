# 0089 · Retention: a per-tenant window and a stub per run; encryption at rest from the database

Status: proposed for Mi's review in the M2 spec PR, 2026-12-17 (M2 grilling)

- Each tenant has a retention window, 30 days by default. A nightly job deletes the contents of runs that ended more than the window ago, from every store, call marks included (#128), and keeps a stub per run: its ledger keys, cost total and audit lines. Reason: a kept ledger key still stops a retried side effect from running twice (invariant 6), and cost and audit outlive content.
- Encryption at rest comes from the database; the redaction guardrail (F6) strips secrets before saving. Per-tenant keys (crypto-shredding) come later, only if needed. Reason: the database already encrypts, and per-tenant keys are a large change no customer has asked for yet.
- Deleting a tenant or a thread on request, and derived memory, weren't decided; they are prd.md open question 7. Reason: whether such a deletion leaves stubs is a policy question for the owner.

Open edges: open question 7 (deletion on request, memory).
