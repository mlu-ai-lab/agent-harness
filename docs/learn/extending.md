# How do I extend the harness?

## Where should a new integration go?

Implement a harness-owned port at the boundary where the kernel or a feature needs an external capability. Put the dependency import in the adapter and assemble it from the higher layer. Add conformance coverage for the same port promises other adapters meet. This keeps a provider upgrade from becoming a change to the shared execution rules. [PRD §4–5](../../prd.md#4-invariants-must-always-hold) · [ADR 0065](../adr/0065-ideas-from-pi.md) · [Test plan](../test-plan.md)

## Where should policy and I/O go?

Use pure checks to admit, block or require approval for a call. A port wrapper runs within the durable step and can do I/O. An observer receives copies of run facts for tracing or reporting. It returns no decision to the agent. [Extension protocol](../../kernel/pipeline.py "symbol:Extension") · [Observer protocol](../../kernel/observer.py "symbol:Observer") · [ADR 0013](../adr/0013-observers.md)

This method in [Extension.check](../../kernel/pipeline.py "symbol:Extension.check") expresses a policy verdict.

```python
def check(self, call: CallTool, ctx: CheckContext) -> Allow | Block | NeedsApproval:
    raise NotImplementedError
```

[View on GitHub](../../kernel/pipeline.py "symbol:Extension.check")

## Where do I find contribution rules?

Use the [agent rules](../../AGENTS.md) for test ownership and architectural constraints, and the [team runbook](../RUNBOOK.md) for the Orca workflow. The [domain docs](../agents/domain.md) explain where terms and decisions live. The [issue tracker guide](../agents/issue-tracker.md) and [triage labels](../agents/triage-labels.md) describe the team's GitHub workflow.
