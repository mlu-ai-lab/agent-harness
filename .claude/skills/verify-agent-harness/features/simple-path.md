# The simple path: agent files, `@tool` and `Harness`

An agent developer writes agents as markdown files and tools as `@tool` functions, then runs them with `Harness.from_dir(folder, model=..., tools=[...])` and `await harness.run(agent, task)`. The layer builds every agent with `make_agent` and `build_registry` and one `PlainHost` or `LangGraphHost`, so the run is the same kernel run the explicit API gives. A Python brain can replace a markdown agent of the same name. `harness.explain()` shows what the layer generated (ADR 0018, #33).

## Sub-features

- `simple-plain`: `examples/counter` on `PlainHost`. `lead.md` delegates to `counter` twice: once to `RuleCounter`, a hand-written Brain with no LLM passed through `agents=[...]`, and once to `counter.md`, an LLM agent with the `count_words` tool. Each answer and the effect paths match the hand-wired demo's.
- `simple-langgraph`: the same two runs on `LangGraphHost`, with checkpoints in `harness.sqlite` under the drive's data dir.
- Both variants check `explain()`: the lead's generated `ask_counter` tool carries `counter.md`'s description, the counter's `PermissionsExtension` is `added_by: harness`, and the tool port's one function is `examples.counter.demo.count_words`.

## How to get to it (user POV)

- `examples/counter/agents/lead.md` (frontmatter `description`, `delegates: [counter]`) and `agents/counter.md` (`description`, `tools: [count_words]`), each with its prompt as the body.
- `Harness.from_dir(AGENTS, agents=[RuleCounter()], model=..., tools=[count_words], runtime="plain" | "langgraph", home=...)`, then `await harness.run("lead", task)`.
- Run the example: `PYTHONPATH=. uv run python examples/counter/demo.py [--explain]`.

## Driving it with verify.py

Preconditions:

- `$V doctor` shows `Harness: implemented` (#33).

- **Plain.** Run `$V drive simple --variant plain`. Expect `PASS simple.plain`. `verdict.json` shows both answers (`Counter said: [rule-based counter] 4 words`, `Counter said: [LLM counter] 4 words`) and their effect paths.
- **LangGraph.** Run `$V drive simple --variant langgraph`. Expect `PASS simple.langgraph`, with the same answers and paths. `scratch/harness.sqlite.json` holds the checkpoints and the outbox rows.
- **Proof.** `$VERIFY_ROOT/<run-id>/evidence/simple.<variant>/verdict.json`, and `step-01-*.json` for the full `explain()` output.

## Gotchas

- The four runs share one data dir. Each run gets a fresh thread id, which is what lets them share it.
- The journey fails against broken code. With `delegate_tool` renamed so the lead's tool is no longer `ask_counter`, both variants FAIL on the answers, the paths and the `explain()` check.
- Approvals through the layer (pause on LangGraph, resume from a second `Harness` on the same home) are covered by `tests/unit/test_harness.py`, not by this journey.
