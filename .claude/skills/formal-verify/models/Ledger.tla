------------------------------- MODULE Ledger -------------------------------
(***************************************************************************)
(* One `write` or `irreversible` tool call and its idempotency key, with a *)
(* crash allowed between any two store operations and the step replayed    *)
(* after each crash.                                                       *)
(*                                                                         *)
(* Code this model follows (see SKILL.md for the coverage record):         *)
(*   contract/ledger.py   _LedgeredTools.run, _LedgeredTools._claim        *)
(*   contract/sqlite.py   SQLiteLedgerStore.get/start/finish/clear         *)
(*   ports/postgres.py    PostgresLedgerStore.get/start/finish/clear       *)
(*   kernel/steps.py      ToolStep.run, _Boundary.run, _Boundary._once     *)
(*   runtimes/langgraph.py LangGraphHost._execution, SQLiteThreadHold.hold *)
(*   prd.md               "Durable step" (section 3), C1, K5               *)
(*                                                                         *)
(* One action = one atomic thing in the code: one SQLite autocommit        *)
(* statement, one tool call, or the runtime saving the step result. Python *)
(* between two of them touches no shared state, so it is folded into the   *)
(* action before it.                                                       *)
(***************************************************************************)
EXTENDS Naturals

CONSTANTS
    MaxAttempts,  \* largest ToolSpec.max_attempts checked; every value 1..MaxAttempts is tried
    Executions,   \* how many times the durable step may start: 1 + crash replays
    Overlap,      \* TRUE: a replay is tried while an earlier execution still runs
    Fence         \* TRUE: a step starts only under the thread's lock (LangGraphHost)

VARIABLES
    idempotent,   \* ToolSpec.idempotent
    maxAttempts,  \* ToolSpec.max_attempts
    ledger,       \* the SQLite `ledger` row for this key
    sent,         \* requests that reached the external service with this key
    calls,        \* tool calls made (reached or not); tags each response
    pc,           \* where each execution of the step is
    entry,        \* what _claim returned: "claimed" (None in code) or "started"
    tries,        \* _Boundary attempts made by this execution
    pending,      \* the EffectResult this execution will return
    saved,        \* the step result the durable runtime saved; the brain folds it
    holder        \* the execution holding the thread's lock, or 0 when it is free

vars == <<idempotent, maxAttempts, ledger, sent, calls, pc, entry, tries, pending, saved, holder>>

Exec == 1..Executions
NoResult == [kind |-> "none", call |-> 0]
Result(kind, call) == [kind |-> kind, call |-> call]
Absent == [status |-> "absent", result |-> NoResult]

\* The side effects that took place. An idempotent service dedupes by key (C1).
Effects == IF idempotent THEN (IF sent > 0 THEN 1 ELSE 0) ELSE sent

-----------------------------------------------------------------------------
Init ==
    /\ idempotent \in BOOLEAN
    /\ maxAttempts \in 1..MaxAttempts
    /\ ledger = Absent
    /\ sent = 0
    /\ calls = 0
    /\ pc = [e \in Exec |-> "idle"]
    /\ entry = [e \in Exec |-> "none"]
    /\ tries = [e \in Exec |-> 0]
    /\ pending = [e \in Exec |-> NoResult]
    /\ saved = NoResult
    /\ holder = 0

\* The runtime (re)starts the step: the first run, or a replay after a crash
\* before the step result was saved. Same scope, so same idempotency key.
\* With Overlap, a replay is tried while an earlier execution still runs: a
\* worker presumed dead that is slow or stopped. With Fence, LangGraphHost's
\* start/resume first takes the thread's lock (SQLiteThreadHold.hold, a non-blocking
\* flock); a caller that can't take it gets ThreadBusy and runs nothing.
StepStarts(e) ==
    /\ pc[e] = "idle"
    /\ saved = NoResult
    /\ \A d \in 1..(e - 1) : pc[d] # "idle"     \* executions start in order
    /\ Overlap \/ \A d \in Exec \ {e} : pc[d] \in {"idle", "crashed"}
    /\ Fence => holder = 0
    /\ pc' = [pc EXCEPT ![e] = "get"]
    /\ holder' = IF Fence THEN e ELSE holder
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, entry, tries, pending, saved>>

\* _claim: store.get(key), then the checks at the top of run().
\* LedgerIndex.record (#6) runs just before, but only writes `ledger_scopes`,
\* which no ledger decision reads, so it is folded into StepStarts.
Get(e) ==
    /\ pc[e] = "get"
    /\ CASE ledger.status = "absent" ->
              /\ pc' = [pc EXCEPT ![e] = "start"]
              /\ UNCHANGED <<entry, pending>>
         [] ledger.status = "done" ->            \* return or re-raise the stored result
              /\ pc' = [pc EXCEPT ![e] = "return"]
              /\ pending' = [pending EXCEPT ![e] = ledger.result]
              /\ UNCHANGED entry
         [] ledger.status = "started" /\ ~idempotent ->
              /\ pc' = [pc EXCEPT ![e] = "return"]
              /\ pending' = [pending EXCEPT ![e] = Result("unknown_outcome", 0)]
              /\ UNCHANGED entry
         [] ledger.status = "started" /\ idempotent ->  \* the service dedupes: send again
              /\ pc' = [pc EXCEPT ![e] = "send"]
              /\ entry' = [entry EXCEPT ![e] = "started"]
              /\ UNCHANGED pending
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, tries, saved, holder>>

\* _claim: store.start(key), an INSERT that raises KeyError if the row exists.
Start(e) ==
    /\ pc[e] = "start"
    /\ IF ledger.status = "absent"
         THEN /\ ledger' = [status |-> "started", result |-> NoResult]
              /\ entry' = [entry EXCEPT ![e] = "claimed"]
              /\ pc' = [pc EXCEPT ![e] = "send"]
         ELSE /\ pc' = [pc EXCEPT ![e] = "get"]     \* KeyError: loop to get
              /\ UNCHANGED <<ledger, entry>>
    /\ UNCHANGED <<idempotent, maxAttempts, sent, calls, tries, pending, saved, holder>>

\* What one call of the tool can do, as _Boundary._once sees it. `reached`:
\* the request got to the service. A port that sets nothing_sent tells the
\* truth (K5); that is the one thing this model trusts the tool for.
Outcomes ==
       {[raw |-> "value", kind |-> "ok", ns |-> FALSE, reached |-> TRUE],
        [raw |-> "non-JSON", kind |-> "permanent", ns |-> FALSE, reached |-> TRUE]}
  \cup {[raw |-> r, kind |-> "unknown_outcome", ns |-> FALSE, reached |-> b] :
          r \in {"timeout", "exception"}, b \in BOOLEAN}
  \cup {[raw |-> "ToolFailure", kind |-> k, ns |-> n, reached |-> b] :
          k \in {"invalid_args", "permanent", "retryable", "unknown_outcome"},
          n \in BOOLEAN, b \in BOOLEAN}
Honest(o) == o.ns => ~o.reached

\* Which response a result carries. An idempotent service answers every request
\* with one key the same way, so its successes are one value (tag 0).
Answer(o) == IF idempotent /\ o.kind = "ok" THEN 0 ELSE calls + 1

\* One tool call inside _Boundary.run, then, once the boundary stops retrying,
\* the except/else branches of _LedgeredTools.run decide what to record.
Send(e) ==
    /\ pc[e] = "send"
    /\ \E o \in Outcomes :
        /\ Honest(o)
        /\ calls' = calls + 1
        /\ sent' = IF o.reached THEN sent + 1 ELSE sent
        /\ tries' = [tries EXCEPT ![e] = @ + 1]
        /\ IF o.kind = "retryable" /\ o.ns /\ tries[e] + 1 < maxAttempts
             THEN /\ pc' = [pc EXCEPT ![e] = "send"]   \* _Boundary retries, same key
                  /\ UNCHANGED pending
             ELSE CASE o.kind \in {"ok", "invalid_args", "permanent"} ->
                         /\ pc' = [pc EXCEPT ![e] = "finish"]
                         /\ pending' = [pending EXCEPT ![e] = Result(o.kind, Answer(o))]
                    [] o.kind = "retryable" /\ o.ns /\ entry[e] = "claimed" ->
                         /\ pc' = [pc EXCEPT ![e] = "clear"]
                         /\ pending' = [pending EXCEPT ![e] = Result(o.kind, calls')]
                    [] OTHER ->                       \* it may have happened: stays started
                         /\ pc' = [pc EXCEPT ![e] = "return"]
                         /\ pending' = [pending EXCEPT ![e] = Result("unknown_outcome", 0)]
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, entry, saved, holder>>

\* store.finish(key, result): UPDATE ... WHERE status='started'.
Finish(e) ==
    /\ pc[e] = "finish"
    /\ ledger' = IF ledger.status = "started"
                   THEN [status |-> "done", result |-> pending[e]]
                   ELSE ledger
    /\ pc' = [pc EXCEPT ![e] = "return"]
    /\ UNCHANGED <<idempotent, maxAttempts, sent, calls, entry, tries, pending, saved, holder>>

\* store.clear(key): DELETE ... WHERE status='started'.
Clear(e) ==
    /\ pc[e] = "clear"
    /\ ledger' = IF ledger.status = "started" THEN Absent ELSE ledger
    /\ pc' = [pc EXCEPT ![e] = "return"]
    /\ UNCHANGED <<idempotent, maxAttempts, sent, calls, entry, tries, pending, saved, holder>>

\* ToolStep.run returned; the runtime saves the step result. The first save
\* wins: a saved step is reused, never redone ("Durable step", prd.md).
Save(e) ==
    /\ pc[e] = "return"
    /\ saved' = IF saved = NoResult THEN pending[e] ELSE saved
    /\ pc' = [pc EXCEPT ![e] = "done"]
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, entry, tries, pending, holder>>

\* The process dies. Covers a crash before the claim, between claim and send,
\* between send and record (unknown outcome), and after the record but
\* before the runtime saved the step result.
Crash(e) ==
    /\ pc[e] \notin {"idle", "done", "crashed"}
    /\ pc' = [pc EXCEPT ![e] = "crashed"]
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, entry, tries, pending, saved, holder>>

\* The thread's lock is released: the holder's start/resume returned, which is
\* after LangGraph joined every task it started, or its process is gone and
\* the OS dropped the flock. Nothing releases it while the holder still runs:
\* no timeout, no lease.
Release(e) ==
    /\ holder = e
    /\ pc[e] \in {"done", "crashed"}
    /\ holder' = 0
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, pc, entry, tries, pending, saved>>

\* Nothing left to run.
Settled ==
    /\ \A e \in Exec : pc[e] \in {"idle", "done", "crashed"}
    /\ UNCHANGED vars

Next ==
    \/ \E e \in Exec :
         StepStarts(e) \/ Get(e) \/ Start(e) \/ Send(e)
           \/ Finish(e) \/ Clear(e) \/ Save(e) \/ Crash(e) \/ Release(e)
    \/ Settled

Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
\* The promises (prd.md invariant 6, C1, K5; ADR 0009).

\* No write or irreversible side effect happens twice for one key.
AtMostOnce == Effects <= 1

\* A `retryable` result tells the brain nothing happened. The brain's retry is a
\* new effect with a new key that no service can dedupe, so it must be true.
RetryableMeansNothingSent == saved.kind = "retryable" => sent = 0

\* A definite result the brain folds is the one the ledger keeps, so every
\* replay returns it too.
BrainSeesLedger ==
    saved.kind \in {"ok", "invalid_args", "permanent"} =>
        ledger = [status |-> "done", result |-> saved]

\* At most one live execution of the step at a time: the promise LangGraphHost
\* makes so that the two findings in SKILL.md can't happen.
Live(e) == pc[e] \notin {"idle", "done", "crashed"}
SingleLiveExecution == \A d, e \in Exec : d # e => ~(Live(d) /\ Live(e))

\* A done entry is never overwritten or cleared.
DoneIsFinal == [][ledger.status = "done" => ledger' = ledger]_vars

TypeOK ==
    /\ idempotent \in BOOLEAN
    /\ ledger.status \in {"absent", "started", "done"}
    /\ pc \in [Exec -> {"idle", "get", "start", "send", "finish", "clear",
                        "return", "done", "crashed"}]
    /\ entry \in [Exec -> {"none", "claimed", "started"}]
    /\ holder \in 0..Executions
=============================================================================
