# 0027 · Cost recording and a per-run cost cap enforced by the kernel

Status: proposed for Mi's review in the M1a spec PR, 2026-12-10 (M1a grilling)

- Every model call reports `Usage`: input, output, cache read and cache write tokens, and `cost_usd` from `genai-prices` (P5). `AgentResult.usage` sums a run, sub-agents included. Reason: cost per run is the first number an operator asks for.
- `ModelResult.usage` becomes the typed `Usage`, and `Observer.effect_finished` receives it. Reason: `dict[str, int]` can't hold a cost in dollars.
- `max_cost_usd` is optional per agent (`make_agent`, markdown) and per run (`Host.start`, `Harness.run`); the tighter cap applies. Reason: an agent author and a caller both have a reason to cap spend.
- The kernel checks the spend before each model call and shares the cap across sub-agents like the step budget. Reason: a brain-level check would let a custom brain or a sub-agent tree overspend.
- In-flight calls can overshoot the cap by at most one model call per running agent. Reason: the kernel checks before a call; it can't know the cost of a call until it returns.
- A spent cap returns `stopped` with error `cost budget spent`, the finished work and the side effects. Reason: the caller must see which irreversible actions already ran.
- With a cap set, a model with no price fails the run. Reason: a cap that can't be enforced must fail closed.
- Replay serves recorded usage and makes no live calls. Reason: replay is free, and a cap stops a replay where it stopped the run, so replay stays faithful.
- `max_cost_usd` sits on `make_agent`, not on `ToolLoopBrain` as first proposed. Reason: the kernel enforces it, like `max_steps`, so every brain gets it.
- This is a kernel change: it needs this ADR and a passing crash suite (invariant 17). Per-user and per-tenant budgets come in M1b with K6. Reason: they need the run context.
