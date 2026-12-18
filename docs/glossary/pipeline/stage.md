**Stage**:
An extension's fixed place in the pipeline: allowlist, validate, guardrails, approval, ledger, tool, redact, events, in that order. Port wrappers and `model_view` run in stage order.
_Avoid_: phase, step (a step is durable work)
