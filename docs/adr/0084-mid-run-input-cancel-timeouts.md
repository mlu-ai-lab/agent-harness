# 0084 · Mid-run input as steer and follow-up; cancel and timeouts at step boundaries

Status: proposed for Mi's review in the M2 spec PR, 2026-12-17 (M2 grilling)

- New input mid-run is either a steer, which joins after the current step, or a follow-up, which waits until the current work finishes (Pi's two kinds). They replace K10's old strategies (enqueue, reject, interrupt, rollback). Input goes to the root agent only (#177). Reason: the two cover the cases users meet, interrupting and queuing, without a rollback the ledger can't undo.
- Input is saved in a fenced, durable inbox and read at the next step boundary, inside a durable step that marks what it read under the execution's fence (C6); the read is recorded for replay (E2). Reason: invariant 3 puts every read in a durable step, and the fence keeps a stale executor from consuming input.
- Cancel and timeouts stop the run at the next step boundary. Model calls in flight are dropped and charged by #83's rule (ADR 0062); tool calls in flight finish and are ledgered. The run ends `stopped` with error `cancelled` or `timeout`. Reason: a dropped model call costs only money, which the cap already bounds; a tool cut off mid-call would leave an `unknown_outcome` for a human to reconcile.
- This is a kernel change: the K10 ticket writes its own ADR and passes the crash suite (invariant 17). Reason: invariant 17.

Open edges: none beyond #177.
