**Gate**:
The kernel's part of an agent's loop that screens every tool call and `RunAgent` a brain emits before the host runs it. For each tool call it runs the pure stages (allowlist, validate, guardrails, checks), issues the question for a gated call, and settles rejections and denials itself. It turns each accepted `RunAgent` into a delegation. It runs inside the agent's own durable step.
_Avoid_: guard, middleware, pipeline (the gate runs only its pure stages)
