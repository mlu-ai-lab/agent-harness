# How does the core loop run an agent?

## What does the brain do?

A brain supplies initial state with `start`, proposes work with `decide`, and incorporates outcomes with `fold`. A brain's effects describe work such as calling a model, calling a tool, running a child or asking a human. The runtime carries out that work through ports. Keeping decisions pure lets the runtime rebuild state from saved results. [PRD §4](../../prd.md#4-invariants-must-always-hold) · [ADR 0005](../adr/0005-runtime-independent-loop.md) · [Brain glossary](../glossary/agents/brain.md)

## What does a decision look like without a model?

This method is from `RuleCounter` in [examples/counter/demo.py](../../examples/counter/demo.py "symbol:RuleCounter.decide"). The counter requests a tool while its count is missing. Once `fold` has stored the result, the next decision ends the run with `Done`.

```python
def decide(self, state: CounterState) -> list[Effect]:
    if state.count is None:
        call = ToolCall(id="c1", name="count_words", args={"text": state.task})
        return [CallTool(effect_id="tool:0.0", call=call)]
    return [Done(answer=f"[rule-based counter] {state.count} words")]
```

[View on GitHub](../../examples/counter/demo.py "symbol:RuleCounter.decide")

## How does the loop handle parallel work?

The loop starts effects in listed order, allows siblings to run concurrently, and joins results by effect ID in the original order. Siblings settle before the run pauses, and a child gets its own durable namespace. Keeping result order stable makes a brain's next decision independent of which sibling finishes first. [PRD §4](../../prd.md#4-invariants-must-always-hold) · [ADR 0010](../adr/0010-sub-agents.md)
