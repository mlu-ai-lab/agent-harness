# What do people ask about Agent Harness?

## Is a thread the same thing as a run?

A thread can hold several runs. A new task on a thread starts a new run with a fresh run ID. A same-agent thread continuation can carry the previous finished state when the brain supports it. Resuming a pause keeps the existing run ID. [PRD §3](../../prd.md#3-terms) · [ADR 0095](../adr/0095-thread-continuation.md) · [Run identity glossary](../glossary/effects-and-identity/run-id.md)

Use `Host.start(..., fresh=True)` or send `"fresh": true` when creating a run over HTTP to start without that carried state. The thread keeps its prior run records. If the fresh run finishes successfully, the next run can continue from its state. [ADR 0184](../adr/0184-fresh-start-on-a-thread.md)

## How does a parent agent call a child?

A Markdown agent declares child names in `delegates`. The harness presents each child to the parent under a generated tool name. The example lead sees `ask_counter` because it declares `counter`. [Lead agent](../../examples/counter/agents/lead.md) · [ADR 0018](../adr/0018-simple-agent-api.md)

[delegate_tool](../../agents/harness.py "symbol:delegate_tool") implements the naming convention.

```python
def delegate_tool(agent: str) -> str:
    """The tool a markdown agent calls to run `agent`."""
    return f"ask_{agent}"
```

[View on GitHub](../../agents/harness.py "symbol:delegate_tool")

## Why did a run stop before spending its full cap?

Model admission can stop a run when its remaining budget cannot cover the next request's cost ceiling. The run's own cap, the agent's cap and the run context's budget can each be the binding limit. Inspect the run to see its steps and usage. [Harness.run](../../agents/harness.py "symbol:Harness.run") · [ADR 0078](../adr/0078-lost-calls-at-the-request-ceiling.md) · [ADR 0122](../adr/0122-inspector-and-fork-as-built.md)

## Where can I look up a term or a requirement?

Use the [glossary index](../../GLOSSARY.md) for the project's vocabulary and the [component register](../../prd.md#6-component-register) for requirement IDs. The [test plan](../test-plan.md) maps those requirements to test IDs and suites.
