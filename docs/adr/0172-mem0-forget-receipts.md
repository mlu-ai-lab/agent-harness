# 0172 · mem0 keeps a write receipt when a host forgets a memory

Status: proposed in the PR closing #266. Resolves open edge 8 of ADR 0142.

- Save a receipt through the public mem0 API before deleting a memory written by the adapter. It contains the original memory ID and the existing hash of the remember operation's idempotency key, under a separate mem0 user ID derived from the scope. Reason: a retry can return the original ID after deletion without storing the forgotten text in the receipt or exposing the receipt through recall.
- Look for the live memory before looking for its receipt. Reason: a forget that deletes between the two reads has already saved the receipt.
- Retry forget against the existing receipt if the delete was interrupted. Reason: the two mem0 operations can fail separately. A failed receipt write leaves the live memory available for another forget attempt.

This applies to deletes performed by the adapter after the change. It does not recover receipts for earlier deletes or for deletes made directly in mem0. The thread-lock requirement in ADR 0142 still applies.
