# Agent Harness

Rules for every coding agent working in this repo (Claude Code, Codex, Pi, others).

The spec is `prd.md`. Read sections 0–5 before any task. Each GitHub ticket names the spec IDs (K1, C2, …) it implements.

## Rules
- The invariants in spec section 4 are binding. If a task seems to need breaking one, stop and ask.
- Never edit `prd.md` or `docs/test-plan.md`. Propose changes in the conversation; Mi edits them.
- `reference/` (the prototype and spikes) is read-only reference. Read it for how things were solved; never import from it or copy its structure.
- Test plan: `docs/test-plan.md`. Each ticket names the test IDs it must turn green.
- Never delete, skip or weaken tests in `tests/spec/`, `tests/crash/`, `tests/contract/` or `tests/arch/`, or eval cases and scorers in `evals/`. The only allowed change is removing an `xfail` marker once the test passes. Changes need Mi's approval.
- Your own tests go in `tests/unit/`. Test first: write the failing test, then the code.
- No test hooks in production code; inject crashes through test doubles.
- One ticket = one worktree = one PR = one agent. Don't work on other tickets' code.
- Say which agent wrote the code in the PR description.
- When asked to review, report findings only; don't edit.
- Anything that talks to an external service, API or format is a pinned dependency behind a port; never copy it.
- Vendored or adapted code: only stable logic. A header naming source, version and licence; an entry in `vendor.toml`; the notice in `THIRD_PARTY_NOTICES`.
- A dependency bump touches only the adapter module that imports it, and must pass the conformance tests (`tests/contract/`) and the crash suite.
- Tracing and eval code only watch (invariant 18): go through the `Observer` protocol; never import OpenTelemetry outside its one observer module. Eval cases and scorers live in `evals/<agent>/`; metric libraries are optional extras imported only in their adapter.
- New decisions: record them as ADRs, one line of reason each.

## Roles
| Agent | Does | Never |
|---|---|---|
| **Pi** | Implements tickets: test first, then code, then opens a PR (Pocock's `/implement` and `/tdd`, installed for Pi) | Merge; run unattended outside a sandbox (Pi has no permission prompts) |
| **Claude Code** | Grilling and tickets with Mi in the main worktree; reviews every implementation PR (report only); from M1 the Orca coordinator | Edit code in a ticket it reviews; merge |
| **Codex** | Writes T0 (the acceptance tests) once per milestone, so tests, code and review come from three different agents; optional second review on kernel and contract PRs | Implement production logic |
| **Mi** | Owns `prd.md`, `docs/test-plan.md`, `evals/` and the protected tests; reviews and merges every PR | — |

Prompts for each role are in `docs/prompts/`.

## Models
- **Pi**: `gpt-6-luna`, medium effort, by default. Use `gpt-6.1-sol` for kernel and contract tickets and for any ticket that fails review twice; the ticket says which (kernel and contract tickets carry the line `Model: gpt-6.1-sol`).
- **Claude Code**: Opus (`--model opus`) for grilling, tickets and reviews.
- **Codex**: its strongest coding model, for T0.

## Working in Orca
- One GitHub issue = one Orca worktree, named `issue-<n>-<slug>`. Create it from the issue.
- Orca's default agent is Pi: a worktree created without `--agent` starts Pi. Grilling, tickets and reviews must pick Claude explicitly.
- Keep Orca on one version during a milestone; update only between milestones.
- Pocock's skills are installed globally (`-g`) for Pi, Codex and Claude Code only.
- Every new worktree runs `scripts.setup` from `orca.yaml`: `uv sync` and `doppler setup` (reads `doppler.yaml`); from M1 also `./scripts/worktree-db.sh`, which writes `TEST_DATABASE_URL` to `.env.test`.
- Secrets come only from Doppler: run anything that needs keys as `doppler run -- <command>`. Never write keys to files. M0 needs none (scripted models).
- GitHub issues are the only dependency graph. Start a ticket only when every issue blocking it is closed.
- Orchestration (from M1): a worker reports `worker_done` exactly once, even on failure, with its task and dispatch ids; questions the spec doesn't settle go to Mi as a decision gate; nobody runs `orca orchestration reset` while a coordinator is active.
- Review notes from Mi arrive as one bundled prompt from Orca's diff annotations: address each note, then reply with what changed.

## Layout
`kernel/` · `contract/` · `features/` · `ports/` · `runtimes/` · `agents/` · `server/` · `tests/` · `evals/` · `optimize/` (later). See spec section 5. `kernel/` and `contract/` import no agent framework.

## Commands
- Fast suites: `uv run pytest -m "not crash and not live"`
- Crash suite: `uv run pytest tests/crash` (required before any PR merges)
- Live provider checks (nightly, from M1): `uv run pytest -m live`
