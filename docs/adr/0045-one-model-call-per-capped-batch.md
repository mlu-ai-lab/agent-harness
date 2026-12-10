# 0045 · A capped agent makes one model call per batch

Status: proposed for Mi's review in the PR for #84, 2026-12-10

- With a cost cap in force, a batch that holds more than one `CallLLM` fails the agent before any of it starts (`failed`, error `a batch with <n> model calls can't be held to the cost cap; a capped agent makes one model call per batch`, no steps or usage charged). Reason: the kernel checks the spend once per batch and the calls run together (invariant 4), so each of them could overshoot; K11 allows one call per running agent, and a cap the kernel can't enforce fails closed, as ADR 0040 does for a model with no price.
- The batch is still checked first (`check_batch`), and the rule comes before the spent-cap check. Reason: a cap never hides a brain bug, and a batch the cap can never accept should say why, not report `cost budget spent`.
- An uncapped agent's batch may hold any number of model calls. Reason: with no cap there is no bound to keep, and the rule changes nothing for a run that never asked for one.
- Rejected: running a capped agent's model calls one after another, each checked against the ones before (the #49 arena's codex candidate). Reason: invariant 4 starts a batch's effects in listed order and runs them together; delaying a call past its later siblings bends both, and it moves LangGraph task positions.
- Rejected: giving each model call a share, like a delegation. Reason: a call's cost is known only when it returns, so a share stops nothing; the overshoot stays one call per model call.
- `CostCap.tla` lets every agent's batch hold up to two model calls and checks `OneCallInFlight` beside `Bounded`; the `several-calls-in-a-capped-batch` mutant drops this rule and breaks `Bounded`. Reason: the bound counts one call per running agent, which holds only while a capped agent has one call in flight.
- No brain emits two model calls in one batch today (`ToolLoopBrain` makes one per turn). Reason: the rule costs nothing now; a brain that wants parallel model calls under a cap should delegate them to sub-agents, which split the cap into shares.
