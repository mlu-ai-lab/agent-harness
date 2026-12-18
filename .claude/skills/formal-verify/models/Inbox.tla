------------------------------- MODULE Inbox -------------------------------
EXTENDS Naturals, FiniteSets

\* InboxTransactions.take and boundary commit marks with the recorded read.
\* Every message here is eligible at the final boundary of a normally ending run.

CONSTANTS Entries, Boundaries, Epochs
VARIABLES queued, marks, reads, first, saved, epoch, staleWrite, closed

vars == <<queued, marks, reads, first, saved, epoch, staleWrite, closed>>
Messages == 1..Entries
Steps == 1..Boundaries
Absent == {0}

Init ==
    /\ queued = {}
    /\ marks = [m \in Messages |-> 0]
    /\ reads = [s \in Steps |-> Absent]
    /\ first = reads
    /\ saved = {}
    /\ epoch = 1
    /\ staleWrite = FALSE
    /\ closed = FALSE

\* Any sender may enqueue. The execution's token does not authorize a sender.
Put(m) ==
    /\ m \notin queued
    /\ ~closed
    /\ queued' = queued \cup {m}
    /\ UNCHANGED <<marks, reads, first, saved, epoch, staleWrite, closed>>

\* A kill before or after the commit, or a lost lock and another execution.
\* Neither the database nor any completed checkpoint loses its saved state.
Reacquire ==
    /\ epoch < Epochs
    /\ epoch' = epoch + 1
    /\ UNCHANGED <<queued, marks, reads, first, saved, staleWrite, closed>>

\* At a boundary, mark and freeze the return value in one fenced commit.
\* Having no checkpoint yet is distinct from having no committed read.
Take(s, token, finishing) ==
    /\ s \notin saved
    /\ token = epoch
    /\ ~closed
    /\ IF reads[s] = Absent
       THEN
           LET waiting == {m \in queued : marks[m] = 0}
           IN /\ marks' = [m \in Messages |-> IF m \in waiting THEN s ELSE marks[m]]
              /\ reads' = [reads EXCEPT ![s] = waiting]
              /\ first' = IF first[s] = Absent THEN [first EXCEPT ![s] = waiting] ELSE first
              /\ staleWrite' = (staleWrite \/ token # epoch)
              /\ closed' = (finishing /\ waiting = {})
       ELSE UNCHANGED <<marks, reads, first, staleWrite, closed>>
    /\ UNCHANGED <<queued, saved, epoch>>

Save(s) ==
    /\ reads[s] # Absent
    /\ s \notin saved
    /\ saved' = saved \cup {s}
    /\ UNCHANGED <<queued, marks, reads, first, epoch, staleWrite, closed>>

Next ==
    \/ \E m \in Messages : Put(m)
    \/ Reacquire
    \/ \E s \in Steps, token \in 1..epoch, finishing \in BOOLEAN : Take(s, token, finishing)
    \/ \E s \in Steps : Save(s)
    \/ (closed \/ saved = Steps) /\ UNCHANGED vars

Spec == Init /\ [][Next]_vars

FrozenRead == reads = first
MarkHasResult ==
    \A m \in queued :
        marks[m] # 0 => reads[marks[m]] # Absent /\ m \in reads[marks[m]]
ReadHasMark ==
    \A s \in Steps :
        reads[s] # Absent => \A m \in reads[s] : m \in queued /\ marks[m] = s
NoStaleConsumption == ~staleWrite
FinishDrainsInbox == closed => \A m \in queued : marks[m] # 0

=============================================================================
