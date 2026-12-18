# Agent Harness

Rules for every coding agent working in this repo (Claude Code, Codex, others).

The spec is `prd.md`. Read sections 0–5 before any task. Each GitHub ticket names the spec IDs (K1, C2, …) it implements.

## Rules
- The invariants in spec section 4 are binding. If a task seems to need breaking one, stop and ask.
- Change `prd.md` and `docs/test-plan.md` only in a spec PR: one per grilling, with a plain-English summary of each decision on top. Mi reviews and merges every spec PR; it is never auto-merged (ADR 0028).
- `reference/` (the prototype and spikes) is read-only reference. Read it for how things were solved; never import from it or copy its structure.
- Test plan: `docs/test-plan.md`. Each ticket names the test IDs it must turn green.
- Never delete, skip or weaken tests in `tests/spec/`, `tests/crash/`, `tests/contract/` or `tests/arch/`, or eval cases and scorers in `evals/`. The only allowed change is removing an `xfail` marker once the test passes. Changes need Mi's approval.
- Your own tests go in `tests/unit/`. Test first: write the failing test, then the code.
- No test hooks in production code; inject crashes through test doubles.
- One ticket = one Orca workspace = one PR = one worker. Don't work on other tickets' code.
- Every ticket runs `just check`, `just verify` and `just formal` before its PR, and its PR says what each showed.
- Say which agent wrote the code in the PR description.
- When asked to review, report findings only; don't edit.
- Anything that talks to an external service, API or format is a pinned dependency behind a port; never copy it.
- Vendored or adapted code: only stable logic. A header naming source, version and licence; an entry in `vendor.toml`; the notice in `THIRD_PARTY_NOTICES`.
- A dependency bump touches only the adapter module that imports it, and must pass the conformance tests (`tests/contract/`) and the crash suite.
- Tracing and eval code only watch (invariant 18): go through the `Observer` protocol; never import OpenTelemetry outside its one observer module. Eval cases and scorers live in `evals/<agent>/`; metric libraries are optional extras imported only in their adapter.
- New decisions: record them as ADRs, one line of reason each, and each new term as its own file under `docs/glossary/<section>/` (how: `GLOSSARY.md`; ADR 0123). Use the ADR number the coordinator reserved for your ticket; if it is taken when you rebase, take the next free one. Open each ADR's open edges as GitHub issues (ADR 0030).

## Roles
| Agent | Does | Never |
|---|---|---|
| **Coordinator** (Claude Code) | Starts a worker for every ticket whose GitHub blockers are closed, in parallel; reserves an ADR number per worker; sends difficult tickets to an arena; merges a code PR when every check is green | Write code; merge a spec PR |
| **Worker** (Claude Code, poteto mode) | Implements one ticket in its own Orca workspace: test first, then code, then `just check`, `just verify`, `just formal`, then a PR | Work on another ticket's code; merge |
| **Arena** | Two players build one difficult ticket each (Claude Opus through the Agent tool, GPT-6.2-Sol through `codex -m gpt-6.2-sol`); Gemini 4 Neon (XHigh) judges through the Antigravity CLI (`agy`, skill `arena-gemini-judge`) | Let the judge's vendor also be a player; let every player be Claude |
| **Claude Code** (main workspace) | Grilling with Mi, the spec PR, tickets; reviews when asked (report only) | Edit code in a ticket it reviews |
| **Codex** | Writes T0 (the acceptance tests) once per milestone, so tests and code come from different agents | Implement production logic |
| **Mi** | Owns `prd.md`, `docs/test-plan.md`, `evals/` and the protected tests; merges every spec PR | — |

Pi and OpenCode, M0's implementer and second reviewer, are out of the loop since M1a (ADR 0030). Prompts for each role are in `docs/prompts/`.

## Models
| Agent | Role | Model | Effort |
|---|---|---|---|
| Claude Code | Coordinator, workers, grilling, spec PR | Opus 5.5 (`--model opus`) | high |
| Claude Code | Arena player | Opus 5.5 (Agent tool) | high |
| Codex | Arena player | `gpt-6.2-sol` (`codex -m gpt-6.2-sol`) | high |
| Antigravity | Arena judge | Gemini 4 Neon (XHigh) (`agy --model "Gemini 4 Neon (XHigh)"`) | XHigh |
| Codex | T0 acceptance tests | `gpt-6.1-sol` | medium |

- The per-role models live in `~/.claude/rules/pstack-models.md` (written by `/setup-pstack`); this table records them. Raise effort or switch models as a retry, not as a default.

## Working in Orca
- One GitHub issue = one Orca workspace, named `issue-<n>-<slug>`. The coordinator creates it from the issue and starts Claude Code in it explicitly.
- Keep Orca on one version during a milestone; update only between milestones.
- Pocock's skills are installed globally (`-g`) for Claude Code and Codex.
- Every new workspace runs `scripts.setup` from `orca.yaml`: `just setup` and `doppler setup` (reads `doppler.yaml`; skipped with a note when `doppler` isn't installed); from M1b, Postgres tests use the Docker Postgres that `just postgres` starts, through `TEST_DATABASE_URL`, with a fresh schema per test (ADR 0046).
- Secrets come only from Doppler: run anything that needs keys as `doppler run -- <command>`. Never write keys to files. Claude on Vertex (M1a) needs no key: it uses Google Application Default Credentials.
- GitHub issues are the only dependency graph. Start a ticket only when every issue blocking it is closed.
- Orchestration: a worker reports `worker_done` exactly once, even on failure, with its task and dispatch ids; questions the spec doesn't settle go to Mi as a decision gate; nobody runs `orca orchestration reset` while a coordinator is active.
- Merging: the coordinator merges a code PR when every required check is green. The third-party "Graphify Formal Verification" check is not part of CI and never blocks a merge (ADR 0031). Spec PRs wait for Mi.
- Review notes from Mi arrive as one bundled prompt from Orca's diff annotations: address each note, then reply with what changed.

## Layout
`kernel/` · `contract/` · `features/` · `ports/` · `runtimes/` · `agents/` · `server/` · `tests/` · `evals/` · `optimize/` (later). See spec section 5. `kernel/` and `contract/` import no agent framework.

## Commands
Run everything through `just` (recipes in `justfile`; each calls its tool via `uv run`, pinned by `uv.lock`). Python 3.14.
- Setup: `just setup` (`uv sync`)
- Lint and format: `just lint`, `just fmt` (ruff; `just fmt-check` only checks); type check: `just typecheck` (ty)
- Fast suites: `just test` (`pytest -m "not crash and not live"`; extra args pass through to pytest)
- mem0 tests: `just mem0` (installs the optional `agent-harness[mem0]` extra, which needs protobuf 6, and runs the mem0-marked tests; CI runs them in their own job, ADR 0141)
- Crash suite: `just crash` (crash-marked tests in `tests/crash`, `tests/contract`, `tests/unit`; required before any PR merges)
- End to end: `just verify` (the verify-agent-harness skill drives every journey)
- Everything CI runs: `just check` (lint, format check, type check, layer rule, glossary check, formal coverage staleness, fast suites, crash suite)
- Model checking: `just formal` (the formal-verify skill: TLA+ models of the ledger, outbox and cost cap). After changing covered code, confirm the models and run `just formal sync` in the same commit; the hashes are per part of each file in `models/coverage/`, so parallel PRs rarely conflict there (ADR 0123)
- Glossary: `just glossary` prints every term; `just glossary check` checks `docs/glossary/`
- Live provider checks (nightly, from M1a): `doppler run -- uv run pytest -m live`

## Agent skills

### Issue tracker

Issues live in GitHub Issues for `mlu-ai-lab/agent-harness` (via `gh`). See `docs/agents/issue-tracker.md`.

### Triage labels

The five default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one glossary (`GLOSSARY.md` at the repo root, a term per file under `docs/glossary/`) and `docs/adr/`. See `docs/agents/domain.md`.
