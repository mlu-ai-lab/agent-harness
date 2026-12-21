# 0258 · Erase matching sessions with durable store counts

Status: accepted for R1.4 (#465).

An admin erases within their authenticated tenant. Match the stand-in code in
stored content. For run data, the unit of deletion is the thread, including
every run and checkpoint on it. Delete checkpoints under the thread fence, then
delete run data and commit the per-store counts together. A pending checkpoint
deletion is durable. Keep spent ledger keys, code-only audit entries and outbox
sequence floors. Record memory scope ownership before writing a file, so a
crash before the file is tagged does not hide it from tenant erasure. Each
external store supplies its own retry-safe erase binding.

Reason: Continued runs can carry earlier turns across checkpoints, and retries need to report deletions that committed before a crash.
