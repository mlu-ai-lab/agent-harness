# How do I build an agent?

## What belongs in an agent file?

Put its description, tool names and other settings in the Markdown frontmatter, then put the prompt in the body. The file stem is the agent name. The counter example uses two agent files: the lead delegates to the counter, and the counter declares a word-count tool. [Lead agent](../../examples/counter/agents/lead.md) · [Counter agent](../../examples/counter/agents/counter.md) · [ADR 0018](../adr/0018-simple-agent-api.md)

## How does a Python function become a tool?

Pass the decorated function to `Harness.from_dir` and include its name in the agent file's `tools` list. The signature supplies the argument schema and the docstring describes the tool. [Tool binding](../../agents/tools.py "symbol:tool") · [Harness.from_dir](../../agents/harness.py "symbol:Harness.from_dir")

The counter's real tool is in [examples/counter/demo.py](../../examples/counter/demo.py "symbol:count_words").

```python
@tool
def count_words(text: str) -> int:
    """Count words in a text"""
    return len(text.split())
```

[View on GitHub](../../examples/counter/demo.py "symbol:count_words")

## How do I try the example locally?

The [README quickstart](../../README.md#installation) runs the counter with its scripted model, without provider credentials. Use `Harness.explain()` to inspect what a build assembled, including tool specs, delegates and extensions. For pauses with human answers, choose the durable runtime and follow the [README's resume example](../../README.md#simple-path). [Harness.explain](../../agents/harness.py "symbol:Harness.explain")

## When should I write a custom brain?

Start with the Markdown tool loop when the agent can act by choosing tools and ending with an answer. Use a `ToolLoopBrain` subclass for a custom decision point, or supply a full brain when you need different state and control flow. Both use the shared execution guarantees. [PRD §7, public interface](../../prd.md#public-interface-m0) · [ADR 0017](../adr/0017-loop-control.md)
