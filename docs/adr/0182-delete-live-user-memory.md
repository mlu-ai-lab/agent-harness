# 0182 · Delete live memory for the authenticated tenant and user

Status: owner decision (19 Dec), #262. Resolves open edge 4 of ADR 0142 for live memory.

- Add `DELETE /agents/{agent}/memory/{key}` through `Harness.forget` with an explicit user scope derived from the verified caller. Reason: the route must use ledgered deletion while keeping access within that tenant and user, even for agents configured with a broader scope.
- Return 204 when the user's note was deleted or is absent. Reason: an authenticated caller should be able to retry without learning whether a foreign key exists.
- Keep existing pins, run records and replay receipts under the current retention policy. Reason: replay must preserve what the run saw and deduplicate its earlier actions.

Open edge: Full erasure is required before accepting real user data (#367).
