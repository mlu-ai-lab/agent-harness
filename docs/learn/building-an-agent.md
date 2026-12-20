# How do I build an agent?

## What belongs in an agent file?

Put its description, tool names and other settings in the Markdown frontmatter, then put the prompt in the body. The file stem is the agent name. The counter example uses two agent files: the lead delegates to the counter, and the counter declares a word-count tool. [Lead agent](../../examples/counter/agents/lead.md) · [Counter agent](../../examples/counter/agents/counter.md) · [ADR 0018](../adr/0018-simple-agent-api.md)

See the [customisation guide](customise.md) for shared defaults and their agent overrides.

Set a positive integer `max_tokens` in the agent file to choose the per-call output limit. The Pydantic AI adapter supplies a default for each model and uses the same limit to price a model call lost to a crash. Reasoning tokens count toward the limit on supported reasoning models. [ADR 0193](../adr/0193-model-output-token-defaults.md)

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

With `just run … --thread <id>`, the first shell run on a thread whose carried conversation had no user identity starts a fresh conversation. The shell now acts as `shell:<OS user>` in tenant `local`. After that run succeeds, following calls on the same thread carry its conversation for the same agent and shell user. [Thread continuation](../adr/0095-thread-continuation.md)

## When should I write a custom brain?

Start with the Markdown tool loop when the agent can act by choosing tools and ending with an answer. Use a `ToolLoopBrain` subclass for a custom decision point, or supply a full brain when you need different state and control flow. Both use the shared execution guarantees. [PRD §7, public interface](../../prd.md#public-interface-m0) · [ADR 0017](../adr/0017-loop-control.md)

## How do I ask questions about this repository?

From the checkout root, run `doppler run -- just run repo_qa 'Do read tools go through the ledger?'` with an OpenAI key supplied through Doppler.

For a screenshot, run `doppler run -- just run repo_qa 'What does this error mean?' --image screenshot.png`. Repeat `--image` to attach up to four PNG, JPEG, WebP or GIF files, with a combined limit of 5 MiB. The agent uses the screenshot to look up evidence and cites the repository source it reads.

Run `just docs-build` first if your question needs a call graph or a path between symbols. The agent can search the learning guide, ADRs and committed Python code and read source lines without the graph. It uses `openai:gpt-6.2-sol`, the model adapter's default prompt caching, and a $0.50 per-question harness cost cap. The harness checks spend before starting another model call, so the last call can take the total above the cap. [Agent file](../../examples/repo_qa/agents/repo_qa.md) · [Cost cap](../../prd.md#requirements)

The agent starts with sources named in the question and answers once its reads cover them and support the answer. The result contains a `claims` list. Each claim includes one or more citations with a commit SHA, file path and inclusive line range from a completed source read in that question. The agent can retry a rejected citation within its answer limit. An empty list means there was insufficient evidence. Readers can open the cited lines to judge whether they support the claim. [ADR 0168](../adr/0168-repo-qa-cited-answers.md) · [ADR 0170](../adr/0170-scoped-repo-qa-search.md) · [ADR 0178](../adr/0178-finish-repo-qa-with-evidence.md)

With `read_source`, an omitted end line returns up to 25 lines from the start line, stopping at the end of the file. Citations use the line range returned by the tool.

The checkout includes a scripted model for the ledger question. Pass
`--model python:tests.unit.test_repo_qa_cli:sample_model` to run it without a
provider key. Its answer is “Read tools bypass the ledger,” with the line 13
citation for the current commit. [Ledger ADR](../adr/0009-ledger-and-tool-step.md#L13)
