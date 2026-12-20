# 0222 · Approve the planner’s plan before starting the executor

Status: proposed for Mi’s review (M4, 20 December 2026).

A planner with a critic sub-agent proposes hypotheses, phases, jobs and a job budget in a plan document. The existing approval gate shows the plan and budget in a web approval card. Approval starts a separate executor run on the approved plan. Rejection with a note returns to the planner for revision, including any requested edits. The executor asks the owner before changing the approved plan.

Reason: The owner controls direction and spending before any job starts.

Tickets: [#425](https://github.com/mlu-ai-lab/agent-harness/issues/425), [#426](https://github.com/mlu-ai-lab/agent-harness/issues/426).
