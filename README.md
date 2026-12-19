# Agent Harness

A small, framework-independent Python harness for running AI agents in production: we own the agent loop and the guarantees that matter when things fail, and borrow everything else behind ports.

| Read | For |
|---|---|
| `prd.md` | The spec: invariants, components, requirements, milestones, decisions |
| `AGENTS.md` | Rules and roles for every coding agent (Claude Code, Codex, Pi); `CLAUDE.md` imports it |
| `docs/test-plan.md` | Every test ID, layer and fixture; acceptance tests are written first (T0) |
| `docs/prompts/` | Prompts per role: milestone start, T0, review, coordinator, spikes |
| `docs/workflow.html` | Mi's step-by-step Orca guide |
| `docs/background/` | Decision brief, evidence, Pydantic AI gap map (the PRD wins on conflicts) |
| `reference/` | Read-only prototype and spikes; never imported |
| `docs/architecture.html` | The architecture page: the main modules, a run's path through them, the reading order as guided views (open it in a browser; its source is `docs/architecture.archify.json`, rendered with the archify skill) |

Read the [learning guide](https://mlu-ai-lab.github.io/agent-harness/) for an introduction with code citations, or use [llms.txt](llms.txt) to find the Markdown sources and key reference files. Run `just docs-build` to render the guide locally.

## Architecture

For overlapping Postgres releases, see [Deploy and drain version-tagged workers](docs/deploy-drain.md).

Six packages in layers. An arrow points to the layer a package builds on: each package may import any layer below it and none above, and `features/` and `ports/` never import each other. `just check` enforces this with import-linter (`pyproject.toml`, ADR 0065). `tests/`, `examples/`, `scripts/` and `reference/` sit outside the rule.

```mermaid
flowchart TB
    agents["<b>agents/</b> (3)<br/>agent files, @tool, ToolLoopBrain,<br/>Harness, just run"]
    runtimes["<b>runtimes/</b> (4)<br/>PlainHost, LangGraphHost"]
    features["<b>features/</b> (5)<br/>skills"]
    ports["<b>ports/</b> (1, then 5)<br/>model.py first; then mcp, agui, otel,<br/>postgres, replay, prices, credentials"]
    contract["<b>contract/</b> (4)<br/>ledger, approvals, permissions, pins,<br/>outbox, fence, messages, SQLite stores"]
    kernel["<b>kernel/</b> (2)<br/>run_agent loop, effects, extension pipeline,<br/>durable steps, port protocols"]
    agents --> runtimes
    runtimes --> features & ports
    features & ports --> contract
    contract --> kernel
```

Reading order, the numbers in the diagram:

1. `ports/model.py`. `PydanticAIModel` turns our transcript (`Msg`, in `contract/messages.py`) into a Pydantic AI call and back. It implements the kernel's `ModelPort` (`kernel/ports.py`): the one thing every agent needs.
2. `kernel/`. A brain (`brain.py`) returns effects (`effects.py`): call a model, call a tool, run a sub-agent, ask a human. `run_agent` (`agent.py`) checks each batch against the extension pipeline (`pipeline.py`) and runs it through the durable step bodies (`steps.py`). Messages stay opaque JSON here (invariant 15).
3. `agents/`. What you write and the layer that serves it: markdown agent files (`agentfile.py`), `@tool` functions (`tools.py`), the reusable `ToolLoopBrain` (`toolloop.py`), the `Harness` that wires them to a host (`harness.py`), and `just run`, which drives the `Harness` from the shell (`cli.py`).
4. `contract/` and `runtimes/`. The guarantees and the hosts. `contract/` holds the ledger, approvals and permissions extensions that make tool calls fail closed, the pin step, the UI outbox, the thread fence and the SQLite stores. `runtimes/` runs the loop in process (`PlainHost`) or durably on LangGraph (`LangGraphHost`).
5. The rest. `features/skills.py` adds skills beside the ports. The other modules in `ports/` are adapters to the outside world: MCP, AG-UI, OpenTelemetry, Postgres, prices and JSON Schema (each the one module that imports its library), plus record and replay, and credentials from the environment.

## Installation

`pip install agent-harness` installs the agent loop, markdown agent files,
`@tool`, the CLI and SQLite stores for `PlainHost`. Use a Python `ModelPort`
with the core, or add `models` for the bundled providers. To try the core with
the counter's scripted model from a checkout:

```bash
cd examples/counter
UV_NO_DEFAULT_GROUPS=1 just run lead "How many words in 'the quick brown fox'?" \
    --tools examples.counter.demo --model python:examples.counter.demo:ScriptedModel
```

In an installed environment, use `agent-harness` in place of `just run`.
`python:module:factory` names a local, no-argument factory for a `ModelPort`.

| Extra | Adds |
|---|---|
| `models` | Anthropic (including Vertex), OpenAI, Ollama and Gemini providers |
| `langgraph` | Durable LangGraph host and SQLite checkpointer, with `ui` |
| `postgres` | Postgres stores and the checkpointer used with `langgraph` |
| `ui` | AG-UI event export and A2UI cards |
| `server` | FastAPI, OIDC and signed webhooks, with `langgraph` and `mcp` |
| `data` | DuckDB query engine |
| `evals` | Pydantic Evals, SciPy statistics and trial support, with `blocks` and `tracing` |
| `mcp` | MCP tools and encrypted OAuth token storage |
| `tracing` | OpenTelemetry tracing and OTLP export |
| `blocks` | Pydantic AI Harness building blocks, including the Docker sandbox adapter |
| `sandbox` | E2B sandbox support, with `blocks` |
| `google-secrets`, `aws-secrets` | Google Secret Manager and AWS Secrets Manager credentials |
| `braintrust`, `langfuse` | Braintrust eval export and Langfuse feedback scores |
| `ga4` | BigQuery client for the GA4 sample |
| `mem0` | External memory provider in the protobuf 6 environment (ADR 0142) |
| `all` | Full development and CI stack, with `mem0` tested in its own job |

For example, `pip install 'agent-harness[models,langgraph]'` adds live providers
and a durable SQLite runtime. `just setup` installs `all` through the default
dev group. `just mem0` selects the separate protobuf 6 environment.

## Simple path

An agent is a markdown file, `agents/<name>.md`: frontmatter, then the prompt.

```markdown
---
description: Count words in a text   # describes its ask_counter tool to a parent
tools: [count_words]
---
You count words with count_words.
```

Other keys: `model`, `delegates` (each becomes an `ask_<name>` tool), `skills`, `max_steps`, and `brain: module:Class` for your own loop. A tool is a typed, documented function:

```python
from agents.harness import Harness
from agents.tools import tool


@tool  # or @tool(risk="write", approval=True, idempotent=True)
def count_words(text: str) -> int:
    """Count words in a text"""
    return len(text.split())


# runtime="langgraph" for the durable host
harness = Harness.from_dir("agents", model=model, tools=[count_words])
status = await harness.run("lead", "How many words in 'the quick brown fox'?")
print(harness.explain())  # every generated tool spec, extension, prompt and hash
```

The layer adds the ledger, approvals, skills and permissions extensions an agent needs, so the fail-closed rules hold by default. A paused LangGraph run continues with `harness.resume(paused, {r.approval_id: Harness.approve(r, "mi") for r in paused.requests})`. Python brains go in the same list (`agents=[MyBrain()]`). See `examples/counter/` and ADR 0018.

The explicit API is the escape hatch: `make_agent`, `build_registry`, and `PlainHost` / `LangGraphHost`. Pass a `make_agent` Agent to `Harness` and it is used as it is, or build a host from `harness.registry`. To change one decision of the tool loop, subclass `ToolLoopBrain` and override `model_view`, `plan_call`, `render_result`, `on_text_reply` or `stop` (ADR 0017), then name the class in `brain:`.

Run an agent from the shell, without Python: `just run <agent> '<ask>' [--json] [--tools pkg.module] [--runtime plain|langgraph] [--model <id>]` reads the agent files in `./agents` of the folder you run it from, collects every `@tool` function in each `--tools` module, and runs the agent once (D2, ADRs 0065 and 0067). Stdout holds only the answer; with `--json`, one object `{"type": "result", "status", "is_error", "reason", "answer", "cost", "run_id", "thread_id"}`, plus the pending approval and question `requests` when paused. `status` is `done`, `paused`, `failed` or `stopped`, and is also the exit code: 0, 2, 1 and 3; a usage error exits 64. `reason` says which budget stopped a run (`cost` or `steps`), and `cost` is the spend so far in US dollars, a paused run's included. Defaults: the plain runtime, which never pauses, so pass `--runtime langgraph` for approvals; the model the agent file names; secrets as for `just live` (`doppler run -- just run ...`). An agent naming a tool no `--tools` module provides exits 1 before any model call.

```bash
cd examples/counter
just run lead "How many words in 'the quick brown fox'?" --tools examples.counter.demo --model anthropic-vertex:claude-sonnet-4-6
cd gated && just run announcer "Count the words in 'the quick brown fox' and announce the count." \
    --tools examples.counter.demo --runtime langgraph --json --model anthropic-vertex:claude-sonnet-4-6   # exits 2, paused
```

Use `just run … --thread <id>` to keep a conversation across shell calls. If
the thread's last saved conversation had no user identity, the first run under
`shell:<OS user>` in tenant `local` starts fresh. After that run succeeds,
later calls on the same thread continue for the same agent and shell user.

From the same folder, use the paused result's `thread_id` and a request's
`approval_id` or `question_id` to continue the run.

```bash
just resume "$thread_id" --approve "$approval_id" --json \
    --tools examples.counter.demo --model anthropic-vertex:claude-sonnet-4-6
```

Use `--deny "$approval_id" --reason "Wait for review"` to deny a call or
`--answer "$question_id" "$option_id"` to pick an option. Repeat flags to answer
several requests, with one `--reason` per `--deny` in the same order. You can also
pass a JSON object through `--answers` or `--answers-file`, keyed by request ID.
Use `{"approved": true}` to approve or `{"approved": false, "message": "Wait for review"}`
to deny. For a question, use `{"option_id": "option", "note": "Optional note"}`
or `{"text": "My answer"}` for free text.

Pass the same `--tools` and `--model` overrides as for `just run`. Resume uses the
LangGraph state in `./.harness/` and the same output and exit codes as `just run`.
An invalid answer exits 64 before applying any answers in the batch. Outstanding
requests can pause the run again. Answers are recorded as `shell:<user>` (D3, ADR 0082).

To let the coding example apply a fix, start it on LangGraph from its example
folder with Docker running.

```bash
cd examples/coding
model=anthropic-vertex:claude-sonnet-4-6
just run coding "Fix the failing test" --runtime langgraph \
    --tools examples.coding.tools --model "$model"
```

Each pause exits 2. In text mode, stderr shows the thread ID and one JSON object
per pending request. Answer any question with `just resume --answer` as above.
When the tool is `apply_changes`, review `args.patch`, then use that request's
`approval_id` and the paused thread ID.

```bash
just resume "$thread_id" --approve "$approval_id" \
    --tools examples.coding.tools --model "$model"
```

Secrets: Doppler (`doppler.yaml`; run commands with `doppler run --`). Models: local Ollama first.

Dev setup: Python 3.14, [uv](https://docs.astral.sh/uv/) and [just](https://just.systems). `just setup` installs the locked environment; `just check` runs what CI runs (lint, format check, type check, fast and crash suites); `just` lists every recipe.

Live checks (L1 and L2, never in `just check`): `just live` calls Claude on Vertex AI (L1) and a local Ollama (L2). L1 needs Google Application Default Credentials (`gcloud auth application-default login`; no key file), `CLOUD_ML_REGION` (e.g. `global`) and `ANTHROPIC_VERTEX_PROJECT_ID` (else the credentials' project). `HARNESS_LIVE_MODEL` picks the model, by default `anthropic-vertex:claude-sonnet-4-6` (ADRs 0041, 0042). L2 needs `just ollama` first: it starts Ollama in Docker with the model the justfile pins and prints the `OLLAMA_BASE_URL` (`http://localhost:11434/v1`) that `just live` uses by default. CPU is enough. `just live tests/live/test_ollama.py` runs L2 alone (ADR 0056). L1 also runs on API keys: Gemini (`google-gla:<model>`, `GEMINI_API_KEY`), Claude (`anthropic:<model>`, `ANTHROPIC_API_KEY`) and GPT (`openai:<model>`, `OPENAI_API_KEY`), each skipped while its key is unset; `just live -k gemini` runs one provider (ADR 0064). CI runs them every night through `.github/workflows/nightly.yml`: each provider whose key is a repository secret (`docs/setup/live-keys.md`; L2 runs in Gemini's job), and Claude on Vertex once its Workload Identity Federation variables exist (`docs/setup/ci-identity.md`, ADR 0058).

Strict tool schemas: `PydanticAIModel(strict=True)` (the default) sends them to every model except those named in `HARNESS_STRICT_OFF`, a comma-separated list of providers (`anthropic-vertex`) or models (`anthropic-vertex:claude-sonnet-5`). Our Vertex project's organisation policy disallows them today (#74), so set `HARNESS_STRICT_OFF=anthropic-vertex` there; `just live` does by default. Once a GCP admin allows `publishers/anthropic/models/<model>:structured_outputs`, unset it (`HARNESS_STRICT_OFF= just live`) and drop the recipe's default (ADR 0042).

Start: `docs/prompts/milestone-start.md` with milestone M0.
