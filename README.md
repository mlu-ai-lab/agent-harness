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

Secrets: Doppler (`doppler.yaml`; run commands with `doppler run --`). Models: local Ollama first.

Dev setup: Python 3.14, [uv](https://docs.astral.sh/uv/) and [just](https://just.systems). `just setup` installs the locked environment; `just check` runs what CI runs (lint, format check, type check, fast and crash suites); `just` lists every recipe.

Start: `docs/prompts/milestone-start.md` with milestone M0.
