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
| **Codex** | Writes T0 (the acceptance tests) once per milestone, so tests, code and review come from three different agents | Implement production logic |
| **OpenCode** | Second reviewer on kernel and contract PRs (report only), on OpenCode Go with DeepSeek V4 Pro (a third model family); backup implementer on OpenCode Go's GPT 6 Luna when Pi is stuck or the ChatGPT limit is used up (Go has its own budget) | Edit code in a ticket it reviews; merge |
| **Mi** | Owns `prd.md`, `docs/test-plan.md`, `evals/` and the protected tests; reviews and merges every PR | — |

Prompts for each role are in `docs/prompts/`.

## Models
| Agent | Role | Model | Effort |
|---|---|---|---|
| Claude Code | Grilling, tickets, reviews | Opus (`--model opus`, currently 5.5) | high |
| Pi | Implements | `openai-codex/gpt-6-luna` | medium |
| Pi (escalation) | Kernel and contract tickets, and any ticket that failed review twice; the ticket carries `Model: gpt-6.1-sol` | `openai-codex/gpt-6.1-sol` (Ctrl+P in Pi) | medium |
| Codex | T0 acceptance tests | `gpt-6.1-sol` | medium |
| OpenCode | Second review of kernel and contract PRs | DeepSeek V4 Pro on OpenCode Go (challenger: GLM-5.3) | high |
| OpenCode (backup) | Implements when Pi is stuck or the ChatGPT limit is used up | GPT 6 Luna on OpenCode Go (not ChatGPT: Pi and Codex share that limit) | medium |

- Effort is high only for reviewing and planning; for writing code, more effort doesn't add care. Raise effort or switch models as a retry, not as a default.
- Never use the "Muse Spark Contributor" models on OpenCode Go: they train on requests.
- Before every OpenCode review, check the bottom bar shows the review model and "high"; it starts on the last model used.

## Working in Orca
- One GitHub issue = one Orca worktree, named `issue-<n>-<slug>`. Create it from the issue.
- Orca's default agent is Pi: a worktree created without `--agent` starts Pi. Grilling, tickets and reviews must pick Claude explicitly.
- Keep Orca on one version during a milestone; update only between milestones.
- Pocock's skills are installed globally (`-g`) for Pi, Codex and Claude Code; OpenCode reads the shared copy in `~/.agents/skills`.
- OpenCode asks before reading `*.env.*` files. From M1 (when `worktree-db.sh` writes `.env.test`), allow `.env.test` in OpenCode's project config, or an unattended OpenCode run stalls.
- Every new worktree runs `scripts.setup` from `orca.yaml`: `just setup` and `doppler setup` (reads `doppler.yaml`; skipped with a note when `doppler` isn't installed); from M1 also `./scripts/worktree-db.sh`, which writes `TEST_DATABASE_URL` to `.env.test`.
- Secrets come only from Doppler: run anything that needs keys as `doppler run -- <command>`. Never write keys to files. M0 needs none (scripted models).
- GitHub issues are the only dependency graph. Start a ticket only when every issue blocking it is closed.
- Orchestration (from M1): a worker reports `worker_done` exactly once, even on failure, with its task and dispatch ids; questions the spec doesn't settle go to Mi as a decision gate; nobody runs `orca orchestration reset` while a coordinator is active.
- Review notes from Mi arrive as one bundled prompt from Orca's diff annotations: address each note, then reply with what changed.

## Layout
`kernel/` · `contract/` · `features/` · `ports/` · `runtimes/` · `agents/` · `server/` · `tests/` · `evals/` · `optimize/` (later). See spec section 5. `kernel/` and `contract/` import no agent framework.

## Commands
Run everything through `just` (recipes in `justfile`; each calls its tool via `uv run`, pinned by `uv.lock`). Python 3.14.
- Setup: `just setup` (`uv sync`)
- Lint and format: `just lint`, `just fmt` (ruff; `just fmt-check` only checks); type check: `just typecheck` (ty)
- Fast suites: `just test` (`pytest -m "not crash and not live"`; extra args pass through to pytest)
- Crash suite: `just crash` (crash-marked tests in `tests/crash`, `tests/contract`, `tests/unit`; required before any PR merges)
- End to end: `just verify` (the verify-agent-harness skill drives every journey)
- Everything CI runs: `just check` (lint, format check, type check, fast suites, crash suite)
- Live provider checks (nightly, from M1): `uv run pytest -m live`

## Agent skills

### Issue tracker

Issues live in GitHub Issues for `mlu-ai/agent-harness` (via `gh`). See `docs/agents/issue-tracker.md`.

### Triage labels

The five default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
