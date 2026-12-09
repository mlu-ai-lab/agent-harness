# 0006 · The pipeline's pure stages run in a gate around the Runtime

Status: proposed for Mi's review in #3, 2026-12-09

- `run_agent` wraps the host's `Runtime` in a kernel gate that runs allowlist → validate → guardrails → `check` for every `CallTool` before the runtime sees it. Reason: every host gets the checks without reimplementing them, as ADR 0002 requires.
- The host passes its `ArgsValidator` to `run_agent`. Reason: validation is pure, so it belongs in the loop, but the validator is injected into the host (ADR 0004).
- A rejection before validation (an unknown tool, or a `Block` from an `ALLOWLIST`-stage extension, including a call limit) is `invalid_args`. A `Block` after validation is `permanent`. Reason: invariant 11 makes a tool the agent wasn't given `invalid_args`, and a guardrail block won't go away if the model fixes its arguments.
- Call counts (dispatched calls per tool) and `invalid_args` strikes live in the gate for one agent run, never in brain state. Strikes are counted after the batch joins, in listed order. Reason: replay rebuilds both counts the same way, and the order siblings finish in never changes which call becomes `permanent`.
- `model_view` runs in the gate on each `CallLLM`'s messages. Port wrappers are applied by the host, because only the host holds the ports. Reason: pure hooks stay in the kernel and I/O stays in the host's durable steps.
- Until #5 lands, a `NeedsApproval` verdict raises `NotImplementedError`. Reason: an explicit gap is safer than running a gated call (ADR 0005).
