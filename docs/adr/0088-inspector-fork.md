# 0088 · Run inspector and fork; replay from step k moves from M3 to M2

Status: proposed for Mi's review in the M2 spec PR, 2026-12-17 (M2 grilling)

- The inspector is a JSON API plus `just inspect <thread>`: a timeline of steps, tool calls, costs and approvals, with every `unknown_outcome` side effect listed (#51). No UI of our own; Langfuse shows the visuals. Reason: an operator needs the facts in a terminal, and Langfuse already draws traces.
- `just fork <thread> --from <k>` starts a new run on a new thread from the first k steps. Positional effect paths reuse the saved results, so nothing repeats; the rest runs live on the current code, with its own run scope. Reason: fixing a run means changing code and running again from just before it went wrong, without repeating side effects; a new thread and run give new ledger keys, so the fork never dedupes against the original.
- `LangGraphHost` wraps LangGraph time travel. `PlainHost` saves no steps, so it forks from the run's recording: E2's replay from step k, which moves from M3 to M2. This settles #51's question with its first option. Reason: S8's fork can't be built without it.
- Editing a paused run's state in place, S8's old "edit and resume", isn't in M2; it is prd.md open question 6. Reason: the grilling fixes a run by forking it, and an in-place edit would be a new way to change a run's history.

Open edges: open question 6 (in-place edits), filed when it is scheduled.
