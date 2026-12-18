# 0152 · Record the original call hash for replayed approvals

Status: proposed for Mi's review in #210. Closes edge 1 of ADR 0104.

- The host supplies the original approval request's hash when it reports the ask's settlement. The recorder uses that hash for replay and keeps the shown request in the run record. Reason: replay checks the exact call the kernel issued without building a sandbox or recomputing the patch the human saw.
- For older recordings, use the decision's hash, which the live desk already bound to the original call. An earlier stale approval for that call can use the final decision's hash because every retry asks about the same call. Reason: existing completed workspace runs can replay without a data migration.
