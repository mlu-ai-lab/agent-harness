# 0224 · Handle routine failures from a runbook

Status: proposed for Mi’s review (M4, 20 December 2026).

The executor follows a runbook file. Retry once on infrastructure error and drop a job on out-of-memory or exploding loss. Record each retry or drop and its reason in the journal. By default the executor asks the owner to exceed the budget or change the plan. The ask-on-every-failure setting also sends each failure to the owner for a decision.

Reason: Routine failures can be handled without interrupting the owner, with a record of what happened.

Tickets: [#426](https://github.com/mlu-ai-lab/agent-harness/issues/426), [#428](https://github.com/mlu-ai-lab/agent-harness/issues/428).
