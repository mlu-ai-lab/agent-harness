# Agent harness verification map

This directory is the maintained source for verifying what an agent developer sees when running the harness. Read the index first, then use the matching feature file as the recipe. Every journey here runs through `.claude/skills/verify-agent-harness/scripts/verify.py` (called `$V` below).

## Baseline preconditions

- `uv sync --frozen` has run in this checkout. `$V doctor` exits 0.
- Note doctor's component probe. A journey whose components show `stub` reports `PENDING`.
- Each drive creates its own data dir under `$VERIFY_ROOT/<run-id>/scratch/`. Never point a journey at a data dir another run created.
- No secrets, Doppler, Ollama or network. Models are scripted, keyed by effect path. The `postgres` journey and the `postgres` variants need `just postgres` and `TEST_DATABASE_URL`; without it they fail and say so.

## Driving conventions

- Run from the repo root. Treat every command as literal.
- One step = one fresh process. State carries between steps only through the data dir (SQLite files, logs), as it does after a real crash.
- Drive public seams only: `make_agent`, `Host.start` / `Host.resume`, `build_registry`, `Harness` (the simple path), and the `tests.scenario` CLI.
- Fakes only behind existing ports: `ScriptedModel` (ModelPort), tool fakes (ToolPort), `AutoHuman` (HumanPort), `FakeService` (the external campaign API).

## Proof and skip reporting

- Proof is `$VERIFY_ROOT/<run-id>/evidence/<variant>/`: the step records, `verdict.json`, and the data-dir snapshot.
- A mutation is proven by a second view: the dumped `service.sqlite.json` or `executions.log`, not the answer alone.
- `PENDING` means a public component still raises T0's `NotImplementedError`. Report it as not working, naming the stub from the PENDING line.
- Do not report a variant as verified through a different variant, or a crash recovery through the no-crash path.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behaviour, then four H2 sections in this order: `Sub-features`, `How to get to it (user POV)`, `Driving it with verify.py`, `Gotchas`.

## Features

| Feature | Journey | Works at 997250f | Unblocked by |
|---|---|---|---|
| [Run a task](./run-a-task.md) | `loop` | yes | — |
| [Human input on the plain host](./human-input.md) | `human` | yes | — |
| [Tool calls through the pipeline](./tool-calls.md) | `tools` | pending | #3 |
| [Fail closed at build time](./fail-closed.md) | `fail-closed` | agent checks yes, registry pending (passes after #6) | — |
| [Write tools across a crash (ledger)](./ledger.md) | `ledger` | — (added after; passes at e60f80f) | — |
| [Sub-agents](./subagents.md) | `subagents` | — (added in #6; `crash` added in #8) | — |
| [The simple path: agent files, `@tool`, `Harness`](./simple-path.md) | `simple` | — (added in #33) | — |
| [Model calls through the model port](./model.md) | `model` | — (added in #44) | — |
| [Record and replay](./record-and-replay.md) | `replay` | — (added in #48) | — |
| [Cost recording and cap](./cost.md) | `cost` | — (added in #49) | — |
| [Postgres: every store and the checkpointer](./postgres.md) | `postgres` | — (added after M1b) | — |
| [One execution per thread (the fence)](./fence.md) | `fence` | — (added after M1b) | — |
| [Tracing: one trace per run](./tracing.md) | `tracing` | — (added after M1b) | — |
| [Run context and credentials](./credentials.md) | `credentials` | — (added after M1b) | — |
| [MCP tools](./mcp.md) | `mcp` | — (added after M1b) | — |
| [Reference agents (J1–J3)](./reference-agents.md) | `coding`, `recommender`, `chat` | — (added in #155; `coding` and `recommender` pass since #157 and #158; `chat` pending until #159) | #157–#159 |
| [The run API in a server process (J4)](./server.md) | `server` | SQLite | #179 |
| [Real-data destinations, masking and roles](./real-data.md) | `real-data` | SQLite and Postgres | #462–#466 |
| [Investigation end to end, with crashes](./investigation.md) | `investigation` | pending (LangGraphHost lands in #8; the scenario still needs #9–#11) | #9–#12 |
| [Workers: a killed worker's run finished by another](./workers.md) | `workers` | — (added in #180; pending until #53) | #53 |
| [The data agent: a drop investigated with cited numbers (J6)](./data-agent.md) | `data_agent` | `langgraph` | #229 |

On the macOS CI runner, `verify.py drive mac-mini` runs F2-D1. It exercises
the real launchd jobs and HTTP listeners with a disposable local Postgres
database and command stand-ins for Docker, Doppler and Tailscale. It also
covers occupied ports and Serve routes, health identity, Doppler setup and
Node.js 22 selection. The workflow uploads the verdict and test output as `f2-mac-mini-evidence`.
