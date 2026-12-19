------------------------------- MODULE Outbox -------------------------------
(***************************************************************************)
(* The AG-UI outbox of one thread: runs one after another, each run in     *)
(* segments (one per start/resume call), steps that write one event each   *)
(* and run concurrently, a kill at any point, and a UI that tails the      *)
(* outbox with a cursor.                                                   *)
(*                                                                         *)
(* Code this model follows (see SKILL.md for the coverage record):         *)
(*   contract/outbox.py    Outbox.emit, outbox_key                         *)
(*   contract/sqlite.py    SQLiteOutboxStore.append/read                   *)
(*   ports/postgres.py     PostgresOutboxStore.append/read                 *)
(*   contract/events.py      event_key, Events (which kinds carry a segment) *)
(*   kernel/steps.py       ToolStep writes inside the tool step            *)
(*   contract/model_step.py, contract/agent.py  model and child steps      *)
(*   SQLiteSegmentStore/PostgresSegmentStore, the entrypoint (RUN_STARTED) *)
(*   prd.md                C5, invariant 14; ADR 0014                      *)
(*                                                                         *)
(* One action = one atomic thing in the code. `append` is two: its         *)
(* BEGIN IMMEDIATE transaction looks the key up and inserts (Alloc), then  *)
(* commits (Commit); SQLite's write lock is held in between. On Postgres   *)
(* the transaction's LOCK TABLE outbox IN EXCLUSIVE MODE is that lock, and *)
(* a new row takes one more than MAX(seq) and the retention stubs' last    *)
(* numbers (ADR 0140). SQLite also includes outbox_floor (ADR 0122). A read *)
(* is one SELECT over committed rows.                                     *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS
    Runs,      \* runs started on the thread, one after another
    Steps,     \* steps per run; each writes one per-run event, concurrently
    MaxCalls   \* start/resume calls per run, so segments 0..MaxCalls-1

VARIABLES
    cur,       \* the run in progress (Runs + 1 when all have finished)
    calls,     \* calls made for each run: the segment store, advanced as a call begins
    seg,       \* the segment of the live call
    live,      \* a start/resume call is running (one per thread, ADR 0012)
    body,      \* the run's own body: writes RUN_STARTED, then RUN_FINISHED
    ending,    \* how the live segment ends: "pause" or "finish"
    step,      \* each step of the current run
    rows,      \* the outbox table: seq, key, the event, committed or not, owner
    nextSeq,   \* the next AUTOINCREMENT number
    holding,   \* writers inside an append transaction
    killed,    \* segments a kill ended before their RUN_FINISHED: <<run, segment>>
    delivered, \* what the UI received, in order: the row's seq and event
    cursor     \* how many events the UI has seen; its next read is read(cursor)

vars == <<cur, calls, seg, live, body, ending, step, rows, nextSeq, holding, killed,
          delivered, cursor>>

StepIds == 1..Steps
Body == 0        \* the run's own body, as a writer
Nobody == Steps + 1  \* the owner of a committed row
Writers == {Body} \cup StepIds

\* One event of one run, written in segment n. RUN_STARTED ("S") and
\* RUN_FINISHED ("F") happen once per segment; a step's event ("E", e.g.
\* TOOL_CALL_RESULT) once per run, whichever segment writes it (C5).
Event(r, kind, s, n) == [run |-> r, kind |-> kind, step |-> s, seg |-> n]
PerSegment(ev) == ev.kind \in {"S", "F"}

\* Which events are the same event: the promise, independent of the code.
Identity(ev) == IF PerSegment(ev) THEN <<ev.run, ev.kind, ev.seg>>
                                  ELSE <<ev.run, ev.kind, ev.step>>

\* The stored key the code builds: outbox_key adds thread and run id;
\* event_key names the subject (the step's effect path) and kind, plus the
\* segment for per-segment kinds only.
Key(ev) == <<ev.run, ev.kind, ev.step, IF PerSegment(ev) THEN ev.seg ELSE 0>>

Committed == {row \in rows : row.committed}
MaxSeq(S) == IF S = {} THEN 0
             ELSE CHOOSE m \in {row.seq : row \in S} : \A row \in S : row.seq <= m

-----------------------------------------------------------------------------
Init ==
    /\ cur = 1
    /\ calls = [r \in 1..Runs |-> 0]
    /\ seg = 0
    /\ live = FALSE
    /\ body = "off"
    /\ ending = "none"
    /\ step = [s \in StepIds |-> "todo"]
    /\ rows = {}
    /\ nextSeq = 1
    /\ holding = {}
    /\ killed = {}
    /\ delivered = <<>>
    /\ cursor = 0

\* start/resume: the segment store gives the call its segment before anything runs,
\* and LangGraphHost's thread lock admits one call at a time.
Begin ==
    /\ ~live
    /\ cur <= Runs
    /\ calls[cur] < MaxCalls
    /\ seg' = calls[cur]
    /\ calls' = [calls EXCEPT ![cur] = @ + 1]
    /\ live' = TRUE
    /\ body' = "S"
    /\ UNCHANGED <<cur, ending, step, rows, nextSeq, holding, killed, delivered, cursor>>

\* Writer `w` has an event to write, and which.
Writes(w) == IF w = Body THEN body \in {"S", "F"} ELSE step[w] = "write"
Writing(w) == IF w = Body THEN Event(cur, body, 0, seg) ELSE Event(cur, "E", w, seg)

\* SQLiteOutboxStore.append, first half: BEGIN IMMEDIATE waits for the write
\* lock, then SELECTs the key; only a new key is INSERTed, taking a number.
Alloc(w) ==
    /\ live
    /\ Writes(w)
    /\ w \notin holding
    /\ holding = {}
    /\ LET ev == Writing(w) IN
         IF \E row \in rows : row.key = Key(ev)
           THEN UNCHANGED <<rows, nextSeq>>
           ELSE /\ rows' = rows \cup {[seq |-> nextSeq, key |-> Key(ev), ev |-> ev,
                                       committed |-> FALSE, owner |-> w]}
                /\ nextSeq' = nextSeq + 1
    /\ holding' = holding \cup {w}
    /\ UNCHANGED <<cur, calls, seg, live, body, ending, step, killed, delivered, cursor>>

\* append, second half: COMMIT, which releases the lock. The writer moves on.
Commit(w) ==
    /\ w \in holding
    /\ rows' = {IF row.owner = w THEN [row EXCEPT !.committed = TRUE, !.owner = Nobody]
                                 ELSE row : row \in rows}
    /\ holding' = holding \ {w}
    /\ body' = IF w = Body THEN (IF body = "S" THEN "running" ELSE "done") ELSE body
    /\ step' = IF w = Body THEN step ELSE [step EXCEPT ![w] = "written"]
    /\ UNCHANGED <<cur, calls, seg, live, ending, nextSeq, killed, delivered, cursor>>

\* A step of the run starts once RUN_STARTED is written; steps run
\* concurrently. A saved step is never run again.
StepRuns(s) ==
    /\ live
    /\ body = "running"
    /\ step[s] = "todo"
    /\ step' = [step EXCEPT ![s] = "write"]
    /\ UNCHANGED <<cur, calls, seg, live, body, ending, rows, nextSeq, holding, killed,
                   delivered, cursor>>

\* The durable runtime saves the step's result after its event is written.
Save(s) ==
    /\ live
    /\ step[s] = "written"
    /\ step' = [step EXCEPT ![s] = "saved"]
    /\ UNCHANGED <<cur, calls, seg, live, body, ending, rows, nextSeq, holding, killed,
                   delivered, cursor>>

\* The segment ends: every step saved (the run finishes), or the rest wait for
\* a human (siblings finish before a pause). Either way RUN_FINISHED.
End ==
    /\ live
    /\ body = "running"
    /\ \A s \in StepIds : step[s] \in {"todo", "saved"}
    /\ ending' = IF \A s \in StepIds : step[s] = "saved" THEN "finish" ELSE "pause"
    /\ body' = "F"
    /\ UNCHANGED <<cur, calls, seg, live, step, rows, nextSeq, holding, killed,
                   delivered, cursor>>

\* RUN_FINISHED is committed: the call returns. A finished run makes way for
\* the next run on the thread.
Return ==
    /\ live
    /\ body = "done"
    /\ live' = FALSE
    /\ body' = "off"
    /\ ending' = "none"
    /\ IF ending = "finish"
         THEN /\ cur' = cur + 1
              /\ step' = [s \in StepIds |-> "todo"]
         ELSE UNCHANGED <<cur, step>>
    /\ UNCHANGED <<calls, seg, rows, nextSeq, holding, killed, delivered, cursor>>

\* The process dies anywhere in a call. Uncommitted rows roll back with their
\* numbers; unsaved steps run again in the next call, writing the same keys.
Crash ==
    /\ live
    /\ live' = FALSE
    /\ killed' = IF body = "done" THEN killed ELSE killed \cup {<<cur, seg>>}
    /\ body' = "off"
    /\ ending' = "none"
    /\ step' = [s \in StepIds |-> IF step[s] = "saved" THEN "saved" ELSE "todo"]
    /\ rows' = Committed
    /\ nextSeq' = MaxSeq(Committed) + 1
    /\ holding' = {}
    /\ UNCHANGED <<cur, calls, seg, delivered, cursor>>

\* The UI calls read(cursor): the committed rows numbered above its cursor, in
\* order (one SELECT). It takes the first; reading on takes the rest. Outbox.read
\* returns events without their numbers, so the cursor is a count.
Read ==
    /\ \E row \in Committed : row.seq > cursor
    /\ LET next == CHOOSE row \in Committed :
                     /\ row.seq > cursor
                     /\ \A other \in Committed : other.seq > cursor => row.seq <= other.seq
       IN delivered' = Append(delivered, [seq |-> next.seq, ev |-> next.ev])
    /\ cursor' = cursor + 1
    /\ UNCHANGED <<cur, calls, seg, live, body, ending, step, rows, nextSeq, holding,
                   killed>>

Settled ==
    /\ ~live
    /\ IF cur > Runs THEN TRUE ELSE calls[cur] = MaxCalls
    /\ ~\E row \in Committed : row.seq > cursor
    /\ UNCHANGED vars

Next ==
    \/ Begin \/ End \/ Return \/ Crash \/ Read
    \/ \E w \in Writers : Alloc(w) \/ Commit(w)
    \/ \E s \in StepIds : StepRuns(s) \/ Save(s)
    \/ Settled

Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
\* The promises (prd.md C5, invariant 14; ADR 0014).

Seen == {delivered[i].ev : i \in 1..Len(delivered)}
CaughtUp == ~\E row \in Committed : row.seq > cursor

\* Each event is stored once: one row per event, whatever re-ran.
StoredOnce ==
    \A a, b \in rows : a # b => Identity(a.ev) # Identity(b.ev)

\* The UI receives each event at most once.
DeliveredOnce ==
    \A i, j \in 1..Len(delivered) :
        i # j => Identity(delivered[i].ev) # Identity(delivered[j].ev)

\* The UI never skips an event: everything committed below the furthest row it
\* has received, it has received.
NoneMissed ==
    \A row \in Committed :
        (\E i \in 1..Len(delivered) : delivered[i].seq > row.seq) =>
            \E i \in 1..Len(delivered) : delivered[i].seq = row.seq

\* Once every run has finished and the UI has caught up, it has every step's
\* event of every run: two runs on one thread don't dedupe each other (U34).
EveryEventArrives ==
    (cur > Runs /\ CaughtUp) =>
        \A r \in 1..Runs, s \in StepIds :
            \E ev \in Seen : Identity(ev) = <<r, "E", s>>

\* Every step's event belongs to a started AG-UI run: the RUN_STARTED of the
\* segment that wrote it is stored before it.
InsideStartedSegment ==
    \A row \in Committed :
        row.ev.kind = "E" =>
            \E start \in Committed :
                /\ Identity(start.ev) = <<row.ev.run, "S", row.ev.seg>>
                /\ start.seq < row.seq

\* A segment a kill ended never gets a RUN_FINISHED: it stays open (X3, X6).
KilledStaysOpen ==
    \A row \in Committed :
        row.ev.kind = "F" => <<row.ev.run, row.ev.seg>> \notin killed

\* A committed event is never changed or removed: the UI may have shown it.
FirstWins == [][\A row \in Committed : row \in Committed']_vars

TypeOK ==
    /\ cur \in 1..(Runs + 1)
    /\ body \in {"off", "S", "running", "F", "done"}
    /\ step \in [StepIds -> {"todo", "write", "written", "saved"}]
    /\ holding \subseteq Writers
    /\ cursor \in Nat
=============================================================================
