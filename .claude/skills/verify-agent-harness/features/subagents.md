# Sub-agents

A parent hands each sub-agent a small task, never its own transcript. Sub-agents listed in one batch run concurrently. Each one has its own context, step budget and effect path. Their results reach the parent joined by effect id in listed order, whichever finishes first. A child that stops or fails reaches the parent as `permanent`, carrying the side effects the ledger recorded under the child's path (K4, inv 4, inv 5, U18).

## Sub-features

- `sa-parallel`: two children in one batch. The second-listed child finishes first, yet the parent folds `agent:0.0` then `agent:0.1`, each with its own child's answer. Each child's tool call carries its own path (`agent:0.<i>/tool:0.0`), and each child gets only its task.
- `sa-stopped`: a child runs an irreversible tool through the ledger and then runs out of steps. The parent gets `permanent` with status `stopped` and the side effect `agent:0.0/tool:0.0 pause_campaign done`, listed from the ledger.
- `sa-crash`: two children on `LangGraphHost`, each with two tool steps. The checker finishes first, then the process is killed inside the analyst's second step, and a fresh process resumes. The parent gets each child's own last result in its own slot, only the analyst's in-flight step repeats, and a second resume finds no run left. The replay registers the analyst's second call where the original run registered the checker's, so a host that matched saved results by call order alone would hand the analyst the checker's result.

## How to get to it (user POV)

- Brains name their sub-agents in `delegates` and emit `RunAgent(effect_id, agent, task)`.
- `build_registry([make_agent(...), ...], run_step_budget=N)` checks the delegation graph, then `PlainHost(registry, ...).start(thread, parent, task)`.
- For crash recovery, the same registry on `LangGraphHost(registry, ..., database=path)`: `start` in one process, `resume(thread, {})` in the next after a kill.

## Driving it with verify.py

Preconditions:

- `$V doctor` shows `build_registry: implemented` (ticket #6).

- **Parallel.** Run `$V drive subagents --variant parallel`. Expect `PASS subagents.parallel`. The verdict shows `finish_order` with `agent:0.1` first and `parent_folded` in listed order.
- **Stopped.** Run `$V drive subagents --variant stopped`. Expect `PASS subagents.stopped`. `scratch/harness.sqlite.json` has the `ledger` row and its `ledger_scopes` row.
- **Crash.** Run `$V drive subagents --variant crash` (needs `LangGraphHost: implemented`, #8). Expect `PASS subagents.crash`. The step files show exit 9 on `start` (`CRASH_AT=subagents.analyst.tool:1.0`), then `resume`. `scratch/executions.log` has every tool step once except `tool agent:0.0/tool:1.0`, which is there twice.
- **Proof.** `$VERIFY_ROOT/<run-id>/evidence/subagents.<variant>/verdict.json`.

## Gotchas

- Crash recovery of parallel children needs a durable host: `crash` runs on `LangGraphHost`, `parallel` and `stopped` on `PlainHost`.
- `crash` has two guards against a swap, and FAILs only when both are gone: one task per sub-agent (invariant 5), and tasks named by effect path. With tasks named by kind and no task per child (the prototype's bug), the analyst gets `result from agent:0.1/tool:1.0` and FAILs. With either guard alone it passes.
- The journey fails against broken code. With side-effect listing disabled in `AgentStep.run`, `stopped` FAILs. With `run_batch` pairing results in reverse finish order, `parallel` FAILs. Rerun those mutants after any change to the checks.
