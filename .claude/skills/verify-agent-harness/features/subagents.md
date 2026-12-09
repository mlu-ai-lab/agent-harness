# Sub-agents

A parent hands each sub-agent a small task, never its own transcript. Sub-agents listed in one batch run concurrently. Each one has its own context, step budget and effect path. Their results reach the parent joined by effect id in listed order, whichever finishes first. A child that stops or fails reaches the parent as `permanent`, carrying the side effects the ledger recorded under the child's path (K4, inv 4, inv 5, U18).

## Sub-features

- `sa-parallel`: two children in one batch. The second-listed child finishes first, yet the parent folds `agent:0.0` then `agent:0.1`, each with its own child's answer. Each child's tool call carries its own path (`agent:0.<i>/tool:0.0`), and each child gets only its task.
- `sa-stopped`: a child runs an irreversible tool through the ledger and then runs out of steps. The parent gets `permanent` with status `stopped` and the side effect `agent:0.0/tool:0.0 pause_campaign done`, listed from the ledger.

## How to get to it (user POV)

- Brains name their sub-agents in `delegates` and emit `RunAgent(effect_id, agent, task)`.
- `build_registry([make_agent(...), ...], run_step_budget=N)` checks the delegation graph, then `PlainHost(registry, ...).start(thread, parent, task)`.

## Driving it with verify.py

Preconditions:

- `$V doctor` shows `build_registry: implemented` (ticket #6).

- **Parallel.** Run `$V drive subagents --variant parallel`. Expect `PASS subagents.parallel`. The verdict shows `finish_order` with `agent:0.1` first and `parent_folded` in listed order.
- **Stopped.** Run `$V drive subagents --variant stopped`. Expect `PASS subagents.stopped`. `scratch/harness.sqlite.json` has the `ledger` row and its `ledger_scopes` row.
- **Proof.** `$VERIFY_ROOT/<run-id>/evidence/subagents.<variant>/verdict.json`.

## Gotchas

- Crash recovery of parallel children needs a durable host. `PlainHost` keeps no checkpoints, so the kill and replay cases live in `tests/unit/test_subagents.py`, on a path-keyed durable test double. Add a `--crash` variant through `LangGraphHost` once #8 lands.
- The journey fails against broken code. With side-effect listing disabled in `AgentStep.run`, `stopped` FAILs. With `run_batch` pairing results in reverse finish order, `parallel` FAILs. Rerun those mutants after any change to the checks.
