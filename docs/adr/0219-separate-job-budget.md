# 0219 · Give training jobs their own campaign budget

Status: proposed for Mi’s review (M4, 20 December 2026).

A job-budget add-on enforces the approved plan’s campaign limit in job-minutes locally, or in dollars when the runner reports monetary cost. Refuse any launch that would exceed the approved budget and use a durable question to ask the owner to raise it. The kernel cost cap (K11) continues to account only for model calls.

Reason: The owner can bound compute spending across runs independently of model spending.

Tickets: [#425](https://github.com/mlu-ai-lab/agent-harness/issues/425).
