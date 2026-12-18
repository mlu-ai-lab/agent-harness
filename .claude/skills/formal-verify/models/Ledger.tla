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
(*   runtimes/langgraph.py LangGraphHost._execution, the savers' writes    *)
(*   contract/sqlite.py   SQLiteThreadLock, fenced_transaction             *)
(*   ports/postgres.py    PostgresThreadLock, fenced_transaction           *)
(*   ports/postgres.py    PostgresLeaseStore.claim/renew (S7)              *)
(*   server/worker.py     Worker (its lease, renewed or let expire)        *)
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
    Fence,        \* TRUE: a step starts only under the thread's lock (LangGraphHost)
    Tokens,       \* TRUE: every write checks the writer's token in its transaction (C6)
    LockLoss,     \* TRUE: the lock can drop while its holder runs (a Postgres session)
    Leases        \* TRUE: the lock is a worker's lease, which expires unless renewed (S7)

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
    holder,       \* the execution holding the thread's lock, or 0 when it is free
    token,        \* the thread's token: its `thread_fences` row, bumped by each acquire
    held          \* the token each execution's fence carries, 0 before it starts

lock == <<holder, token, held>>
vars == <<idempotent, maxAttempts, ledger, sent, calls, pc, entry, tries, pending, saved, lock>>

Exec == 1..Executions
\* Model one v1 run, an original v1 holder, a waiting v2 worker and v1
\* replacements. The non-lease checks keep all their original executions.
SameCode(e) == e # 2
Over == {"done", "crashed", "fenced"}             \* an execution that has stopped
Writes == {"start", "finish", "clear", "return"}  \* about to write: ledger or checkpoint
Checked == {"get"} \cup Writes                     \* about to check its token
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
    /\ token = 0
    /\ held = [e \in Exec |-> 0]

\* The runtime (re)starts the step: the first run, or a replay after a crash
\* before the step result was saved. Same scope, so same idempotency key.
\* With Overlap, a replay is tried while an earlier execution still runs: a
\* worker presumed dead that is slow or stopped. With Fence, LangGraphHost's
\* start/resume first takes the thread's lock (ThreadLock.acquire: a non-blocking
\* flock or advisory lock); a caller that can't take it gets ThreadBusy and runs
\* nothing. One that can bumps the thread's token; its fence carries the new one.
StepStarts(e) ==
    /\ pc[e] = "idle"
    /\ saved = NoResult
    /\ \A d \in 1..(e - 1) : (Leases /\ ~SameCode(d)) \/ pc[d] # "idle"
    /\ Leases => SameCode(e)
    /\ Overlap \/ \A d \in Exec \ {e} : pc[d] \in {"idle", "crashed", "fenced"}
    /\ Fence => holder = 0
    /\ pc' = [pc EXCEPT ![e] = "get"]
    /\ holder' = IF Fence THEN e ELSE holder
    /\ token' = IF Fence THEN token + 1 ELSE token
    /\ held' = IF Fence THEN [held EXCEPT ![e] = token'] ELSE held
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, entry, tries, pending, saved>>

\* An execution whose fence is no longer the thread's: another acquired since.
Stale(e) == Fence /\ held[e] # token

\* A write's transaction reads the thread's token before it writes, and no
\* acquire can bump the token in between (fenced_transaction), so the check
\* and the write are one action. With Tokens, only the current token writes.
Current(e) == Tokens => ~Stale(e)

\* _claim: store.get(key), then the checks at the top of run(). The read
\* decides whether to send, so it checks the token like a write: a stale
\* holder that read the new holder's claim would send on it, and the new
\* holder could then clear its own claim and return `retryable`.
\* LedgerIndex.record (#6) runs just before, but only writes `ledger_scopes`,
\* which no ledger decision reads, so it is folded into StepStarts.
Get(e) ==
    /\ pc[e] = "get"
    /\ Current(e)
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
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, tries, saved, lock>>

\* _claim: store.start(key), an INSERT that raises KeyError if the row exists.
Start(e) ==
    /\ pc[e] = "start"
    /\ Current(e)
    /\ IF ledger.status = "absent"
         THEN /\ ledger' = [status |-> "started", result |-> NoResult]
              /\ entry' = [entry EXCEPT ![e] = "claimed"]
              /\ pc' = [pc EXCEPT ![e] = "send"]
         ELSE /\ pc' = [pc EXCEPT ![e] = "get"]     \* KeyError: loop to get
              /\ UNCHANGED <<ledger, entry>>
    /\ UNCHANGED <<idempotent, maxAttempts, sent, calls, tries, pending, saved, lock>>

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
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, entry, saved, lock>>

\* store.finish(key, result): UPDATE ... WHERE status='started'.
Finish(e) ==
    /\ pc[e] = "finish"
    /\ Current(e)
    /\ ledger' = IF ledger.status = "started"
                   THEN [status |-> "done", result |-> pending[e]]
                   ELSE ledger
    /\ pc' = [pc EXCEPT ![e] = "return"]
    /\ UNCHANGED <<idempotent, maxAttempts, sent, calls, entry, tries, pending, saved, lock>>

\* store.clear(key): DELETE ... WHERE status='started'.
Clear(e) ==
    /\ pc[e] = "clear"
    /\ Current(e)
    /\ ledger' = IF ledger.status = "started" THEN Absent ELSE ledger
    /\ pc' = [pc EXCEPT ![e] = "return"]
    /\ UNCHANGED <<idempotent, maxAttempts, sent, calls, entry, tries, pending, saved, lock>>

\* ToolStep.run returned; the runtime saves the step result, a checkpoint
\* write (put_writes) that checks the token like every other. The first save
\* wins: a saved step is reused, never redone ("Durable step", prd.md).
Save(e) ==
    /\ pc[e] = "return"
    /\ Current(e)
    /\ saved' = IF saved = NoResult THEN pending[e] ELSE saved
    /\ pc' = [pc EXCEPT ![e] = "done"]
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, entry, tries, pending, lock>>

\* A write, or the ledger read, under a stale fence: its transaction raises
\* StaleFence and writes nothing, and the step ends there, so the runtime
\* saves nothing either.
Refuse(e) ==
    /\ pc[e] \in Checked
    /\ ~Current(e)
    /\ pc' = [pc EXCEPT ![e] = "fenced"]
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, entry, tries, pending, saved, lock>>

\* The process dies. Covers a crash before the claim, between claim and send,
\* between send and record (unknown outcome), and after the record but
\* before the runtime saved the step result.
Crash(e) ==
    /\ pc[e] \notin {"idle"} \cup Over
    /\ pc' = [pc EXCEPT ![e] = "crashed"]
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, entry, tries, pending, saved, lock>>

\* The thread's lock is released: the holder's start/resume returned, which is
\* after LangGraph joined every task it started, or its process is gone and
\* the OS dropped the flock. Without LockLoss nothing releases it while the
\* holder still runs: no timeout, no lease. With LockLoss it can drop while
\* the holder runs on, as the server drops a Postgres session's advisory lock
\* with its connection. The token stays; the next acquire bumps it.
Release(e) ==
    /\ holder = e
    /\ LockLoss \/ pc[e] \in Over
    /\ holder' = 0
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, pc, entry, tries, pending, saved, token, held>>

\* A worker's lease ends while it still runs: it was killed before its
\* release, froze, or could not renew in time (S7). The lease row keeps its
\* token; the next claim (StepStarts: PostgresLeaseStore.claim, which takes an
\* expired lease and bumps the thread's token in the same transaction) takes
\* the run over with a higher one.
Expire(e) ==
    /\ Leases
    /\ holder = e
    /\ holder' = 0
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, pc, entry, tries, pending, saved, token, held>>

\* PostgresLeaseStore.renew: UPDATE ... WHERE the row's token is the lease's
\* and the thread's. A lease that expired with nobody taking it renews; a
\* stale one raises StaleFence and changes nothing.
Renew(e) ==
    /\ Leases
    /\ holder = 0
    /\ pc[e] \notin {"idle"} \cup Over
    /\ held[e] = token  \* no claim since its own
    /\ holder' = e
    /\ UNCHANGED <<idempotent, maxAttempts, ledger, sent, calls, pc, entry, tries, pending, saved, token, held>>

\* Nothing left to run.
Settled ==
    /\ \A e \in Exec : pc[e] \in {"idle"} \cup Over
    /\ UNCHANGED vars

Next ==
    \/ \E e \in Exec :
         StepStarts(e) \/ Get(e) \/ Start(e) \/ Send(e) \/ Finish(e)
           \/ Clear(e) \/ Save(e) \/ Refuse(e) \/ Crash(e) \/ Release(e)
           \/ Expire(e) \/ Renew(e)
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
Live(e) == pc[e] \notin {"idle"} \cup Over
SingleLiveExecution == \A d, e \in Exec : d # e => ~(Live(d) /\ Live(e))

\* No write by an execution whose token is stale ever lands (C6, ADR 0050): a
\* step in which such an execution acts at a write changes no ledger row and
\* no saved step result.
StaleFenceNeverWrites ==
    [][\A e \in Exec :
         (Stale(e) /\ pc[e] \in Writes /\ pc'[e] # pc[e]) => UNCHANGED <<ledger, saved>>]_vars

\* The lease table names only the thread's current token (S7, ADR 0106): once
\* taken over, a holder never holds the run again, so one worker holds it.
LeaseIsCurrent == holder # 0 => held[holder] = token

\* A worker of another code version never entered the run, even after expiry.
LeaseVersionMatches == \A e \in Exec : pc[e] # "idle" => SameCode(e)

\* A done entry is never overwritten or cleared.
DoneIsFinal == [][ledger.status = "done" => ledger' = ledger]_vars

TypeOK ==
    /\ idempotent \in BOOLEAN
    /\ ledger.status \in {"absent", "started", "done"}
    /\ pc \in [Exec -> {"idle", "get", "start", "send", "finish", "clear",
                        "return", "done", "crashed", "fenced"}]
    /\ entry \in [Exec -> {"none", "claimed", "started"}]
    /\ holder \in 0..Executions
    /\ token \in 0..Executions
    /\ held \in [Exec -> 0..Executions]
=============================================================================
