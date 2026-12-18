---
name: verify-agent-harness
description: Run the agent harness (mlu-ai-lab/agent-harness) for real through its public Host API, one fresh process per step, and keep JSON evidence of what a run did (answer, tool calls, approvals, side effects, AG-UI events, crash recovery). Use to prove a kernel, contract, runtime or brain change works end to end, beyond its unit tests, or to check which M0 features work at this commit.
---

# Verify the agent harness

The harness is a Python library. Its user is an agent developer who builds brains, wraps them with `make_agent`, and calls `Host.start(thread, agent, task)` / `Host.resume(thread, answers)` on a runtime (`PlainHost`, `LangGraphHost`). This skill drives exactly that surface. The simple path (`Harness`, markdown agent files and `@tool`, ADR 0018) is sugar over that surface; the `simple` journey drives it through `examples/counter`. Each step runs in a fresh process, as the crash suite does. Only the external systems are faked (model, tools, human, campaign service), behind the ports the harness already defines, using the repo's own test kit (`tests/support.py`, `tests/scenario.py`).

The threads/runs API (S1, M2a) has one journey, `server` (J4): verify.py runs `tests/server_app.py` under uvicorn in its own process, kills and restarts it between steps, and each step talks HTTP from a fresh process. There is no UI.

All commands run from the repo root. `V=.claude/skills/verify-agent-harness/scripts/verify.py`.

## Launch

```sh
just setup
```

There is nothing to keep alive. Every drive step starts its own process with `uv run --no-sync python ...` and a disposable data dir. A run is ready when `$V doctor` exits 0. Doppler, Ollama and API keys are not needed: every model is scripted. The M1b journeys on Postgres (`postgres`, and the `postgres` variants of `fence` and `tracing`) need `just postgres` and the `TEST_DATABASE_URL` it prints; without it they fail, by design, rather than skip.

## Doctor

```sh
$V doctor
```

Read-only (it writes only to a temp dir it deletes). Prints JSON with the git branch, HEAD and dirty flag, plus these checks: `uv` on PATH, the venv matches `uv.lock`, Python 3.14, the public API imports, and `VERIFY_ROOT` is writable. It also probes every public M0 component and reports `implemented` or `stub` (still raising T0's `NotImplementedError`). That probe tells you which journeys can pass at this commit. Exit 0 means the checkout is worth driving. Exit 3 means fix the failing check first.

## Drive

```sh
$V list                                   # journeys and their variants
$V drive <journey> [--variant V]          # one journey (all variants by default)
$V drive all                              # every journey (same as `just verify`)
$V drive investigation --runtime plain    # the full scenario on the plain host
$V drive investigation --crash analyst.query2                     # kill inside a step, then resume
$V drive investigation --crash fixer.after_commit --crash-step approve
```

Journeys and the feature each proves are listed in [`features/README.md`](features/README.md). Each variant prints one line, `PASS`, `FAIL` or `PENDING`, with the failed checks or the stub that blocked it. The command exits with the worst outcome: 0 pass, 1 fail, 2 pending, 3 usage. `PENDING` is a failure (the feature does not work yet), not a skip. Never report a pending journey as verified.

`--crash LABEL` sets `CRASH_AT=LABEL` for one step, so the scenario's test doubles kill the process with `os._exit(9)` at that point. The journey checks the exit code is 9, runs `resume`, and continues. Labels (from `tests/support.py` and `tests/scenario.py`): `analyst.query2`, `fixer.after_commit` (needs `--crash-step approve`), `ledger.after_commit` (the `ledger` journey sets it itself), `after_start`, `after_llm:/<effect path>` (e.g. `after_llm:/llm:0`, `after_llm:/agent:0.0/llm:0`), `after_emit:/<effect path>`. Crash runs need a durable runtime, so `--runtime plain` refuses them.

To prove a change, drive every journey whose feature file lists the code you touched, not just one convenient variant. Then run `just test`, and for kernel or contract changes also `just crash` (or `just check` for everything CI runs).

## Evidence

Each run gets a run id (timestamp-pid, or `--run-id`). Everything lives under `VERIFY_ROOT` (default `/tmp/verify-agent-harness`):

```
$VERIFY_ROOT/<run-id>/scratch/<variant>/    disposable data dir: SQLite files, logs (removed by cleanup)
$VERIFY_ROOT/<run-id>/evidence/<variant>/   proof (kept)
  step-NN-<step>.json   argv, env overrides, cwd, exit code, duration, parsed result, full stdout and stderr
  verdict.json          outcome, every check with the observed value, pending reason, git HEAD and dirty flag
  scratch/              copy of the data dir at the end: text files as-is, each *.sqlite dumped to *.sqlite.json
```

Proof standards:

- Drive the public path (`make_agent`, `Host.start`/`resume`, `Harness`, the scenario CLI), never internal setters or kernel internals.
- Capture the action and the resulting state. The step files hold what was asked and returned. The verdict holds the checked values.
- Verify side effects alongside the answer: `service.sqlite.json` (campaign actions committed), `executions.log` (each model and tool execution), `tool-calls.jsonl` (what reached the tool layer, with key length and path), `observer.jsonl`.
- Fakes stand only where a port already isolates an external system (`ModelPort`, `ToolPort`, `HumanPort`, the campaign service). Never fake a kernel, contract or runtime component to get a journey green.
- Quote the evidence path and the `verdict.json` outcome in the PR. Paste the PASS/FAIL/PENDING lines.

## Cleanup

```sh
$V cleanup <run-id>
```

Removes `$VERIFY_ROOT/<run-id>/scratch/` only and confirms the evidence directory still holds verdicts (exit 1 if it holds none). Drive steps are short-lived. A step that exceeds 120 s gets its own process group killed (the group `verify.py` started, never anything matched by name), so no process outlives a drive. Run cleanup after failed iterations too.

## Isolation

Runs share nothing: no ports, and each run id gets its own data dirs. Concurrent runs, worktrees and agents are safe. Two drives with the same `--run-id` and journey write over each other's scratch, so leave `--run-id` unset unless you need a known path.

## Helpers

- `scripts/verify.py` (stdlib only, executable): `doctor`, `list`, `drive`, `cleanup`, as above. It owns the journey table, the checks, and evidence capture.
- `scripts/drive.py`: one journey variant in one process, run by `verify.py` as `uv run --no-sync python .claude/skills/verify-agent-harness/scripts/drive.py <journey> <variant> <scratch-dir>`, with the repo root as cwd and `PYTHONPATH`. It prints one JSON line, or `{"stub": "NotImplementedError", "message": "<file>:<function>"}` when a public component is still a stub. The `investigation` journey uses `python -m tests.scenario <dir> <mode> <thread> <runtime>` instead.

To add a journey: add its function to `drive.py` `JOURNEYS` (or reuse the scenario CLI), add its checks and variants to `verify.py` `JOURNEYS`, and add or update its feature file. Keep the maintenance loop with `/maintain-verification-skill`.
