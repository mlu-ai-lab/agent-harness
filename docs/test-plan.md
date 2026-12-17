# Test plan

**Status:** approved by Mi · **Applies to:** every milestone · **Spec:** `prd.md` (IDs like K3, C2 refer to its section 6)

## 0. Scope

This plan covers the **harness**: kernel, contract extensions, feature extensions, ports and runtime adapters. These tests are deterministic (scripted models, test doubles) and answer one question: *does the harness keep its promises whatever the model says?*

**Agent behaviour is evaluated separately with evals** (cases and scorers in `evals/<agent>/`, run on Braintrust). This plan tests only the eval building blocks the harness provides (E1–E5): run records, record and replay, the trial runner and scorers.

## 1. Principles

1. **The acceptance tests are written before the code, by a different agent, and they define done.** Implementers make them pass. Implementers never redefine them.
2. **Strict expected-failure.** Every acceptance test starts marked `@pytest.mark.xfail(strict=True, reason="<ticket>")`. A ticket is done when its named tests pass and their markers are removed. Strict means a test that passes while still marked fails the run, so markers can't linger.
3. **Protected tests.** `tests/spec/`, `tests/crash/`, `tests/contract/` and `tests/arch/` are owned by Mi. Agents never delete, skip or weaken them; the only allowed change is removing an `xfail` marker when the test passes. Agents add their own tests freely in `tests/unit/`.
4. **No test hooks in production code.** Crashes are injected through test doubles (scripted model, fake services, a wrapped event sink), never through flags in `kernel/` or `contract/`.
5. **Deterministic by default.** No live model calls except the `live` layer. Scripted models are keyed by execution id.

## 2. Layout and markers

```
tests/
  conftest.py       registers markers, shared fixtures (section 4)
  spec/             protected · U* and A* tests below            marker: spec
  crash/            protected · X* scenarios, real process kills  marker: crash
  contract/         protected · R*, P*, O*, V*, RR*, M* suites    marker: contract
  arch/             protected · G* dependency rules               marker: arch
  unit/             agent-written, per ticket                     marker: unit
  live/             real provider calls, nightly from M1a         marker: live
```

| Marker | Runs | Command |
|---|---|---|
| `spec`, `unit`, `arch`, `contract` | Every PR | `uv run pytest -m "not crash and not live"` |
| `crash` | Every PR (CI) and by Mi locally for kernel/contract tickets | `uv run pytest -m crash` |
| `live` | On Mi's machine from M1a; nightly in CI from M1b (#55) | `just live` |

**Backends (from M1b).** The store contract suites (DB1–DB8), the crash catalogue, R2 and X8 run on SQLite and on Postgres, with the same assertions. Postgres cases read `TEST_DATABASE_URL`: `just postgres` starts the pinned Postgres image in Docker, and CI runs GitHub's Postgres service container on the same image. Each test gets a fresh schema. Without `TEST_DATABASE_URL` the Postgres cases skip locally, with a reason naming `just postgres`; CI always sets it, so they never skip there (ADR 0046).

## 3. Interface first

Tests import the public interface agreed in each milestone's grilling session: `prd.md` section 7, "Public interface (M0)" (module paths and signatures for effects, `Brain`, `make_agent`, `run_batch`, ports, ledger, approvals, skills, outbox) "Public interface (M1a)" (message parts, model port, prices, structured answers, version stamps, record and replay, cost cap) "Public interface (M1b)" (Postgres stores, fencing, run context and credentials, OpenTelemetry observer, MCP, Ollama) and "Public interface (building blocks)" (the `contained` risk level, questions, sandbox, run files, memory, guardrails, the block extensions and their agent-file keys). **T0 creates stub modules with those signatures that raise `NotImplementedError`**, so every test imports cleanly and fails for the right reason. Implementers replace the stubs; they don't change the signatures without a spec change.

## 4. Shared fixtures (adapt from `reference/prototype/step8`)

| Fixture | Purpose | Prototype source |
|---|---|---|
| `scripted_model` | Deterministic `ModelPort`: response chosen by execution id; can assert what the model view contained | `impl/world.py` `ScriptedModel` |
| `fake_service` | External system that dedupes on idempotency key; counts calls and actions | `impl/world.py` campaign service |
| `exec_log` | Counts real executions across processes (append + fsync) | `impl/world.py` `World.log` |
| `crash_runner` | Runs one scenario step in a new process; `CRASH_AT=<label>` kills it with `os._exit(9)` at that point; returns exit code and JSON result | `acceptance.py`, `tests/test_acceptance.py` |
| `crash_sink` | Wraps the event sink to kill right after events are written | `impl/world.py` `CrashAfterEmit` |
| `stream_checker` | Validates AG-UI events against `ag-ui-protocol` models and checks completeness | `tests/stream_checks.py` |
| `skill_factory` | Writes skills into trusted and untrusted source folders, with versions | `impl/world.py` `write_skill` |
| `tmp_stores` | One fresh SQLite file per test, WAL mode (M0), or a fresh Postgres schema per test (M1b+), for checkpoints, ledger, approvals, pins, attempts, events, recordings and the LangGraph host's tables; parametrised by backend | — |
| `span_exporter` | (M1b) OpenTelemetry's in-memory span exporter behind a tracer provider, for `OpenTelemetryObserver` and Pydantic AI's model spans | — |
| `fake_mcp_server` | (M1b) An in-process server built with the `mcp` SDK, on stdio and streamable HTTP: configurable tools, annotations and errors; can add a tool or change a schema mid-run and send `tools/list_changed`; counts calls | — |
| `fake_credentials` | (M1b) A `CredentialResolver` that returns a sentinel secret per name and logs each lookup with its handle | — |
| `docker_sandbox` | (Building blocks) A `DockerSandbox` on a small pinned image, deleted after the test. Skips locally with a reason when Docker is missing; CI always has Docker, so it never skips there | — |
| `fake_sandbox` | (Building blocks) An in-memory `SandboxBackend` that keeps files and a command log per name, can be told to lose a sandbox (to test the rebuild), and counts commands | — |
| `mem0_local` | (Building blocks) mem0 as a library with an in-memory vector store and fact extraction off, so M1 runs without a network | — |
| `secret_sentinels` | (Building blocks) A sentinel secret and a sentinel piece of personal data, plus a helper that looks for them in every store row, span, event, recording and model view | — |
| `long_runs` | (Building blocks) Recordings of long runs of the coding and chat reference agents, for compaction's bake-off and U52 | — |

## 5. Catalogue

### Spec tests: `tests/spec/` (M0 unless noted)

| ID | Test | Spec IDs | Origin |
|---|---|---|---|
| U1 | Results joined in listed order, not arrival order; plus a property-based version (`hypothesis`): any completion order gives listed order | K3 | prototype + new |
| U2 | Unknown effect type raises | K3 | prototype |
| U3 | Duplicate effect ids rejected | K3 | prototype |
| U4 | `Done` can't be batched with other effects | K3 | prototype |
| U5 | Siblings finish before a pause propagates | K3 | new |
| U6 | Approval bound to exact arguments: approved, denied, stale; argument key order doesn't matter; the canonical hash matches a fixed test vector; NaN or infinity in arguments gives `invalid_args` | C2 | prototype + new |
| U7 | Ledger returns the stored result without calling the tool again; `invalid_args` and `permanent` failures are stored as done and replay returns the same error | C1 | prototype + new |
| U8 | Crash mid-call on a non-idempotent tool gives `unknown_outcome`, tool not called; a timeout after sending on a `write` or `irreversible` tool gives `unknown_outcome`, never `retryable` | C1, K5 | prototype + new |
| U9 | All four error kinds map to the right result status; `retryable` clears the ledger key only when the port guarantees nothing was sent, and is retried in the step up to `max_attempts` (default 1); the third `invalid_args` strike returns `permanent` | K5, C1 | prototype + new |
| U10 | Skill format validation: bad names, name/folder mismatch, empty or long description, invalid YAML | F1 | prototype |
| U11 | Later source wins; untrusted can't shadow trusted; untrusted labelled in model view | F1 | prototype |
| U12 | A run keeps the skill version it started with; a new snapshot sees the new one | C3 | prototype |
| U13 | Level-3 skill files read on demand; missing file lists what exists | F1 | prototype |
| U14 | Skills never grant tools; unknown tool names (including `skills_snapshot`) return `invalid_args`; provider-native tools are refused unless explicitly allowlisted as read-only | F1, C4, K7 | prototype |
| U15 | AG-UI interrupt ↔ resume round trip, including cancel | C2, C5 | prototype |
| U16 | Fail closed: agent with a write or irreversible tool and no ledger refuses to start; approval-gated tool and no approvals refuses to start | K7 | new |
| U17 | Pipeline order is fixed (allowlist → validate arguments → guardrails → approval → ledger → tool → redact → events) whatever order extensions are registered in; a call with invalid arguments is rejected before any approval is requested; port wrappers and `model_view` hooks also run in the fixed stage order; one extension returning `Allow` and another `Block` gives `Block`, in either registration order | K7 | new |
| U18 | A sub-agent receives only its task, not the parent's transcript; its effects carry its own path; a stopped or failed child reaches the parent as `permanent` with its partial answer and the side effects that ran or are `unknown_outcome` | K4 | new |
| U19 | `make_agent` stops at max steps with a stopped result; the run-wide step budget stops a deep acyclic tree | K2, K4 | new |
| U20 | Agent state round-trips through JSON; a state at least two versions old is upgraded step by step (v1→v2→v3); the kernel never reads the transcript field | K8 | new |
| U21 | A brain loads its prompt files; the prompt hash changes when a file changes and is identical otherwise | A2 | new |
| U22 | Golden test: the reference scenario produces exactly the recorded list of effect paths, stored with the brain's state version. A changed list passes only when the brain's state version is higher than the stored one and `upgrades` has a step from it (the K9 migration); otherwise the test fails and names the first changed path (M1a adds the migration rule) | K1, K9 | new |
| U23 | A final answer returned together with other tool calls: the other calls run first, then the run finishes with that answer and no extra model call; if any of those calls is denied, errors or is `unknown_outcome`, the answer is discarded and the model is called again | A1, K3 | new |
| U24 | A typed `Decision` is required at resume: an invalid answer is rejected and the approval asked again; effect results that aren't JSON-serialisable are rejected; a non-JSON result after the side effect ran is stored in the ledger as done with an error and never re-run | C2, R1, K1, C1 | new |
| U25 | A brain can't bypass the pipeline: a custom brain that emits `CallTool` for an approval-gated tool still pauses for approval, and one that emits an unknown tool name gets `invalid_args`, with no change to the brain | K7 | new |
| U26 | The scripted model repeats tool call id `call_0` on every turn: no ledger hit or approval carries over between turns | K1, C1, C2 | new |
| U27 | Two approval-gated calls in one batch (and in two parallel sub-agents) come out as one pause; a partial answer applies by approval id and the unanswered one is asked again | C2, K3 | new |
| U28 | An answer that arrives after `expires_at` is stale and the approval is asked again; a recorded decision still executes after expiry | C2 | new |
| U29 | `build_registry` rejects a delegation cycle and a delegate to an unregistered agent | K4 | new |
| U30 | `Host.start` on a thread that has a paused run raises | Host | new |
| U31 | A model that calls `skills_snapshot` gets `invalid_args`; pinning happens only in the runtime's pin step | C3, K7 | new |
| U32 | `ModelFailure` ends the agent `failed` with no kernel retry | K5, P1 | new |
| U33 | `ToolContext.idempotency_key` = sha256 of (thread id, run id, effect path), identical across a retry and a crash replay | C1, inv 6 | new |
| U34 | Two runs on one thread don't dedupe each other's outbox events; a resume emits AG-UI `runId` `<run_id>.<n>` with a new segment; `RUN_STARTED` is emitted once per segment and `TOOL_CALL_RESULT` once per run | C5 | new |
| U35 | (M1a) Structured answers: with an output type, `final_answer` carries its JSON schema and a valid answer reaches `Done.answer` as the model's JSON; an invalid answer gets the validation error back and up to `answer_retries` (default 2) retries, then the run ends `failed` with an error naming the limit and the last validation error; a text-only reply gets up to `text_nudges` (default 1) nudges, then fails the same way; both limits are set per agent, in Python and in markdown; with no output type the answer is a string, as in M0 | A3, A1, K2 | new |
| U36 | (M1a) Version stamps on LangGraph: every agent that starts, sub-agents included, records its stamp; after a pause, a prompt-only change finishes on the old prompt with the stamp unchanged; a model change and a tool schema change each raise `VersionChanged` with the diff, and `accept_new_version=True` continues on the new version and records both stamps; a higher state version without an `upgrades` step raises `VersionChanged` even when accepted, and with one the run resumes | K9, K8 | new |
| U37 | (M1a) Replay: a recorded run with a tool call, a sub-agent and an approval replays to an identical `AgentResult` with `live_calls == 0`, through a model port and a tool port that raise on any call; each recording is keyed by (thread, run, path, attempt), a path recorded at attempts 1 and 2 replays from attempt 2, and a replayed completed step writes no second recording | E2 | new |
| U38 | (M1a) Replay with one change: replacing a sub-agent's prompt file reports that sub-agent's first model call as `first_divergence` and serves every earlier effect from the recording; replacing the model reports the first model call; an unchanged replay reports `None`; no replay makes a live call | E2 | new |
| U39 | (M1a) Cost recording: every model call's `Usage` (input, output, cache read, cache write, `cost_usd`) reaches `ModelResult` and the observer; `AgentResult.usage` sums the run's calls, sub-agents included; checked with a scripted model's fixed usage and a fixed price | K11, P5 | new |
| U40 | (M1a) Cost cap: when the spend has reached `max_cost_usd`, the run stops before its next model call with `stopped`, error `cost budget spent`, its partial answer, steps and side effects; a parent and two sub-agents share one cap, each child getting what is left when it starts; the tighter of the agent's and the run's cap applies; a model with no price under a cap fails the run; a replay of a capped run stops at the same step with no live call | K11, K4, E2 | new |
| U41 | (M1b) Run context on LangGraph: `Harness.run(context=RunContext(user_id, tenant_id, credentials=...))` gives every tool call, in the parent and in a sub-agent, the same `ToolContext.run_context`, and observers the same `RunInfo.context`; after a pause and resume it is the context saved at start, with nothing re-supplied; with no context tools see `RunContext()`; `budget_usd` stops a run like `max_cost_usd`, and the tightest of the agent's, the run's and the context's caps applies; `permissions` and `memory_scope` are empty | K6, K11, F8 | new |
| U42 | (M1b) Credentials: a tool calls `ctx.secret("token")` and gets the sentinel from `fake_credentials`, looked up with the run's handle inside the tool's durable step, and looked up again after a pause and resume; the sentinel appears nowhere in checkpoints, store rows (ledger, recordings, run records, outbox), exported spans (content off and on), AG-UI events, the model view or `explain()`, for a tool that doesn't return it; a missing secret gives a `permanent` tool failure naming the handle and the name | K6, S4 | new |
| U43 | (M1b) MCP risk defaults: an unconfigured tool of `fake_mcp_server` becomes a `ToolSpec` with risk `write` and `idempotent=False`; an agent that names the server without the ledger fails closed at build; a crash mid-call gives `unknown_outcome` with no second call; per-tool config `read`, `irreversible`, `idempotent` and `approval` gives the matching spec, and `approval` pauses for approval; `readOnlyHint` and `idempotentHint` on an unconfigured tool leave it a non-idempotent write, and `explain()` shows them next to the configured risk; a tool name that clashes across servers or with a `@tool` fails at build | P3, C1, C2, K7, inv 12 | new |
| U44 | (M1b) MCP pinning: `fake_mcp_server` adds a tool and changes another's schema mid-run and sends `tools/list_changed`; the running run, across a pause, sees only the tools and schemas pinned at its start, and a call to the new tool gets `invalid_args`; the next run sees the new list; the pinned schemas are in the version stamp's `tool_schemas`; each run connects with secrets resolved for its own run context, never another run's | P3, C3, K9, K6 | new |
| U45 | (Developer tools, #146) `just run` on `examples/counter`, with a scripted model and no network (the test calls `agents.cli.main(argv, model=...)` with its model, ADR 0067): `just run lead '<ask>' --tools <module>` prints only the answer on stdout and exits 0; with `--json` stdout is one JSON object with exactly `type` `result`, `answer`, `status` `done`, `is_error` `false`, `reason` `null`, `cost`, `run_id` and `thread_id`, and exits 0; the plain and LangGraph runtimes give the same answer; `--tools` collects every `@tool` function in the module; an agent naming a tool that no `--tools` module provides exits 1 with the tool's name on stderr and makes no model call | D2, K7 | new |
| U46 | (Developer tools, #146) `just run` statuses and exit codes: with `--runtime langgraph` and an approval-gated tool, the run exits 2 and `--json` gives `status` `paused`, `reason` and `answer` `null`, `cost` equal to `Paused.usage.cost_usd` (U47), and `requests` with each pending request's approval id, tool name, arguments and arguments hash, plus the `run_id` and `thread_id` of the paused run; a model failure exits 1 with `status` `failed`, `is_error` `true` and `reason` `null`; an agent whose `max_cost_usd` is spent exits 3 with `status` `stopped`, `is_error` `true`, `reason` `cost` and its partial answer; an agent that reaches `max_steps` exits 3 with `status` `stopped` and `reason` `steps`, and so does a run whose run step budget is spent; a model with no price gives `cost` `null`; `--model` replaces the agent file's model; without `--json` a run with no answer prints nothing on stdout; a usage error exits with none of 0–3 and prints nothing on stdout | D2, K2, K11, C2 | new |
| U47 | (Developer tools, #146) Spend on a paused run, on LangGraph, with a scripted model at a fixed cost per call: a parent makes one model call, then delegates to two parallel children; one finishes after two calls, the other makes one call and asks for approval. `Paused.usage` sums the parent's call, the finished child's `AgentResult.usage` and the paused child's call, tokens and `cost_usd` both. After approving, the finished run's `AgentResult.usage` equals `Paused.usage` plus the calls made after the pause, each call counted once. A run that pauses twice reports at its second pause the whole run so far, never the sum of both pauses' figures. A model with no price gives `cost_usd` `None`. Uncapped and capped runs report the same figures; nothing in the checkpoint, state or stores changes | D2, K11, K4, C2 | new |
| U48 | (Building blocks) The `contained` risk level: a contained tool runs with no approval; an agent with a contained tool and no extensions providing `"ledger"` and `"sandbox"` fails closed at `make_agent`; a contained call goes through the ledger (a stored result is served, not re-run); the version stamp records the policy `contained`; with the default config the sandbox has no network (a command that reaches out fails); a tool that copies a file out of the sandbox is `irreversible` and pauses for approval, and a denial leaves nothing outside the sandbox | F7, K7, C1, C4, K9 | new |
| U49 | (Building blocks) Sandbox lifecycle on `fake_sandbox`: the run's sandbox name is `sandbox_name(thread_id, run_id)` and stays the same across a pause and resume; a finished run's sandbox is deleted; a sandbox older than its `ttl_s` is deleted; no environment variable or file in the sandbox holds a value from `fake_credentials` | F7, K6 | new |
| U50 | (Building blocks) Workspace: the folder is copied into the sandbox at run start; file tools change only the copy; a path outside the copy is refused; `apply_changes` shows the patch in its approval request and, once approved, changes the real files exactly as the patch says; a denial leaves them unchanged; an edited patch needs a new approval; a real file changed since the copy fails the apply as `permanent`, naming the file | F2, C2, C1, inv 7 | new |
| U51 | (Building blocks) Compaction trims: with `clear_tool_results`, `deduplicate_file_reads` and `clamp_oversized_messages` on, the model view the scripted model receives is trimmed while the saved transcript is unchanged; a replay sends the same model views (no divergence); an agent without `compaction:` sends exactly the views it sent before | F4, E2 | new |
| U52 | (Building blocks) Compaction summaries: a run that passes `threshold_tokens`, and one whose model calls `compact`, emit one summary model call each; the next model view holds the summary, the last `keep_tokens` verbatim and every user instruction verbatim; a second summary is built on the first; a replay serves each summary from the recording with `live_calls == 0`; a resume after the summary step reuses it; a failing summary call falls back to clearing old tool results and the run continues; a `ToolLoopState` v2 upgrades to v3 | F4, E2, K8 | new |
| U53 | (Building blocks) Large outputs: a tool result over `limit_chars` reaches the model as its head, its tail and a path; `read_output` returns the middle; the file is stored once per effect path, also when the step re-runs; a replay and a resume see the same file and views; `read_output` on another run's path gets `invalid_args`; under the limit nothing changes | F5, E2 | new |
| U54 | (Building blocks) Memory rules: a built-in read sees the memory the run started with, even after a write in the same run, across a pause and resume; a mem0 read is recorded and a replay serves it with no call to mem0; `remember` and `forget` go through the ledger, so a repeated step writes once; `memory_scope` `user`, `tenant` and `agent` keep scopes apart, two tenants never see each other's memory, and a scope whose id is missing fails closed; text recalled from memory that names a tool doesn't grant it | F3, C3, C1, K6, inv 10, inv 12 | new |
| U55 | (Building blocks) Redaction, with `secret_sentinels` in a tool result: the model view, AG-UI events and recordings hold the redacted text, never the sentinels; the redact-result stage runs after the tool and before events, whatever order extensions are registered in; an agent without `guardrails:` is unchanged | F6, K7, inv 8 | new |
| U56 | (Building blocks) Injection defence and policy: a tool result with a known injection string reaches the model with a warning (`warn`) or replaced (`replace`); a policy returning `Block` stops a call before any approval is asked; `NeedsApproval` pauses it; with two policies the most restrictive wins in either order | F6, K7, inv 12 | new |
| U57 | (Building blocks) Questions: a decision question and an approval in one batch, and a question from a parallel sub-agent, come out as one pause; `Host.resume` answers them by id in one call; a `Choice` reaches the model as the `ask_user` result; a free-text question takes a `Choice` with text; a malformed question (one option, two recommended, a score for an unnamed quality) gets `invalid_args` naming the rule; an answer after `expires_at` is stale and asked again; answers are saved in the approval store and a replay serves them with no pause | F9, C2, K3, E2 | new |
| U58 | (Building blocks) A2UI: each question and approval in a pause is also written to the outbox as an A2UI message, once per key, across a resume; the message names the question's options, the recommended one and the scores; the text renderer prints options, gains, costs, the recommended and current marks, and the score table in quality order | F9, C5 | new |
| A1 | Full investigation scenario on the plain runtime: correct answer, one side effect, valid AG-UI stream | K2, K4, A1, C5 | prototype |

### Crash scenarios: `tests/crash/` (M0 on SQLite; from M1b on SQLite and Postgres)

**Setup** (same as prototype): investigator fans out to an analyst (reads a skill, two queries), a fixer (approval-gated, irreversible, idempotent external service) and a data-quality tool. An untrusted source offers a tampered copy of the analyst's skill.

| ID | Kill or event | Expected | Spec IDs |
|---|---|---|---|
| X0 | None | Pauses for approval → approve → answer in listed order; every call ran once; interrupt carries sub-agent tool call id and args hash; waiting sub-agent reported suspended | K3, K4, C2, C5 |
| X1 | Inside analyst's 2nd query | Resume: nothing finished re-runs; only the in-flight query repeats | R1, K3 |
| X2 | Approve with wrong args hash | Nothing executes; asked again with a new approval id | C2 |
| X3 | After the external service committed | Action happened once (service called twice, deduped); ledger retried with same key; answer identical to X0; no model call ran twice; stream valid with 2 unfinished runs | C1, C5 |
| X4 | Right after the orchestrator's model call returned | Only that model call repeats | R1 |
| X5 | After analyst chose to read its skill; skill edited on disk | Resumed run reads original version; a new run (same or new thread) reads the new one and asks for its own approval | C3, C2 |
| X6 | After a step's events were written, before its result was saved | Step re-runs; UI sees its events once | C5 |
| X9 | Right after run start, before any effect | Resume reads back the persisted run id; it is never regenerated; ledger and approval scopes are unchanged | inv 6, C1, C2 |
| X11 (Developer tools, #146) | U47's run that pauses twice, with a cost cap: after the first approval, killed right after the model serves the paused child's next call, then resumed until it pauses again (the finished child is done before the first pause, so no other call is in flight) | `Paused.usage` includes the lost call's charge (ADR 0062) and equals the spend of the uninterrupted run plus that charge; after approving, the finished run's `AgentResult.usage` equals `Paused.usage` plus the calls after the pause | D2, K11 |
| X7 (M2) | Kill a worker mid-run while a second worker is idle | The second worker takes the run after the lease expires and finishes it; same result as X0; nothing finished re-runs; no thread is ever held by two workers; spans from both workers share one trace id | S7, R1 |
| X8 (M1b) | Run X1 and X3 with the OpenTelemetry adapter and an in-memory exporter, on both backends | Replayed completed steps emit no spans; the in-flight step emits a second span with `harness.attempt` = 2; every span of the run, before and after the kill, shares one trace id and has the right parent; a pause for approval leaves no open span | P4 |
| X12 (Building blocks) | A run with sandbox commands, killed during its third contained command; the sandbox is left running | Resume reattaches to the same sandbox by name; the first two commands don't run again; the killed command returns `unknown_outcome`; no model call ran twice | F7, C1 |
| X13 (Building blocks) | As X12, but the sandbox is deleted while the process is down | Resume creates a fresh sandbox, replays the two finished commands into it in finish order, and the run finishes with X12's answer; no model call ran twice | F7 |
| X14 (Building blocks) | Right after `apply_changes` wrote the real files, before its result was saved | The real files hold the patch once; resume returns the stored result without applying again | F2, C1 |
| X15 (Building blocks) | Right after the summary model call returned, before its result was saved; and again right after it was saved | The first: only the summary call repeats. The second: no summary call repeats, and the next model view holds the saved summary | F4, R1 |
| X16 (Building blocks) | Right after a `remember` committed in the provider (built-in and mem0) | One memory entry, under the same idempotency key; the run finishes with the uninterrupted answer | F3, C1 |
| X17 (Building blocks) | While a question and an approval wait; and right after their answers were saved, before the run continued | Neither kill asks again; the answers apply once and the run finishes with the uninterrupted answer | F9, C2 |
| X10 (M1b) | A run capped with `max_cost_usd`, a parent and two parallel sub-agents, on a scripted model with a fixed cost per call, killed during model calls three times, then resumed to the end | The calls the scripted model served (counted across processes) cost at most the cap plus one call per running agent; the run ends `stopped` with error `cost budget spent` or `done` under the cap; `just formal`'s `cost-cap` check reports no expected break | K11, #83 |

### Contract suites: `tests/contract/`

| ID | Suite | Applies to | Milestone |
|---|---|---|---|
| R1 | A1 and X0 behaviour identical on every runtime adapter, including parallel sub-agents: same effect paths, answer, side effects, the same multiset of AG-UI events (nothing missing or duplicated) and each agent's own events in the same order; the interleaving of sibling sub-agents and the order of one batch's results are not compared (invariant 4, ADR 0016); pause boundaries are not compared; the parallel sub-agent case passes on SQLite | plain, LangGraph (and any future engine) | M0 |
| R2 | Full crash catalogue passes | every durable runtime | M0 / M1b |
| P1 | Model port conformance, with Pydantic AI's `FunctionModel` (no network): text, a tool call and thinking come back as the same `Msg` shape; provider errors map to `ModelFailure(retryable \| permanent)`; `Usage` carries tokens and cost; `CallLLM.settings["model"]` picks the model; a fallback answers and is named in `ModelResult.model`; strict mode is requested for tools where the provider supports it | `ports/model.py` | M1a |
| P2 | Tool schemas: the schemas `@tool` generates for fixed sample functions (scalars, optional and default values, a nested model, a list, an enum, a docstring description, a `ToolContext` parameter left out) equal pinned JSON files | `ports/model.tool_schema` through `agents/tools.py` | M1a |
| P3 | MCP client against `fake_mcp_server` on stdio and streamable HTTP: text, image and resource content give the same result parts as an equivalent `@tool`; an `isError` result is `permanent`; a failure before the request is sent is `retryable`, one after it is `unknown_outcome` for a write; the `ToolSpec`s built from a fixed tool list, with and without per-tool config, equal pinned JSON files | `ports/mcp.py` | M1b |
| P4 | Tracing conformance: a fixed scripted run with a tool call, a sub-agent and an approval, exported to `span_exporter`, gives span names, parent links and attribute keys equal to a pinned JSON file, Pydantic AI's model spans included | `ports/otel.py` | M1b |
| P5 | Prices: `price` matches `genai-prices` for fixed usage on a sample of models, cache tokens included; an unknown model gives `None` | `ports/prices.py` | M1a |
| P6 | Message parts round trip, one case per part type (text with citations, tool call, tool result with nested parts and `is_error`, thinking with signature, image, document): a `Msg` survives JSON storage unchanged, and `Msg` → Pydantic AI messages → `Msg` is unchanged, with the thinking signature byte-identical; a v1 `ToolLoopState` upgrades to v2 parts | `contract/messages.py` (re-exported by `agents/messages.py`), `ports/model.py` | M1a |
| V1 | Upstream tracking: every vendored file has a header and a `vendor.toml` entry; the upstream-diff job flags a changed source path | `vendor.toml`, T5 job | after M2 (ADR 0051) |
| DB1 | Ledger store: `start`, `finish`, `clear` and `get` behave the same on both backends; a finished entry keeps its result; a cleared key is gone; `under(scope)` lists the scope's side effects and their status; a second connection sees every committed write | SQLite and Postgres ledger stores | M1b |
| DB2 | Approval store: a decision put under one run scope reads back unchanged; another run or path sees none; a repeated put changes nothing | SQLite and Postgres approval stores | M1b |
| DB3 | Pin store: pins (skills and MCP tool lists) round-trip by run scope; a repeated put changes nothing | SQLite and Postgres pin stores | M1b |
| DB4 | Attempt store: `increment` returns 1, 2, 3 per scope; two connections incrementing one scope at once lose no count | SQLite and Postgres attempt stores | M1b |
| DB5 | Outbox store: `append` dedupes by key and returns the stored sequence number; with two writers committing out of order, a reader reading after N never misses a later commit with a lower number; `read(after)` returns events in sequence order | SQLite and Postgres outbox stores | M1b |
| DB6 | Recording store and run records: `put` is idempotent per (thread, run, path, attempt); `run` returns a run's recordings in order; `begin`, `started`, `decide` and `decisions` round-trip | SQLite and Postgres recording stores | M1b |
| DB7 | The LangGraph host's tables (#80): the stamp log's `begin`, `put` (idempotent per index), `latest`, and the `waiting` paths a clean pause saves; the segment store's first and next segment; the answer store keeps typed answers and their arrival times until their question closes | `contract/runs.py` on SQLite and Postgres | M1b |
| DB8 | Fencing: a second `acquire` while the thread is held raises `ThreadBusy`; tokens grow by one per acquire; on Postgres, after the holder's lock connection is terminated (`pg_terminate_backend`) and a second execution acquires, every write under the first fence, to each store and to the checkpointer, raises `StaleFence` and leaves every row unchanged; on SQLite a held fence never goes stale | `SQLiteThreadLock`, `PostgresThreadLock`, every store | M1b |
| RR1 | Run record (spec E1): schema round-trips; outcome equals the ledger's committed side effects; version stamp present | run record export | M3 |
| O1 | Observers: callbacks arrive in order with effect paths; after a kill mid-step, the re-run's `EffectContext.attempt` is 2 (`RecordingObserver`, M0); an observer or exporter that raises doesn't change the result, retries or checkpoints; a human wait produces `approval.requested` and `approval.resolved` sharing the approval id; the OpenTelemetry adapter's spans carry the GenAI and `harness.*` attributes, and model spans carry them via the span processor (M1b) | test observer, OpenTelemetry adapter | M0 / M1b |
| O2 | Tracing content: with defaults, no exported span attribute or event carries the prompt, a model response, a tool argument or a tool result (sentinel strings checked over every span); with `content=True` they appear | OpenTelemetry adapter | M1b |
| M1 | Memory provider: write then read; no duplicate after replay; tenant isolation; delete deletes | built-in (SQLite and Postgres) and mem0 (`mem0_local`) | Building blocks |
| SB1 | Sandbox backends: create a named sandbox, run a command, write and read a file, attach to it by name from a new backend object, `SandboxGone` after delete, delete twice without error, no network by default | `DockerSandbox` (`docker_sandbox`), `E2BSandbox` (skipped while `E2B_API_KEY` is unset) | Building blocks |
| H1 | Harness trims: fixed message lists give pinned model views for each trim, so a Harness upgrade that changes a trim fails the test | `ports/harness.py` trims | Building blocks |
| H2 | Harness output limits: fixed outputs give pinned heads, tails and stored files | `ports/harness.py` limits | Building blocks |
| H3 | Harness detectors and defender: fixed texts (secrets, personal data, Australian numbers, known injections, clean text) give pinned redactions and verdicts | `ports/harness.py` redactor and injection check | Building blocks |
| H4 | Harness file system: the file tools' results on a fixed folder, and the paths refused by the path patterns, equal pinned JSON files | `ports/harness.py` file system | Building blocks |
| O3 | Trace redaction: with `content=True` and a redactor, no exported span attribute or event carries a sentinel from `secret_sentinels`; with no redactor they appear | OpenTelemetry adapter | Building blocks |
| UI1 | A2UI: the messages `to_a2ui` builds for fixed questions and approvals validate against `a2ui-agent-sdk`'s schema and equal pinned JSON files | `ports/a2ui.py` | Building blocks |

### Architecture: `tests/arch/`

| ID | Rule | Spec |
|---|---|---|
| G1 | `kernel/` and `contract/` import no agent framework | invariant 1 |
| G2 | Outside `tests/` and `server/`, each third-party library other than pydantic is imported in exactly one module | invariant 1 |
| G3 | Nothing imports `reference/` | AGENTS.md |
| G4 | Only `runtimes/langgraph.py` calls LangGraph `invoke`/`stream` (sync or async), and every call passes `durability="sync"` | R1 |
| G5 | (Developer tools, #145) Layer rule: `lint-imports`, as `just check` runs it, passes on the tree; the contract in `pyproject.toml` covers exactly `kernel`, `contract`, `features`, `ports`, `runtimes` and `agents`, in the order `kernel` ← `contract` ← {`features`, `ports`} ← `runtimes` ← `agents` with `features` and `ports` independent; on a temporary copy of the tree, a module under `ports/` that imports `agents`, or one under `features/` that imports `ports`, makes it fail | D1, inv 1 |
| G6 | (Building blocks) Each `examples/<agent>/` folder of a reference agent holds only markdown agent files, `@tool` modules and data; a tool module imports `agents.tools`, the standard library and the libraries its tools call, never `kernel`, `contract`, `features`, `ports` or `runtimes` | B1–B3, ADR 0068 |

### Live: `tests/live/` (from M1a; nightly in CI from M1b)

| ID | Test |
|---|---|
| L1 | One real call per configured provider through `PydanticAIModel`: text, a tool call, `Usage` with a cost, and a thinking round trip (the signed thinking part sent back on the next call is accepted). Providers: Claude on Vertex AI (Google Application Default Credentials, no key file), and Gemini, Claude and GPT on API keys, each skipped while its key is unset (ADR 0064): `just live` on Mi's machine, and nightly in CI from M1b (CI1). The same run then replays from its recording with zero live calls (M1a done) |
| L2 | (M1b) Ollama, built by config only (#54): through `PydanticAIModel("ollama:<model>")` against a local Ollama with a small, pinned tool-calling model: text, a tool call, `Usage` with tokens and `cost_usd` `None`; the run replays from its recording with zero live calls |
| L3 | (Building blocks) The coding reference agent on a real model makes a toy project's failing test pass, in a fresh copy; skipped while no provider key is set |
| L4 | (Building blocks) The recommender reference agent on a real model recommends only real items new to a fixed user, and answers one fixed question about the synthetic data correctly; skipped while no provider key is set |
| L5 | (Building blocks) The chat reference agent on a real model uses a fact from turn 1 correctly in turn 3 of one thread; skipped while no provider key is set |

### Verify journeys (building blocks)

Each reference agent gets a journey in the verify-agent-harness skill, driven with a scripted model in fresh processes, with a kill and resume. Each block ticket extends the journeys of the agents it switches over.

| ID | Journey |
|---|---|
| J1 | `coding`: the coding reference agent fixes its toy project |
| J2 | `recommender`: the recommender reference agent recommends for a fixed user and answers a data question |
| J3 | `chat`: three turns on one thread, with a kill between turns |

### CI checks (M1b)

| ID | Check |
|---|---|
| CI1 | `.github/workflows/nightly.yml` runs `just live` every night and on manual dispatch: each provider's live checks run when its key is a repository secret (L2 on Ollama in Docker with Gemini), skipping the rest, and Vertex runs once its Workload Identity Federation variables exist, with no key file. Done when one run is green on a key (#55, ADR 0064) |

### M1a owning areas

Each M1a test ID belongs to exactly one area of the draft M1a tickets; T0 comes first and blocks them all.

| Area | Test IDs |
|---|---|
| (a) Message parts and round trip (first ticket after T0) | P6 |
| (b) Model port on Claude via Vertex, and prices | P1, P5 |
| (c) `@tool` schemas from Pydantic AI | P2 |
| (d) Structured answers | U35 |
| (e) Version stamps | U36, U22 |
| (f) Record and replay | U37, U38 |
| (g) Cost recording and cap | U39, U40 |
| (h) Live checks | L1 |

### M1b owning areas

Each M1b test ID belongs to exactly one area of the draft M1b tickets; T0 comes first and blocks them all. (b), and the Postgres legs of X8 and X10, build on (a).

| Area | Test IDs |
|---|---|
| (a) Postgres stores, the stamp log (#80) and the checkpointer (first ticket after T0) | DB1–DB7; R2 and the crash catalogue (X0–X6, X9) on Postgres |
| (b) Fencing (arena) | DB8; formal property `StaleFenceNeverWrites` |
| (c) Run context and credentials | U41, U42 |
| (d) OpenTelemetry tracing and Langfuse (arena) | X8, P4, O1 (M1b part), O2 |
| (e) MCP (arena) | P3, U43, U44 |
| (f) Ollama provider (#54) | L2 |
| (g) No re-billing after a kill (#83) | X10 |
| (h) Nightly live CI (#55) | CI1 |

### Developer tools owning areas (ADR 0065)

These tickets follow M1b and have no T0: each writes its listed tests first, in the protected folder, and Mi reviews them in its PR (CODEOWNERS). #145 and #146 run in parallel; #148 is blocked by #145; #147 is Later and gets its tests when it is grilled.

| Ticket | Test IDs |
|---|---|
| #145 Layer rule (D1) | G5 |
| #146 `just run` (D2), with the spend on a paused run | U45, U46, U47, X11 |
| #148 Architecture page (D4) | none: a docs change; archify's Code Analysis runs once by hand, and its findings become issues |

### Building blocks owning areas

Each building-blocks test ID belongs to exactly one ticket; T0 (#155) comes first and blocks them all. The reference agents (#157–#159) come before the blocks, and each block switches two of them over (ADR 0068). #156 adds no test ID; P1, P2, P5, P6 and the crash suite stay green through it.

| Ticket | Test IDs |
|---|---|
| #157 Coding reference agent (B1) | G6, L3, J1 |
| #158 Recommender reference agent (B2) | L4, J2 |
| #159 Chat reference agent (B3) | L5, J3 |
| #160 Sandbox (F7, arena) | U48, U49, X12, X13, SB1 |
| #161 Workspace (F2) | U50, X14, H4 |
| #162 Compaction (F4, arena) | U51, U52, X15, H1 |
| #163 Large outputs (F5) | U53, H2 |
| #164 Memory (F3, arena) | U54, X16, M1 |
| #165 Guardrails (F6) | U55, U56, O3, H3 |
| #132 Ask the user (F9, arena) | U57, U58, X17, UI1 |

### Adversarial checklist (use when adding tests for any milestone)

For every guarantee, ask how each of these could break it, and add an outer test for every credible answer:

| Adversary | Ask | Existing tests |
|---|---|---|
| A wrong or malicious model output | Can it call a tool it wasn't given, pass bad arguments, or request a hidden host tool? | U14, U9 |
| A crash at the worst moment | What if the process dies mid-step, after an external commit, after events were sent? | X1, X3, X4, X6, X10, X12–X17 |
| A second run or replay | Can anything from one run (approval, ledger entry, memory) leak into another? | X5, U7 |
| A stale or mismatched human decision | Can an approval for other arguments, another run or an expired time authorise this call? | X2, X5, U6 |
| Untrusted content | Can a skill, memory entry, tool result or MCP annotation grant a tool or override a trusted source? | U11, U14, U43, U54, U56 |
| A missing safeguard | What if an extension the agent needs isn't loaded? | U16 |
| Ordering and concurrency | Does any result depend on which parallel step finished first? | U1 (property-based), X0 |
| Something changing mid-run | What if a skill, prompt, model, tool, MCP tool list or config changes while a run is paused? | X5, U12, U36, U44 |
| Runaway spend | Can a loop, a tree of sub-agents or a run killed mid-call spend past the cap? | U40, U41, X10 |
| Watchers that act | Can tracing or eval code change what the agent does, or break a run when it fails? | O1, X8 |
| A dead worker | What if the process running a run dies and nobody restarts it by hand? | X7 |
| A stale executor | What if a process that lost its thread's lock keeps running and writing? | DB8 |
| A leaked secret | Can a credential reach run state, a store, a recording, a trace, an event or the model? | U42, O2, U49, U55, O3 |
| An escape from the sandbox | Can a sandbox command reach the network, a real file or a secret without the ledger and an approval? | U48, U49, U50 |

## 6. Tickets

- **T0 · Test harness** is the first M0 ticket and blocks all others. It delivers: markers and layout, fixtures (section 4), interface stubs (section 3), every M0 test in section 5 marked strict-xfail with the ticket that will satisfy it, and CI.
- **T0 is written by a different agent** from the implementers (Codex), from this plan and the spec. Mi reviews it like spec.
- **Every later milestone starts with its own T0** (`docs/prompts/t0-codex.md`): that milestone's tests from this plan, strict-xfail, before any implementation.
- **Every ticket lists the test IDs it must turn green.**

## 7. Tests scheduled after M0

- **Mutation testing** on `kernel/` and `contract/` after M0 (e.g. `mutmut`), to check the tests actually catch broken logic.
- **New crash scenarios** for each new guarantee (cancellation in M2; the building blocks' are X12–X17).
- **Standing check on the 'own the loop' decision:** re-run `reference/spikes/pydantic_ai_trunk` on major Pydantic AI releases (Temporal and DBOS). It is reference code, not part of CI.
- **M1a:** in the catalogue above (U22, U35–U40, P1, P2, P5, P6, L1).
- **M1b:** in the catalogue above (U41–U44, DB1–DB8, X8, X10, P3, P4, O1's M1b part, O2, L2, CI1), plus R2 and the crash catalogue on Postgres.
- **Developer tools** (after M1b): in the catalogue above (G5, U45–U47, X11). `just resume` (D3, #147) gets its tests in its grilling.
- **Building blocks:** in the catalogue above (U48–U58, X12–X17, SB1, M1, H1–H4, O3, UI1, G6, L3–L5, J1–J3).
- **M2 server:** a client reconnecting with `Last-Event-ID` receives every later event exactly once (S1); a cancel or timeout during tool calls leaves no open call in the transcript (K10); start, approve, cancel, send new input and resume a run over HTTP (S1, S2, K10); cancelling during an irreversible call gives `unknown_outcome`; one tenant never sees another's runs (S3); per-user tokens never appear in the model context (S4); a schedule starts a run (S5); feedback attaches to a run id (E4).
- **M3 features** (F8's per-period budgets, F10, A4, P7): their tests are added to this catalogue in the M3 grilling session, before its T0. The same applies to any Later component when it is scheduled.
- **Eval building blocks** get tests in their milestone:
  - E2 (M1a): U37 and U38. E2 (M3): replay from step k re-runs only steps after k; a production run promoted to an eval case replays in E3.
  - E3 (M3): an eval trial never reaches a real side-effect tool; two trials of one case share no state; pass@k and pass^k computed correctly on a fixed set of outcomes.
  - E5 (M3): code graders on known run records; every score carries the grader and judge versions; a rubric judge's calls appear as effects in the trace.
  - Later: E6 adapters pass the same `Scorer` conformance test; E7 simulated approvers go through C2 like real ones.
- **Operations (M2):** S8 inspector shows the effect tree and unresolved side effects; a fork from step k leaves the original thread unchanged; an edited run's edit appears in the audit trail. S9 deletion of a tenant leaves none of its rows in any store, including memory.
- **A2A (later):** S6 maps `input-required` to our interrupts and a replay sends no duplicate task updates; A6 resumes the same remote task after a crash (crash scenario with a fake A2A server).
- **New runtimes** (DBOS, Temporal, LangSmith Deployment) must pass R1, R2 and the full crash suite before use.
