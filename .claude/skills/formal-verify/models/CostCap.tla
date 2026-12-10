------------------------------ MODULE CostCap ------------------------------
(***************************************************************************)
(* The cost cap of one run (K11): a root agent that makes model calls,     *)
(* then delegates one batch of concurrent children, each with a share of   *)
(* what the root has left, then calls again. A brain may put up to         *)
(* BatchCalls model calls in a batch; a capped agent fails such a batch    *)
(* before it starts unless it holds one (ADR 0045). Calls cost 1..MaxCost  *)
(* units, known only when the call returns. A kill can hit at any point;   *)
(* the resumed run re-derives every spend from the saved results.          *)
(*                                                                         *)
(* A kill loses the calls in flight, which the provider may have billed.   *)
(* Each capped call is marked durably before it starts; a step that runs   *)
(* again charges each earlier mark (a lost call) at its agent's basis, the *)
(* most a saved call it knows of cost, before it calls again, and stops    *)
(* the agent instead when that charge spends what the call may draw on.    *)
(* With no basis it charges everything left (ADR 0062).                    *)
(*                                                                         *)
(* Code this model follows (see SKILL.md for the coverage record):         *)
(*   kernel/agent.py     run_agent (the check before a batch that calls a  *)
(*                       model; spend summed from the batch's results),    *)
(*                       _Gate.plan/_metered/_charged/spent                *)
(*   kernel/subagents.py left, cost_shares, spend                          *)
(*   kernel/steps.py     AgentStep.start/run pass the share and the basis  *)
(*                       to the child; ModelStep.run marks, charges, stops *)
(*   kernel/charges.py   lost_charge, MeteredCall                          *)
(*   contract/sqlite.py, ports/postgres.py  the call marks (one upsert)    *)
(*   prd.md              K11, K4; ADR 0027, ADR 0040, ADR 0045, ADR 0062   *)
(*                                                                         *)
(* One action = one atomic thing in the code: the loop's check and the     *)
(* start of a batch (Python between awaits), a call's mark (one upsert),   *)
(* or a model step returning, which LangGraphHost saves before its caller  *)
(* sees it (ADR 0012).                                                     *)
(* Dollars are whole units here; cost_shares rounds down the same way.     *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS
    Cap,         \* the run's cap, the tighter of the agent's and the run's
    MaxCost,     \* the most one model call can cost
    Kids,        \* children in the root's one delegation batch
    MaxCalls,    \* model calls each agent makes at most (keeps the model finite)
    BatchCalls,  \* model calls a brain may put in one batch
    MaxCrashes   \* kills of the process

Root == 0
KidIds == 1..Kids
Agents == {Root} \cup KidIds
Running == 1 + Kids   \* agents that can have a model call in flight at once

VARIABLES
    phase,     \* root: before, batch (children running), after, ended; child: idle, running, ended
    inflight,  \* model steps each agent has started and not yet saved
    sent,      \* of those, the ones marked and sent to the provider
    marks,     \* each agent's call marks at its current model step: durable
    big,       \* the most one of each agent's saved model calls cost (0: none yet)
    inh,       \* the basis each child was delegated with: the root's `big` then
    stop,      \* an agent whose lost calls spent its budget: it calls no more
    paid,      \* what each agent's saved model results cost: the durable spend
    calls,     \* saved model calls per agent
    share,     \* each child's share, fixed when the batch starts
    rem,       \* what the root had left when the batch started (saved results only)
    mem,       \* what each agent saw return live in this process: lost on a kill
    billed,    \* what the provider charged, calls lost to a kill included
    breach,    \* a model call started while its agent's saved spend was at its budget
    crashes

vars == <<phase, inflight, sent, marks, big, inh, stop, paid, calls, share, rem,
          mem, billed, breach, crashes>>

RECURSIVE SumOver(_, _)
SumOver(f, S) == IF S = {} THEN 0
                 ELSE LET x == CHOOSE x \in S : TRUE IN f[x] + SumOver(f, S \ {x})

Max(a, b) == IF a > b THEN a ELSE b

\* An agent's spend from per-agent costs `f`: its own calls, plus for the root
\* every child's whole result once the batch has joined (_Gate.spent, after
\* gate.run returns; the root decides nothing while its batch runs).
SpendOf(f, a) ==
    IF a = Root
      THEN f[Root] + (IF phase[Root] \in {"after", "ended"} THEN SumOver(f, KidIds) ELSE 0)
      ELSE f[a]

\* The promise, from saved results only.
Spent(a) == SpendOf(paid, a)
\* What the code counts: run_agent's `spent`, summed from the results the
\* runtime returns, which on a resume are the saved ones.
Counted(a) == SpendOf(paid, a)

Budget(a) == IF a = Root THEN Cap ELSE share[a]

\* cost_shares: equal shares rounded down; what rounding leaves stays with the parent.
Split(r) == [k \in KidIds |-> r \div Kids]

\* _Gate.plan, MeteredCall.left: what an agent's model call may draw on. The
\* root's call in its batch of delegations draws on what the shares leave.
Left(a) == IF a = Root /\ phase[Root] = "batch"
             THEN rem - SumOver(share, KidIds)
             ELSE Budget(a) - Counted(a)

\* _Gate._metered (`largest`), Delegation.basis: what one lost call is charged,
\* the most a saved call the agent knows of cost; 0 means it has none.
Basis(a) == IF a = Root THEN big[Root] ELSE Max(big[a], inh[a])

\* kernel/charges.py lost_charge: `k` lost calls at the basis; with no basis,
\* everything left (the cap can't be enforced, so it fails closed).
Charge(a, k) == IF Basis(a) = 0 THEN Max(0, Left(a)) ELSE k * Basis(a)
Spends(a, k) == Basis(a) = 0 \/ k * Basis(a) >= Left(a)

\* What the provider billed for a call a kill lost. The trusted assumption of
\* ADR 0062: a lost call costs at most its agent's basis; with no basis, any
\* cost up to MaxCost.
LostCost(a) == IF Basis(a) > 0 THEN Basis(a) ELSE MaxCost

-----------------------------------------------------------------------------
Init ==
    /\ phase = [a \in Agents |-> IF a = Root THEN "before" ELSE "idle"]
    /\ inflight = [a \in Agents |-> 0]
    /\ sent = [a \in Agents |-> 0]
    /\ marks = [a \in Agents |-> 0]
    /\ big = [a \in Agents |-> 0]
    /\ inh = [k \in KidIds |-> 0]
    /\ stop = [a \in Agents |-> FALSE]
    /\ paid = [a \in Agents |-> 0]
    /\ calls = [a \in Agents |-> 0]
    /\ share = [k \in KidIds |-> 0]
    /\ rem = 0
    /\ mem = [a \in Agents |-> 0]
    /\ billed = 0
    /\ breach = FALSE
    /\ crashes = 0

Calling(a) == ~stop[a] /\ IF a = Root THEN phase[Root] \in {"before", "after"} ELSE phase[a] = "running"

\* The model calls a batch may hold. run_agent checks the spend once per batch
\* and starts all `n` together, so a capped agent's batch with more than one
\* fails before it starts (ADR 0045); every agent here is capped.
Batch(a, n) == n <= 1 /\ calls[a] + n <= MaxCalls

\* run_agent: `left(cap, spent) <= 0` stops the agent before a batch that
\* calls a model; otherwise the batch starts and its `n` calls are in flight.
Call(a, n) ==
    /\ Calling(a)
    /\ inflight[a] = 0
    /\ Batch(a, n)
    /\ Counted(a) < Budget(a)
    /\ inflight' = [inflight EXCEPT ![a] = n]
    /\ breach' = (breach \/ Spent(a) >= Budget(a))
    /\ UNCHANGED <<phase, sent, marks, big, inh, stop, paid, calls, share, rem, mem,
                   billed, crashes>>

\* ModelStep.run: a capped call's mark is saved (SQLiteCallMarks.mark or
\* PostgresCallMarks.mark, one upsert) and returns the step's marks so far; each
\* earlier one is a call a kill lost. If their charge spends what this call may
\* draw on, the step never calls: it saves the charge (ChargedFailure, spent)
\* and run_agent stops the agent. Otherwise the request goes out. The upsert,
\* the check and the send are folded into one action: a kill between them bills
\* here a call the provider never got, which only makes `billed` larger, and a
\* kill before the stop's save runs the step again with one more mark.
Mark(a) ==
    /\ sent[a] < inflight[a]
    /\ LET k == marks[a] IN
       IF k > 0 /\ Spends(a, k)
         THEN /\ paid' = [paid EXCEPT ![a] = @ + Charge(a, k)]
              /\ mem' = [mem EXCEPT ![a] = @ + Charge(a, k)]
              /\ inflight' = [inflight EXCEPT ![a] = @ - 1]
              /\ marks' = [marks EXCEPT ![a] = 0]
              /\ stop' = [stop EXCEPT ![a] = TRUE]
              /\ UNCHANGED sent
         ELSE /\ marks' = [marks EXCEPT ![a] = @ + 1]
              /\ sent' = [sent EXCEPT ![a] = @ + 1]
              /\ UNCHANGED <<paid, mem, inflight, stop>>
    /\ UNCHANGED <<phase, big, inh, calls, share, rem, billed, breach, crashes>>

\* One model step returns with its cost; the runtime saves it first, with the
\* charge for the calls the step lost (ChargedResult.lost), and the step's
\* marks are done with: the next step has its own path.
Return(a, c) ==
    /\ sent[a] > 0
    /\ LET lost == (marks[a] - 1) * Basis(a) IN
         /\ paid' = [paid EXCEPT ![a] = @ + c + lost]
         /\ mem' = [mem EXCEPT ![a] = @ + c + lost]
    /\ inflight' = [inflight EXCEPT ![a] = @ - 1]
    /\ sent' = [sent EXCEPT ![a] = @ - 1]
    /\ marks' = [marks EXCEPT ![a] = 0]
    /\ big' = [big EXCEPT ![a] = Max(@, c)]
    /\ calls' = [calls EXCEPT ![a] = @ + 1]
    /\ billed' = billed + c
    /\ UNCHANGED <<phase, inh, stop, share, rem, breach, crashes>>

\* The root's batch of delegations, maybe with `n` model calls of its own:
\* _Gate.plan gives each child its share of `left(cap, spent)`; the check
\* before a batch that calls a model covers the root's own calls.
Delegate(n) ==
    /\ phase[Root] = "before"
    /\ ~stop[Root]
    /\ inflight[Root] = 0
    /\ LET r == Max(0, Cap - Counted(Root)) IN
         /\ n > 0 => (r > 0 /\ Batch(Root, n))
         /\ share' = Split(r)
    /\ rem' = Max(0, Cap - Spent(Root))
    /\ inh' = [k \in KidIds |-> big[Root]]
    /\ phase' = [a \in Agents |-> IF a = Root THEN "batch" ELSE "running"]
    /\ inflight' = [inflight EXCEPT ![Root] = n]
    /\ breach' = (breach \/ (n > 0 /\ Spent(Root) >= Cap))
    /\ UNCHANGED <<sent, marks, big, stop, paid, calls, mem, billed, crashes>>

\* An agent's loop ends: done, or stopped by its cap or its steps.
End(a) ==
    /\ inflight[a] = 0
    /\ IF a = Root THEN phase[Root] \in {"before", "after"} ELSE phase[a] = "running"
    /\ phase' = [phase EXCEPT ![a] = "ended"]
    /\ UNCHANGED <<inflight, sent, marks, big, inh, stop, paid, calls, share, rem, mem,
                   billed, breach, crashes>>

\* The batch joins once every child has ended and the root's call returned
\* (siblings finish before the brain folds, invariant 4).
Join ==
    /\ phase[Root] = "batch"
    /\ inflight[Root] = 0
    /\ \A k \in KidIds : phase[k] = "ended"
    /\ phase' = [phase EXCEPT ![Root] = "after"]
    /\ UNCHANGED <<inflight, sent, marks, big, inh, stop, paid, calls, share, rem, mem,
                   billed, breach, crashes>>

\* A kill: calls sent are lost (the provider may have charged them, each at
\* most LostCost), and so is everything this process held in memory. The
\* resumed run replays its saved steps, so phases, shares, bases, stops and
\* saved spend come back the same: they derive from saved results only. The
\* marks are durable. A batch the kill cut short is decided again and checked
\* again, from saved spend, and its steps run again under the same marks.
Crash ==
    /\ crashes < MaxCrashes
    /\ phase[Root] # "ended"
    /\ billed' = billed + SumOver([a \in Agents |-> sent[a] * LostCost(a)], Agents)
    /\ inflight' = [a \in Agents |-> 0]
    /\ sent' = [a \in Agents |-> 0]
    /\ mem' = [a \in Agents |-> 0]
    /\ crashes' = crashes + 1
    /\ UNCHANGED <<phase, marks, big, inh, stop, paid, calls, share, rem, breach>>

Settled ==
    /\ phase[Root] = "ended"
    /\ UNCHANGED vars

Next ==
    \/ \E a \in Agents :
          \/ End(a)
          \/ \E n \in 1..BatchCalls : Call(a, n)
          \/ Mark(a)
          \/ \E c \in 1..MaxCost : Return(a, c)
    \/ \E n \in 0..BatchCalls : Delegate(n)
    \/ Join \/ Crash \/ Settled

Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
\* The promises (prd.md K11, K4; ADR 0027, ADR 0040).

\* A model call starts only while its agent's saved spend is under its
\* budget: the run's cap for the root, its share for a child.
NoCallOverBudget == ~breach

\* A batch's shares never sum above what the root had left.
SharesWithinRemaining == SumOver(share, KidIds) <= rem

\* At most one model call per agent is in flight: the reason the bound
\* below can count one call per running agent (K11).
OneCallInFlight == \A a \in Agents : inflight[a] <= 1

\* Saved spend stays within the cap plus one call per running agent.
Bounded == SumOver(paid, Agents) <= Cap + Running * MaxCost

\* What the provider billed stays within the same bound, across every kill:
\* each lost call is charged before its step calls again (ADR 0062).
BilledWithinBound == billed <= Cap + Running * MaxCost

TypeOK ==
    /\ phase[Root] \in {"before", "batch", "after", "ended"}
    /\ \A k \in KidIds : phase[k] \in {"idle", "running", "ended"}
    /\ inflight \in [Agents -> 0..BatchCalls]
    /\ sent \in [Agents -> 0..BatchCalls]
    /\ \A a \in Agents : sent[a] <= inflight[a]
    /\ marks \in [Agents -> 0..(BatchCalls * (MaxCrashes + 1))]
    /\ big \in [Agents -> 0..MaxCost]
    /\ inh \in [KidIds -> 0..MaxCost]
    /\ stop \in [Agents -> BOOLEAN]
    /\ paid \in [Agents -> Nat]
    /\ calls \in [Agents -> 0..MaxCalls]
    /\ share \in [KidIds -> 0..Cap]
    /\ rem \in 0..Cap
    /\ breach \in BOOLEAN
=============================================================================
