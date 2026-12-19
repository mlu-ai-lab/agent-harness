# Why does Agent Harness own its execution loop?

## What problem does Agent Harness solve?

Agent Harness runs Python-defined AI agents whose work may span model calls, tools, sub-agents and human decisions. A production run may outlive the process that started it. Owning the loop lets the project specify where work is saved, what a restart can reuse and which actions need approval. The same rules apply to a rule-based brain and a model-driven brain. [PRD §1–2](../../prd.md#1-summary) · [ADR 0005](../adr/0005-runtime-independent-loop.md)

## Why borrow libraries behind ports?

The harness owns interfaces such as `ModelPort` so a brain can ask for a model result without depending on provider message formats or SDKs. The bundled model adapter translates those messages, while the counter example supplies a scripted model with the same interface. This lets tests exercise the real loop without calling a provider. [Model adapter](../../ports/model.py "symbol:PydanticAIModel") · [Scripted counter](../../examples/counter/demo.py "symbol:ScriptedModel") · [ADR 0036](../adr/0036-model-port-on-pydantic-ai.md)

The model boundary in [kernel/ports.py](../../kernel/ports.py "symbol:ModelPort") is small enough to substitute directly.

```python
class ModelPort(Protocol):
    async def complete(self, request: ModelRequest) -> ModelResult:
        raise NotImplementedError
```

[View on GitHub](../../kernel/ports.py "symbol:ModelPort")

## How can I explore the code?

- [Interactive layer diagram](architecture.html) follows a run through the harness.
- [Searchable code map](graph.html) shows relationships between Python symbols and Markdown sections. Select a node to see its GitHub source link at this build’s commit.

## Where is the rationale for a design decision?

Start with the [PRD invariants](../../prd.md#4-invariants-must-always-hold) for the binding rules. Use the [decision records](../adr/) to see why an individual choice was made. The [background brief](../background/harness_brief.html) and [Pydantic AI gap map](../background/pydantic_ai_gap_map.html) explain the original comparison. Use the current PRD and code for present behavior.
