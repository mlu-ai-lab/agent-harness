# Investigation end to end, with crashes

The M0 reference agent runs as a user would see it. An investigator delegates to an analyst (reads the pinned `funnel` skill, runs two metric queries) and a fixer (approval-gated, irreversible `pause_campaign` on an external service). It also runs a data-quality tool, pauses once for approval, and after approval answers in listed order. Every model and tool call runs once, the campaign is paused once, and the AG-UI stream and observer callbacks cover the run. If the process is killed mid-run, resume finishes with the same answer and no duplicate side effect (K2–K4, C1–C5, R1, A1, X0–X9).

## Sub-features

- `inv-pause` makes `start` pause with exactly one approval, for `pause_campaign` under `agent:0.1`, with a sha256 args hash, before the campaign is touched.
- `inv-approve` makes `approve` finish `done` with the scenario's `ANSWER`, with the campaign paused exactly once.
- `inv-once` runs every model and tool execution in `executions.log` exactly once (no-crash path).
- `inv-stream` ends the AG-UI events with `RUN_FINISHED` outcome `success`.
- `inv-observer` gives every observer callback one run id.
- `inv-plain` makes the same scenario on the plain host finish in `start` with the same answer (the human is answered inline).
- `inv-crash` kills a step at a `CRASH_AT` label. The step exits 9, `resume` reaches the same state, and the run finishes with the same answer and one campaign action.

## How to get to it (user POV)

- `python -m tests.scenario <data-dir> init|start|approve|approve-tampered|resume|edit-skill <thread> langgraph|plain`, one step per process, as the crash suite runs it. `build()` in `tests/scenario.py` shows the full user wiring: three `ToolLoopBrain`s, a skills library, ledger and approvals extensions, the outbox and AG-UI sink, the pinner, observers and the validator.

## Driving it with verify.py

Preconditions:

- `$V doctor` shows `implemented` for `LangGraphHost`, `ToolLoopBrain`, `delegate_spec`, `SkillLibrary`, the `SQLite*Store`s, `Outbox`, `LedgerExtension` and the validator.

- **Pause, then approve.** Run `$V drive investigation`. It runs `init`, `start`, then `approve` on LangGraph. Expect `PASS investigation.langgraph`. The `start` step result has one request with tool `pause_campaign`, `service.sqlite.json` has no actions after start, and the final status is `done` with the scenario answer.
- **Plain host.** Run `$V drive investigation --runtime plain`. Expect `PASS investigation.plain`, with `start` returning the finished answer.
- **Crash mid-query.** Run `$V drive investigation --crash analyst.query2`. Expect `start` to exit 9, `resume` to pause for the same approval, `approve` to finish with the answer, and `service.sqlite.json` to hold one action.
- **Crash after the external commit.** Run `$V drive investigation --crash fixer.after_commit --crash-step approve`. `approve` exits 9 after the service committed. `resume` finishes, and `actions` still holds one row (the service deduped on the idempotency key).
- **Proof.** `$VERIFY_ROOT/<run-id>/evidence/investigation.<runtime>[.crash-…]/`: `step-02-start.json` (the pause), the final step's `result.status` and `result.events`, `scratch/service.sqlite.json`, `scratch/executions.log`, `scratch/observer.jsonl`.

## Gotchas

- At 997250f every variant is `PENDING` at `start`: `build()` constructs stubbed components (`ToolLoopBrain`, the SQLite stores, `Outbox`, `SkillLibrary`, `LangGraphHost`). The scenario's stub message is empty, so read doctor's probe for the list. It turns green only when #4–#12 have all landed.
- `init` succeeds even at 997250f: it only writes the trusted `v1` and untrusted `EVIL` skills. Don't count it as progress.
- The exact per-crash counts (only the in-flight query repeats, events seen once, run id never regenerated) are the crash suite's assertions (`uv run pytest -m crash`, X0–X9). This journey proves the user-visible outcome and keeps the evidence. Run both for kernel, contract or runtime changes.
- Skill pinning across an edit (X5) is driven by hand: `--crash after_llm:/agent:0.0/llm:0`, then `uv run --no-sync python -m tests.scenario <scratch> edit-skill investigation langgraph` before resuming. `verify.py` has no variant for it yet.
- `approve-tampered` (stale args hash, X2) is also only reachable through the scenario CLI by hand for now.
- `--crash` with `--runtime plain` is refused: the plain host keeps no checkpoints.
