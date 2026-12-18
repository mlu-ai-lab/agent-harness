# Record and replay

Every run a `Harness` makes is recorded into `<home>/harness.sqlite`: each model and tool result, keyed by thread, run, effect path and attempt, with a hash of its request, plus the run's task and the decisions that answered its questions. `await harness.replay(run_id)` re-runs the recorded agent on a fresh thread from those recordings and returns a `ReplayReport`: the same `AgentResult`, `first_divergence=None` and `live_calls=0`. `harness.replay(run_id, change=[path/to/helper.md])` swaps in a changed agent and stops at the first effect whose request differs, reporting its path with `result=None`. A replay never calls the model or a tool function, writes nothing to `home`, and is not recorded (E2, ADR 0026, ADR 0039, #48).

A fresh Harness also reads the public E1 record with `harness.record(run_id)`. The journey checks the result, effects, version stamps, trace and committed ledger outcome.

## Sub-features

- `replay-plain`: a run with a tool call (`lookup`), a sub-agent (`helper`) and an approved write (`publish`) recorded on `PlainHost` with an `AutoHuman`, then replayed unchanged and with the helper's prompt changed, each step in a fresh process.
- `replay-langgraph`: the same run recorded on `LangGraphHost`: it pauses for the approval and is resumed; the replays use a `Harness` with `runtime="langgraph"` and no human.
- Both variants check: every model and tool result recorded once at attempt 1 (a resumed segment records nothing twice); the unchanged replay equals the recorded result with `live_calls == 0`; the changed replay reports `["agent:0.1", "llm:0"]`; the replays' model (a `RaisingModel`) received no request; `executions.log` shows each model call and tool ran once, at record.

## How to get to it (user POV)

- `Harness.from_dir("agents", model=..., tools=[lookup, publish], ...)`, then `status = await harness.run("lead", task)`. Recording is on by default.
- Later, in any process: `report = await Harness.from_dir("agents", model=..., tools=[...]).replay(status.run_id)`.
- One change: `await harness.replay(run_id, change=[Path("variant/helper.md")])` (a prompt file, a model, a skill list, or a Python brain of the same name).

## Driving it with verify.py

Preconditions:

- `$V doctor` shows `Harness: implemented` and `SQLiteRecordingStore: implemented` (#48).

- **Plain.** Run `$V drive replay --variant plain`. Expect `PASS replay.plain`.
- **LangGraph.** Run `$V drive replay --variant langgraph`. Expect `PASS replay.langgraph`.
- **Proof.** `$VERIFY_ROOT/<run-id>/evidence/replay.<variant>/verdict.json`; `step-01-record.json` holds the recorded status and recordings, `step-02-replay.json` holds the E1 record and the unchanged replay report, and `step-03-change.json` holds the changed replay report. `scratch/.harness/harness.sqlite.json` holds the `recordings`, `recorded_runs` and `recorded_decisions` rows.

- The trial step promotes the same recording into an eval case and runs two trials on fresh threads. Both must pass using the recorded approval and write result, without calling the live tool.

## Gotchas

- The replay steps build their tools with `live=False`: calling one raises `LiveCall` and would change the result, so a replay that reached a tool fails the result check, not only the log check.
- The journey fails against broken code. With the replay handed the live model instead of `ReplayModel`, both replay steps raise `LiveCall` and exit non-zero.
- Replays use a temporary directory for their own stores, so the data dir holds only the recorded run's rows.
