--------------------------- MODULE SpendLimits ----------------------------
EXTENDS Naturals, FiniteSets

CONSTANTS Workers, Limit, Ceiling, Allowance
Windows == {"user", "tenant"}
Periods == 0..1
Keys == Windows \X Periods
None == 2
Questions == Workers \X Periods

VARIABLES period, spent, grants, count, waiting, flight, marked, breached

vars == <<period, spent, grants, count, waiting, flight, marked, breached>>

Init ==
    /\ period = 0
    /\ spent = [k \in Keys |-> IF k = <<"tenant", 0>> THEN 1 ELSE 0]
    /\ grants = {}
    /\ count = [q \in Questions |-> 0]
    /\ waiting = [w \in Workers |-> None]
    /\ flight = [w \in Workers |-> None]
    /\ marked = [w \in Workers |-> 0]
    /\ breached = FALSE

KeysAt(p) == {<<w, p>> : w \in Windows}
Hard(p) == \E k \in KeysAt(p) : spent[k] >= Ceiling
Soft(p) ==
    \E k \in KeysAt(p) :
        spent[k] >= Limit + (IF k[1] = "user"
                            THEN Allowance * Cardinality({q \in grants : q[2] = p})
                            ELSE 0)

\* The live check and mark admit one provider call. Concurrent charges can
\* land while it is in flight. Rollover leaves its period pinned.
Start(w) ==
    /\ flight[w] = None
    /\ waiting[w] = None
    /\ marked[w] < 2
    /\ ~Hard(period) /\ ~Soft(period)
    /\ breached' = (breached \/ Hard(period))
    /\ flight' = [flight EXCEPT ![w] = period]
    /\ marked' = [marked EXCEPT ![w] = @ + 1]
    /\ UNCHANGED <<period, spent, grants, count, waiting>>

\* A return or recovery of a lost call posts its price before this worker
\* can Start again. This abstracts the batch of deduplicated entries.
Charge(w) ==
    /\ flight[w] # None
    /\ spent' = [k \in Keys |-> spent[k] + (IF k[2] = flight[w] THEN 1 ELSE 0)]
    /\ flight' = [flight EXCEPT ![w] = None]
    /\ UNCHANGED <<period, grants, count, waiting, marked, breached>>

Ask(w) ==
    /\ flight[w] = None
    /\ waiting[w] = None
    /\ ~Hard(period) /\ Soft(period)
    /\ waiting' = [waiting EXCEPT ![w] = period]
    /\ UNCHANGED <<period, spent, grants, count, flight, marked, breached>>

\* A kill after the grant write can replay Apply. The question keeps the
\* period where it was asked.
Apply(w) ==
    /\ waiting[w] # None
    /\ LET q == <<w, waiting[w]>> IN
        /\ grants' = grants \cup {q}
        /\ count' = [count EXCEPT ![q] = @ + (IF q \in grants THEN 0 ELSE 1)]
    /\ UNCHANGED <<period, spent, waiting, flight, marked, breached>>

Resume(w) ==
    /\ waiting[w] # None
    /\ <<w, waiting[w]>> \in grants
    /\ waiting' = [waiting EXCEPT ![w] = None]
    /\ UNCHANGED <<period, spent, grants, count, flight, marked, breached>>

Roll ==
    /\ period = 0
    /\ period' = 1
    /\ UNCHANGED <<spent, grants, count, waiting, flight, marked, breached>>

Next ==
    \/ \E w \in Workers : Start(w) \/ Charge(w) \/ Ask(w) \/ Apply(w) \/ Resume(w)
    \/ Roll
    \/ UNCHANGED vars

Spec == Init /\ [][Next]_vars

TypeOK ==
    /\ period \in Periods
    /\ spent \in [Keys -> Nat]
    /\ grants \subseteq Questions
    /\ count \in [Questions -> Nat]
    /\ waiting \in [Workers -> Periods \cup {None}]
    /\ flight \in [Workers -> Periods \cup {None}]
    /\ marked \in [Workers -> 0..2]
    /\ breached \in BOOLEAN

NoStartAtCeiling == ~breached
AllowanceOnce == \A q \in Questions : count[q] <= 1
=============================================================================
