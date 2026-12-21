# Test plan

**Status:** approved by Mi · **Applies to:** every milestone · **Spec:** `prd.md` (IDs like K3, C2 refer to its section 6)

## 0. Scope

This plan covers the **harness**: kernel, contract extensions, feature extensions, ports and runtime adapters. These tests are deterministic (scripted models, test doubles) and answer one question: *does the harness keep its promises whatever the model says?*

**Agent behaviour is evaluated separately with evals** (cases and scorers in `evals/<agent>/`, run and scored by Pydantic Evals in CI, a sample sent to Braintrust, ADR 0112). This plan tests only the eval building blocks the harness provides (E1–E5): run records, record and replay, the trial runner and scorers.

## 1. Principles

1. **The acceptance tests are written before the code, by a different agent, and they define done.** Implementers make them pass. Implementers never redefine them.
2. **Strict expected-failure.** Every acceptance test starts marked `@pytest.mark.xfail(strict=True, reason="<ticket>")`. A ticket is done when its named tests pass and their markers are removed. Strict means a test that passes while still marked fails the run, so markers can't linger.
3. **Protected tests.** `tests/spec/`, `tests/crash/`, `tests/contract/` and `tests/arch/` are owned by Mi. Agents never delete, skip or weaken them. The usual allowed change is removing an `xfail` marker when the test passes. Mi approved a scoped exception for the kernel move-out (#315–#322). A test may change only the import path of a symbol relocated by this series, with the same assertions, scenario, markers and coverage. Agents add their own tests in `tests/unit/`.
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

Tests import the public interface agreed in each milestone's grilling session: `prd.md` section 7, "Public interface (M0)" (module paths and signatures for effects, `Brain`, `make_agent`, `run_batch`, ports, ledger, approvals, skills, outbox) "Public interface (M1a)" (message parts, model port, prices, structured answers, version stamps, record and replay, cost cap) "Public interface (M1b)" (Postgres stores, fencing, run context and credentials, OpenTelemetry observer, MCP, Ollama) and "Public interface (building blocks)" (the `contained` risk level, questions, sandbox, run files, memory, guardrails, the block extensions and their agent-file keys) and "Public interface (M2)" (the server's routes, `Host.send_input`, `Host.cancel`, `Host.fork`, the inbox, leases, migrations, retention and the new `just` commands) and "Public interface (M3)" (the spend hook and limits, the data block's `sql` and `search_metrics`, embeddings, citations, run records, cases, scorers and the trial runner). F1 adds the browser and HTTP interfaces under "Public interface (F1)". **T0 creates stub modules with those signatures that raise `NotImplementedError`**, so every test imports cleanly and fails for the right reason. Implementers replace the stubs; they don't change the signatures without a spec change.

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
| `fake_oidc` | (M2a) An in-process OIDC issuer with a JWKS endpoint that signs tokens for a given user, tenant, audience and expiry, and can rotate its key | — |
| `api_client` | (M2a) An HTTPX client on the FastAPI app (in process, and against a server subprocess for kills), on both backends, with helpers to read an SSE stream and drop it | — |
| `fake_secret_manager` | (M2a) A `CredentialResolver` backend that serves secrets by path, logs each lookup, and can be told a secret is missing | — |
| `previous_schema` | (M2a) Every store's tables as the last tagged release created them, with sample rows, on SQLite and on a fresh Postgres schema | — |
| `worker_pool` | (M2b) N worker processes on one Postgres database, each with a code version; any can be killed (`os._exit(9)`) at a `CRASH_AT` label; counts claims per run | `crash_runner` |
| `fake_clock` | (M2b) A clock the lease table, the worker and the retention job read, so lease expiry and retention windows are tested without waiting; from M3 the spend windows read it too | — |
| `news_data` | (M3) A small dataset from `scripts/news_data.py` with a given seed and planted cause (or none), written to a temp folder, with its `truth.json` | `scripts/recommender_data.py` (pattern) |
| `spend_store` | (M3) A spend store on SQLite and on a fresh Postgres schema (Harness's `PostgresSpendStore`), parametrised by backend | `tmp_stores` |
| `local_embedder` | (M3) `PydanticAIEmbedder` on the small pinned sentence-transformers model, cached in CI; no key, and no network once cached | — |
| `fake_braintrust` | (M3) An in-process HTTP server standing in for Braintrust's API: records every row it is sent, and can be told to fail | — |
| `cited_answers` | (M3) Fixed `sql` results and answers over them: fully cited, uncited, citing an unknown query, a miscopied number, a rounded percentage, dates and task numbers | — |
| `app_sessions` | (F1) Two authenticated app sessions with controlled tool offers, connect/disconnect, and counters for act executions | — |
| `web_harness` | (F1) Local harness and Next.js processes with a scripted model, a test OIDC issuer and Playwright contexts. L7 uses the live model configuration on the same local harness | — |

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
| U49 | (Building blocks) Sandbox lifecycle on `fake_sandbox`: the run's sandbox name is `sandbox_name(thread_id, run_id)` and stays the same across a pause and resume; a finished run's sandbox is deleted; a sandbox idle for its `ttl_s` is deleted, with 86,400 seconds as the default (#206); no environment variable or file in the sandbox holds a value from `fake_credentials` | F7, K6 | new |
| U50 | (Building blocks) Workspace: the folder is copied into the sandbox at run start; file tools change only the copy; a path outside the copy is refused; `apply_changes` shows the patch in its approval request and, once approved, changes the real files exactly as the patch says; a denial leaves them unchanged; an edited patch needs a new approval; a real file changed since the copy fails the apply as `permanent`, naming the file | F2, C2, C1, inv 7 | new |
| U51 | (Building blocks) Compaction trims: with `clear_tool_results`, `deduplicate_file_reads` and `clamp_oversized_messages` on, the model view the scripted model receives is trimmed while the saved transcript is unchanged; a replay sends the same model views (no divergence); an agent without `compaction:` sends exactly the views it sent before | F4, E2 | new |
| U52 | (Building blocks) Compaction summaries: a run that passes `threshold_tokens`, and one whose model calls `compact`, emit one summary model call each; the next model view holds the summary, the last `keep_tokens` verbatim and every user instruction verbatim; a second summary is built on the first; a replay serves each summary from the recording with `live_calls == 0`; a resume after the summary step reuses it; a failing summary call falls back to clearing old tool results and the run continues; a `ToolLoopState` v2 upgrades through v3 to v4 (#251, which authorizes changing only U52's protected version assertion). Cover both the corrected threshold estimate on new runs and preservation of threshold decisions on in-flight v3 runs | F4, E2, K1, K8 | new |
| U53 | (Building blocks) Large outputs: a tool result over `limit_chars` reaches the model as its head, its tail and a path; `read_output` returns the middle; the file is stored once per effect path, also when the step re-runs; a replay and a resume see the same file and views; `read_output` on another run's path gets `invalid_args`; under the limit nothing changes | F5, E2 | new |
| U54 | (Building blocks) Memory rules: a built-in read sees the memory the run started with, even after a write in the same run, across a pause and resume; a mem0 read is recorded and a replay serves it with no call to mem0; `remember` and `forget` go through the ledger, so a repeated step writes once; `memory_scope` `user`, `tenant` and `agent` keep scopes apart, two tenants never see each other's memory, and a scope whose id is missing fails closed; text recalled from memory that names a tool doesn't grant it. Check that `remember` sends redacted text to built-in and custom providers with agent guardrails off (#261) | F3, C3, C1, K6, inv 10, inv 12 | new |
| U55 | (Building blocks) Redaction, with `secret_sentinels` in a tool result: the model view, AG-UI events and recordings hold the redacted text, never the sentinels; the redact-result stage runs after the tool and before events, whatever order extensions are registered in; an agent without `guardrails:` is unchanged | F6, K7, inv 8 | new |
| U56 | (Building blocks) Injection defence and policy: a tool result with a known injection string reaches the model with a warning (`warn`) or replaced (`replace`); a policy returning `Block` stops a call before any approval is asked; `NeedsApproval` pauses it; with two policies the most restrictive wins in either order | F6, K7, inv 12 | new |
| U57 | (Building blocks) Questions: a decision question and an approval in one batch, and a question from a parallel sub-agent, come out as one pause; `Host.resume` answers them by id in one call; a `Choice` reaches the model as the `ask_user` result; a free-text question takes a `Choice` with text; a malformed question (one option, two recommended, a score for an unnamed quality) gets `invalid_args` naming the rule; an answer after `expires_at` is stale and asked again; answers are saved in the approval store and a replay serves them with no pause | F9, C2, K3, E2 | new |
| U58 | (Building blocks) A2UI: each question and approval in a pause is also written to the outbox as an A2UI message, once per key, across a resume; the message names the question's options, the recommended one and the scores; the text renderer prints options, gains, costs, the recommended and current marks, and the score table in quality order | F9, C5 | new |
| U59 | (M2a) Run API and SSE (#175): with `api_client`, create a thread and start a run; its stream is AG-UI over SSE read from the outbox, each event's `id` its outbox sequence number; a client that drops the stream and reconnects with `Last-Event-ID` gets every later event exactly once, across a pause and the resumed segment; a pause comes out as `Interrupt`s and a `ResumeEntry` answer resumes it; an invalid answer is a 422 and the question stays open | S1, S2, C5 | new |
| U60 | (M2a) Steer and follow-up (#177), on LangGraph with a scripted model: a steer sent during a two-tool batch reaches the model on its next call, after both tools finished, and never earlier; a follow-up sent mid-run reaches the model only when the root agent would have finished, and the run then finishes after it; each message is read once, at a step boundary, also across a pause and a resume; sub-agents never see input; a replay serves the input from the recording with no inbox read; an inbox `take` under a stale fence raises `StaleFence` and marks nothing; input to a thread with no unfinished run raises `NoActiveRun` | K10, C6, E2 | new |
| U61 | (M2a) Cancel and timeouts (#177), with a capped run: a cancel during a model call drops it and charges it as a lost call (the step's basis, ADR 0062), and the run ends `stopped`, error `cancelled`; a cancel during a tool batch lets the tools finish, each ledgered once, and no model call follows; a cancel during an irreversible call leaves its outcome known (the call finished), not `unknown_outcome`; `timeout_s` and a model-call timeout end the run the same way with error `timeout`; no tool call is left open in the transcript; cancelling a paused run ends it and denies its questions as cancelled; `just run --json` reports `reason` `cancelled` or `timeout` | K10, K11, C1, C2 | new |
| U62 | (M2a) Auth (#176), with `fake_oidc`: a valid token's user and tenant reach `ToolContext.run_context` and `RunInfo.context`; an expired token, a wrong issuer or audience, a bad signature and a missing token are each a 401 and start nothing; after the issuer rotates its key, new tokens verify; a per-user API key acts as its user and tenant, is stored only as a hash, and is a 401 once revoked; a request body that names a user or tenant changes nothing; every request writes one audit line (who, tenant, route, thread, run, outcome), approvals included | S3, K6 | new |
| U63 | (M2a) Tenancy (#176), on both backends: with two tenants, every route on the other tenant's thread or run (list, stream, resume, input, cancel, feedback, inspect, fork) is a 404 and changes nothing; every store row a run writes carries its tenant | S3 | new |
| U64 | (M2a) Credentials broker (#103), with `fake_secret_manager`: a tool's `ctx.secret(name)` resolves the run's handle through the configured path template inside its durable step, again after a resume; a missing secret raises `CredentialMissing`; an MCP server's OAuth tokens are stored encrypted per user and tenant (the row holds no plaintext; another tenant's key can't open it) and refreshed through the `mcp` SDK; with `secret_sentinels`, no sentinel appears in checkpoints, recordings, spans, events, audit lines or the model view; each lookup writes an audit line without the value | S4, K6, P3 | new |
| U65 | (M2a) `just resume` (#147), on LangGraph with a scripted model: `--approve <id>` finishes a paused run (exit 0); `--deny <id> --reason` reaches the model as a denial with the reason; `--answer <id> <choice>` answers a question; `--answers` JSON does the same; an id not open in the pause, `--deny` without `--reason`, a choice not offered and `--runtime plain` each exit 64 with nothing applied; a run that pauses again exits 2; the decision is recorded with `decided_by` `shell:<user>` | D3, C2, F9 | new |
| U66 | (M2a) Feedback (#178): a POST of a rating and labels on a run is stored per tenant and listed by GET; another tenant's POST or GET is a 404; with tracing on it reaches a fake Langfuse as a score on the run's trace id; a failing Langfuse leaves the request successful and the feedback stored; feedback changes nothing in the run | E4, S3 | new |
| U67 | (M2b) Version-tagged workers (#56), with `worker_pool` and `fake_clock`: a v2 worker never claims a run stamped v1; v1 workers in drain mode finish their queued and running runs, claim nothing else, then stop; new runs are stamped v2; an answer to a paused v1 run with no v1 worker left is refused with an error naming the fork; `just fork --from <last step>` moves it to v2, where it finishes with a v2 stamp and no repeated model or tool call | S7, S8, K9 | new |
| U68 | (M2b) Triggers (#181): two POSTs with one `Idempotency-Key` (sequential and concurrent) start one run and both return its id; the same key with another body is a 422; keys are scoped by tenant; a webhook with a valid Standard Webhooks signature starts the configured run, a bad signature or stale timestamp is a 401 and starts nothing, and a redelivered `webhook-id` starts nothing new | S5, S3 | new |
| U69 | (M2b) Inspector (#51): `just inspect <thread> --json` and its route give a timeline of each run's steps (effect paths, status, attempts), tool calls (name, arguments hash, ledger status), costs (usage and lost-call charges), approvals and questions (who, when), version stamps and the trace id; every `unknown_outcome` side effect is listed; inspecting changes no row in any store | S8, K11 | new |
| U70 | (M2b) Fork from step k (#51), on PlainHost and LangGraphHost: `just fork <thread> --from k` starts a new thread and run id with the same run context; the root agent's turns up to k (their sub-agents included) are served from the saved steps or recording with no model call and no tool call (`fake_service` counts unchanged); later turns run live, on the current code, with a new version stamp and new ledger keys; the original thread's rows are unchanged; the fork's source is in the audit trail. This is E2's replay from step k: only steps after k re-run | S8, E2 | new |
| U71 | (M2b) Retention (#128), with `fake_clock`: `just retention` deletes, from every store (checkpoints, ledger results, approvals and answers, outbox, pins, attempts, `model_call_marks`, recordings, inbox, feedback comments), the contents of runs that ended more than their tenant's window ago (default 30 days, one tenant overridden), and leaves a retention stub with the ledger keys, cost total and audit lines; a tool call retried with a stubbed key still doesn't run; runs inside their window, paused runs and other tenants' runs are untouched; running it twice changes nothing | S9, C1 | new |
| U72 | (M3) Synthetic news-site data (#217): `scripts/news_data.py` with one seed writes byte-identical files twice; the files hold daily traffic, clicks, sections, devices, regions and marketing sources over the fixed range; the baseline has no drop beyond its noise band; for every cause kind in `CAUSES` the planted dataset drops the target metric from the start date in `truth.json`, only in its slice, and the reference query in `truth.json` isolates it; every other slice's share stays within its noise band; user-level fields hold only fake names, `example.com` addresses and fiction-range numbers | A4, E3 | new |
| U73 | (M3) GA4 slice (#218): the committed slice, or the slice the nightly job fetched, matches its manifest (dataset, date range, columns, row count, sha256); it holds only the public sample's columns; `DuckDBEngine` reads it with the same `sql` tool; the licence note is beside it. With no committed slice, the loader runs on a tiny synthetic file in the GA4 schema | A4 | new |
| U74 | (M3) `sql` (#219), with `DataExtension` over `news_data`: the tool is `read`; a `SELECT` returns `query_id`, `tables`, `at`, `columns`, `rows`, `row_count` and `truncated`; the same SQL (whitespace aside) on the same files gives the same `query_id`, and changing either changes it; `INSERT`, `UPDATE`, `DELETE`, `CREATE`, `DROP`, `COPY`, `ATTACH`, `INSTALL`, `LOAD`, `SET`, `PRAGMA`, `EXPORT`, two statements, a file reader outside the folder and a URL are each `invalid_args` and change nothing; more than `max_rows` rows come back cut with the full `row_count`; a query past `timeout_s` is `permanent`; a replay serves the result with no DuckDB call; the agent file's `data:` key turns the block on and an agent without it is unchanged | A4, K5, E2 | new |
| U75 | (M3) `search_metrics` (#221): MetricFlow YAML (semantic models with entities, dimensions and measures; simple, ratio, derived and cumulative metrics) loads from the agent's `metrics:` folder; a malformed file, and a metric naming an unknown measure, fail the build naming file and field; the tool is `read` and each hit gives `metric:<name>`, label, description, type, measures, the resolved SQL expression, the table and the source file; with `local_embedder` a fixed query ranks a fixed catalogue in a pinned order, and without an embedder keyword match ranks it; a replay serves the hits with no embedding call | A4, P7, E2 | new |
| U76 | (M3) Prompt caching (#222), with `FunctionModel`: every request carries Pydantic AI's `cache` setting by default for a provider that supports caching, none with `cache=False` or for one that doesn't; across a run's turns, also after a pause and resume and with compaction on, the cacheable prefix (tools, system prompt, skills catalogue) is byte-identical; a scripted usage sequence whose cache reads collapse gives one cache-bust warning per collapse, logged and as a `harness.cache_bust` span event; a run with a warning gives the same answer and effects as without | P8, F4, inv 18 | new |
| U77 | (M3) Spend accounting (#223), with `spend_store`, `fake_clock` and a scripted model at a fixed cost per call: each call's `step_cost` is added once to the user's and the tenant's day and month windows, inside the model step; a step re-run after a kill adds its lost-call charge and never the same call twice; windows roll at UTC day and month boundaries; two tenants and two users never share a window; a limit whose scope id the run context lacks fails closed at start; a replay adds nothing; with no limits configured U40 and U41 still pass unchanged | F8, K11, K6 | new |
| U78 | (M3) Spend pause (#223), on LangGraph: with a day limit reached, the run pauses before its next model call with one question naming the window, the spend, the limit and the allowance, with options allow and stop; allow records the allowance once and the call goes ahead, and the next pause comes when it is spent; stop ends the run `stopped`, error `spend limit reached`, and `just run --json` gives `reason` `spend`; at the hard ceiling (2x by default) the run stops with that error and no question, whatever was allowed; a sub-agent's spend question joins the run's one pause beside an approval; the question is stored and answered through `Host.resume` like any other and expires like one; a replay serves the answer with no pause | F8, F9, C2, K3 | new |
| U79 | (M3) Strict citations (#224), with `cited_answers`: a fully cited answer, each number matching its query's result at the precision shown, is accepted and its citations list each query's id, tables and time; an uncited number, a citation to a query the run didn't run, and a number its query doesn't hold each send the problems (number, position, reason) back to the model, and a corrected answer passes; after 2 failed tries the run ends `failed`, error `citations failed`, naming the last problems; `[metric:<name>]` cites a definition `search_metrics` returned; dates, times and numbers from the task are exempt; a replay gives the same verdicts with no live call; `CitationGrader` scores a run record 1.0 when all are cited and match and the share of good numbers otherwise | F10, A3, E5, inv 2 | new |
| U80 | (M3) Run record and export (#225): `Harness.record(run_id)` for a run with a tool call, a sub-agent, an approval and a cited answer holds the input, answer, citations, every effect (arguments, result, attempts, cost), the ledger's outcome, the version stamps, the trace id and the run context's ids; with `guardrails: {redact: true}` and `secret_sentinels` in a tool result, no sentinel is in the record or in what a sink receives; each `RecordSink` receives each finished run once, also after a pause and resume; a sink that raises changes nothing in the run | E1, F6, inv 18 | new |
| U81 | (M3) Scorers (#226): each code grader on fixed run records (exact and numeric tolerance, schema, required and forbidden tools, argument correctness, step and cost budgets, outcome against the ledger) gives a `Score` with value, pass, reason, grader name and version; the rubric judge on a scripted model runs as an agent run, so its calls are effects and spans of its own run, and its `Score` names the judge model and the rubric's hash; `compare` returns a `Preference` with a reason; a grader that raises gives a failed `Score` and the run is unchanged | E5, inv 18 | new |
| U82 | (M3) Trial runner (#227): `run_trials` runs each trial on a fresh thread, stores and data, so two trials share no thread, ledger row, memory or file; `write` and `irreversible` tools are swapped for fakes (`fake_service` counts no real call) and a tool with no fake fails the case at build; `split="dev"` never loads a `held-out` case; pass@k and pass^k match a hand-computed table; a paired comparison gives the mean difference with a 95% interval; an environment whose checksum doesn't match fails its case; `Case.from_recording` replays a recorded run's tool results as the frozen environment; the report is Pydantic Evals' report with our scores as its evaluators' results | E3, E2, E5 | new |
| A1 | Full investigation scenario on the plain runtime: correct answer, one side effect, valid AG-UI stream | K2, K4, A1, C5 | prototype |
| A3 | (M3) The data agent end to end on the plain runtime with a scripted model (#228): on a planted case (a marketing source switched off), it searches the metrics, measures the drop with `sql`, delegates the dimension breakdowns to sub-agents, and answers with the planted cause, every number cited and accepted by the checker; a personal-data sentinel in the data reaches neither the answer, the events nor the recordings; requests carry the `cache` setting; `Harness.record` holds the citations | B4, A4, F10, F6, P8, E1 | new |
| A2 | (M2a) The M2a journey over HTTP only (#179), with `fake_oidc` and a scripted model: start a run, stream it, answer its approval, send a steer that reaches the next model call, resume a paused run, cancel a second run mid-tool-batch; the stream holds every event once, also after a dropped connection | S1–S3, K10 | new |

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
| X18 (M2a) | Right after a steer was saved in the inbox, before the step boundary read it; again right after the read step's result was saved; and right after a cancel was saved, during a tool call | The steer reaches the model exactly once in each case; after the cancel the resumed run settles the killed tool call as C1 does (the same key again if the tool is idempotent, otherwise `unknown_outcome`), calls no model, and stops at that boundary with error `cancelled`; no model call ran twice | K10, C1, C6 |
| X19 (M2b) | A v1 worker draining its runs is killed mid-run while a v1 and a v2 worker are idle | Only the v1 worker takes the run, after the lease expires; the v2 worker never claims it, before or after; the run finishes with the uninterrupted answer | S7 |
| X7 (M2b) | With `worker_pool` on Postgres: kill the worker holding a run mid-run (during a tool batch and, in a second case, during a contained sandbox command) while a second worker is idle | The second worker claims the run once the lease expires, with a higher fencing number, and finishes it; same result as X0; nothing finished re-runs; every write the first worker's fence attempts after the takeover raises `StaleFence`; no thread is ever held by two workers; the sandbox is reattached by name, or rebuilt from its saved commands when gone (option D); spans from both workers share one trace id | S7, C6, F7, R1 |
| X20 (M3) | A run with a day spend limit, killed (a) right after the spend store added a model call's cost, before the step's result was saved; (b) while the spend question waits; (c) right after the allowance was saved, before the run continued | (a) the window holds that call once, plus its lost-call charge after the re-run; (b) and (c) the question is asked once and the allowance applied once; the run finishes with the uninterrupted answer; `just formal`'s spend property reports no expected break | F8, K11, F9 |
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
| RR1 | Run record (spec E1): schema round-trips; outcome equals the ledger's committed side effects; version stamp present; citations present; `RunRecord`'s JSON Schema equals the pinned `contract/records.schema.json`, so a change to the public contract fails until its schema version and pin move | `contract/records.py`, `Harness.record` | M3 |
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
| DB9 | Migrations: on a fresh database every store migrates to the latest version; on `previous_schema` it migrates to the same tables with every row kept; running again changes nothing; two processes starting at once apply each change once; `harness_migrations` records each version | SQLite and Postgres, every store | M2a |
| DB10 | Pooled stores: with one shared `psycopg_pool` pool, DB1–DB8 pass; a store given a pool opens no connection of its own; no connection goes back to the pool holding a session lock or an open transaction; closing the pool closes every connection | Postgres stores, `PostgresThreadLock`, the LangGraph host's checkpointer | M2a |
| SM1 | Secret managers: each resolver returns fixed secrets by handle and name through its path template and raises `CredentialMissing` for an absent one; each backend is skipped while its credentials are unset | Google Secret Manager, AWS Secrets Manager and Doppler resolvers | M2a |
| DB11 | Leases: N workers claiming at once never take the same run; a renewed lease isn't taken; an expired lease is taken with a higher fencing number, after which the old holder's `renew` and every write under its fence raise `StaleFence`; a paused run holds no lease and an answer queues it again; a worker claims only runs of its code version | `PostgresLeaseStore`, `Worker` | M2b |
| DQ1 | DuckDB engine: fixed Parquet and CSV files give pinned results for a fixed set of queries (dates, decimals, nulls, joins); the read-only refusals hold through DuckDB's own settings with the parser check bypassed; a DuckDB bump that changes a result fails | `ports/duckdb.py` | M3 |
| EM1 | Embeddings: with `local_embedder`, fixed texts give vectors of the pinned dimension, the same on two calls; a fixed query ranks fixed texts in a pinned order; an unknown model is a clear error | `ports/model.py` `PydanticAIEmbedder` | M3 |
| MF1 | MetricFlow format: the dbt docs' example semantic model and metrics (fixtures, with attribution) load into `MetricDefinition`s; each of the data agent's metric files validates against `dbt-semantic-interfaces`' JSON schema | `features/data.py` `load_metrics` | M3 |
| H5 | Harness cache-bust check: fixed usage sequences (stable, collapse, TTL expiry, compaction, unreported) give pinned verdicts | `ports/harness.py` `cache_bust_check` | M3 |
| BT1 | Braintrust export, against `fake_braintrust`: a record with scores becomes one row of the pinned shape (input, output, expected, scores, metadata with the version stamp and the Langfuse trace URL); `sample` sends only the sampled rows; a failing endpoint is logged and never raises | `ports/braintrust.py` | M3 |
| PE1 | Pydantic Evals adapter: a fixed dataset of three cases with fixed outputs and our graders gives a pinned report (case names, scores, assertions); a Pydantic Evals bump that changes it fails | `ports/evals.py` | M3 |
| WH1 | Webhooks: `verify_webhook` accepts the Standard Webhooks library's valid test vectors and refuses its invalid ones (bad signature, stale timestamp, missing header) | `ports/webhooks.py` | M2b |

### Architecture: `tests/arch/`

| ID | Rule | Spec |
|---|---|---|
| G1 | `kernel/` and `contract/` import no agent framework | invariant 1 |
| G2 | Outside `tests/` and `server/`, each third-party library other than pydantic is imported in exactly one module | invariant 1 |
| G3 | Nothing imports `reference/` | AGENTS.md |
| G4 | Only `runtimes/langgraph.py` calls LangGraph `invoke`/`stream` (sync or async), and every call passes `durability="sync"` | R1 |
| G5 | (Developer tools, #145) Layer rule: `lint-imports`, as `just check` runs it, passes on the tree; the contract in `pyproject.toml` covers exactly `kernel`, `contract`, `features`, `ports`, `runtimes` and `agents`, in the order `kernel` ← `contract` ← {`features`, `ports`} ← `runtimes` ← `agents` with `features` and `ports` independent; on a temporary copy of the tree, a module under `ports/` that imports `agents`, or one under `features/` that imports `ports`, makes it fail | D1, inv 1 |
| G6 | (Building blocks) Each `examples/<agent>/` folder of a reference agent holds only markdown agent files, `@tool` modules and data; a tool module imports `agents.tools`, the standard library and the libraries its tools call, never `kernel`, `contract`, `features`, `ports` or `runtimes` | B1–B3, ADR 0068 |
| G7 | (M3) `evals/data_agent/` holds at least 20 cases, each with a task, an expected cause and labels, tags and a frozen environment (a generator seed and cause whose checksum matches, or a recorded run); between 20% and 30% are tagged `held-out`; its scorers sit beside them; no case or fixture holds company data (only `example.com` addresses and the GA4 public sample) | E3, ADR 0111, ADR 0112 |

### Live: `tests/live/` (from M1a; nightly in CI from M1b)

| ID | Test |
|---|---|
| L1 | One real call per configured provider through `PydanticAIModel`: text, a tool call, `Usage` with a cost, and a thinking round trip (the signed thinking part sent back on the next call is accepted). Providers: Claude on Vertex AI (Google Application Default Credentials, no key file), and Gemini, Claude and GPT on API keys, each skipped while its key is unset (ADR 0064): `just live` on Mi's machine, and nightly in CI from M1b (CI1). The same run then replays from its recording with zero live calls (M1a done) |
| L2 | (M1b) Ollama, built by config only (#54): through `PydanticAIModel("ollama:<model>")` against a local Ollama with a small, pinned tool-calling model: text, a tool call, `Usage` with tokens and `cost_usd` `None`; the run replays from its recording with zero live calls |
| L3 | (Building blocks) The coding reference agent on a real model makes a toy project's failing test pass, in a fresh copy; skipped while no provider key is set |
| L4 | (Building blocks) The recommender reference agent on a real model recommends only real items new to a fixed user, and answers one fixed question about the synthetic data correctly; skipped while no provider key is set |
| L5 | (Building blocks) The chat reference agent on a real model uses a fact from turn 1 correctly in turn 3 of one thread; skipped while no provider key is set |
| L6 | (M3, #229) The data agent on a real model finds the planted cause in one fixed synthetic case, and answers one fixed question on the GA4 slice, with every number cited and accepted by the checker; skipped while no provider key is set |

### Verify journeys (building blocks, M2)

Each reference agent gets a journey in the verify-agent-harness skill, driven with a scripted model in fresh processes, with a kill and resume. Each block ticket extends the journeys of the agents it switches over.

| ID | Journey |
|---|---|
| J1 | `coding`: the coding reference agent fixes its toy project |
| J2 | `recommender`: the recommender reference agent recommends for a fixed user and answers a data question |
| J3 | `chat`: three turns on one thread, with a kill between turns |
| J4 | (M2a, #179) `server`: a real server process, driven over HTTP: start, stream, approve, steer, cancel and resume, with the server killed and restarted between steps |
| J5 | (M2b, #53) `workers`: two worker processes on Postgres; one is killed mid-run and the other finishes the run |
| J6 | (M3, #229) `data_agent`: the data agent in fresh processes on LangGraph with a scripted model: investigates a planted drop under a day spend limit, pauses at the limit, is answered with `just resume --answer <id> allow`, is killed and resumed mid-investigation, and finishes with a cited answer |

### CI checks (M1b, M3)

The core install job installs the Agent Harness wheel in a fresh Python 3.14 virtual environment with no extras, runs the scripted counter through the installed CLI from outside the checkout, and runs the core unit tests against that wheel.

| ID | Check |
|---|---|
| CI1 | `.github/workflows/nightly.yml` runs `just live` every night and on manual dispatch: each provider's live checks run when its key is a repository secret (L2 on Ollama in Docker with Gemini), skipping the rest, and Vertex runs once its Workload Identity Federation variables exist, with no key file. Done when one run is green on a key (#55, ADR 0064) |
| CI2 | (M3, #229) `.github/workflows/evals.yml`: on PRs that change `examples/data_agent/`, `evals/`, `features/data.py`, `features/citations.py` or the eval code, `just evals --split dev --trials 1` runs the development cases on a provider key (skipped with a note while it is unset, as CI1) and reports without blocking; nightly and on dispatch, `just evals --split all --trials 3 --braintrust` runs every case, held-out included, and sends the run to Braintrust with Langfuse trace links. Done when one nightly run is green and visible in Braintrust (ADR 0112) |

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

### M2a owning areas

Each M2a test ID belongs to exactly one ticket; T0 (#174) comes first and blocks them all (ADR 0081).

| Ticket | Test IDs |
|---|---|
| #110 One shared Postgres pool | DB10 |
| #92 Migrations | DB9 |
| #175 Run API and SSE (S1, S2) | U59 |
| #176 Auth and tenancy (S3) | U62, U63 |
| #177 Mid-run input, cancel, timeouts (K10, arena) | U60, U61, X18 |
| #103 Credentials broker (S4) | U64, SM1 |
| #147 `just resume` (D3) | U65 |
| #178 Feedback (E4) | U66 |
| #179 The M2a journey | A2, J4 |

### M2b owning areas

Each M2b test ID belongs to exactly one ticket; T0 (#180) comes first and blocks them all.

| Ticket | Test IDs |
|---|---|
| #53 Workers and recovery: leases with fencing takeover (S7, arena) | DB11, X7, J5 |
| #56 Version-tagged workers (arena) | U67, X19 |
| #181 Triggers (S5) | U68, WH1 |
| #51 Inspector and fork from step k (S8, E2, arena) | U69, U70 |
| #128 Retention (S9) | U71 |

### M3 owning areas

Each M3 test ID belongs to exactly one ticket; T0 (#216) comes first and blocks them all. #223 also waits for #132 (questions), and #225 and #228 for #165 (redaction).

| Ticket | Test IDs |
|---|---|
| #217 Synthetic news-site data | U72 |
| #218 GA4 public sample slice | U73 |
| #219 DuckDB `sql` tool (A4) | U74, DQ1 |
| #220 Embeddings (P7) | EM1 |
| #221 Metric definitions, `search_metrics` (A4) | U75, MF1 |
| #222 Prompt caching (P8) | U76, H5 |
| #223 Spend limits (F8, arena) | U77, U78, X20; a `just formal` spend property |
| #224 Strict citations (F10, arena) | U79 |
| #225 Run record and Braintrust export (E1) | RR1, U80, BT1 |
| #226 Scorers (E5) | U81 |
| #227 Trial runner on Pydantic Evals (E3) | U82, PE1 |
| #228 Data agent v1 (B4) | A3 |
| #229 Eval suite, journey and GA4 demo | G7, J6, L6, CI2 |

### Owner decision follow-ups (19 Dec)

The linked issues own the follow-up coverage.

| Issue | Acceptance coverage |
|---|---|
| #200 | S1 and `Host.start`: start fresh on an existing thread and verify the prior run remains in history. Omit the option and verify normal continuation. |
| #230 | F8 and S3: exercise tenant-scope allowance answers with a tenant admin and with a non-admin. Only the admin's answer applies an allowance. |
| #256 | S2: send each A2UI action to the existing resume route and verify the same validation as other resume inputs, including refusals for a wrong caller or a run that is no longer paused. |
| #262 | S1 and F3: verify authenticated deletion of the caller's live memory, isolation across tenants and users, and retention of pins, run records and replay receipts under S9. |

### Pre-deploy decision follow-ups (20 Dec)

The linked issues own the follow-up coverage.

| Issue | Acceptance coverage |
|---|---|
| [#234](https://github.com/mlu-ai-lab/agent-harness/issues/234) | S1, S5 and S7: hold a run in the queue and verify the start reply, a repeated start with the same key, listing and stream attachment before any outbox event. |
| [#235](https://github.com/mlu-ai-lab/agent-harness/issues/235) | S7, Postgres crash case: drop the worker's database connection mid-step. Verify recovery when the retry is due and a visible failed status at the attempt cap. |
| [#194](https://github.com/mlu-ai-lab/agent-harness/issues/194) | S1, S7 and K2: restart after a saved error and verify the failed status. Exercise answer-only HTTP resume and the recovery paths for leased and unleased runs. |
| [#123](https://github.com/mlu-ai-lab/agent-harness/issues/123) | C1 and C6: verify that irreversible calls receive the ledger key and that repeat delivery with the same key is deduplicated by a service that supports it. |
| [#172](https://github.com/mlu-ai-lab/agent-harness/issues/172) | K11 and P1: verify that the provider request and lost-call ceiling use the same output limit for a model default and an agent override. |
| [#239](https://github.com/mlu-ai-lab/agent-harness/issues/239) | S4: start a flow on one server process and complete it on another. Verify caller isolation and cleanup of abandoned flows. |
| [#374](https://github.com/mlu-ai-lab/agent-harness/issues/374) | Run the security review and its targeted tests on the final pre-deploy code. Track findings and the release gate in the issue. |
| [#387](https://github.com/mlu-ai-lab/agent-harness/issues/387) | P3, C1 and C2: an unreviewed externally mutating MCP tool pauses before a call. A configured safe tool can run without approval unless it explicitly requires it. An untrusted read hint cannot exempt a tool. |
| [#391](https://github.com/mlu-ai-lab/agent-harness/issues/391) | S3 and K6: direct starts on an HTTP-owned thread reject a missing or different tenant before writing or calling a port. The owning tenant's context can start the run. |
| [#386](https://github.com/mlu-ai-lab/agent-harness/issues/386) | E1, E2 and P4: recognized secrets in the task, model response and effect arguments are absent from the saved recording. Replay serves the stripped copy without live calls. Trace content stays off by default. |
| [#390](https://github.com/mlu-ai-lab/agent-harness/issues/390) | S9 and S3: authenticated tenant callers receive generic success. A configured operator receives the count with existing scheduler authentication. A matching user ID in another tenant grants no operator access. |

### F1 front-end plumbing

T0 ([#400](https://github.com/mlu-ai-lab/agent-harness/issues/400)) authors the cases below using the public configuration, HTTP, event and browser interfaces. The owning tickets turn them green. Use strict pytest xfail for pytest cases. Browser cases also require strict expected-failure semantics: an unexpected success fails the job. Apply the expectation to unimplemented assertions rather than process startup, fixture setup or missing infrastructure. Drive timeout deterministically with the existing clock fixture. Run the F22 durability case on SQLite and Postgres.

| ID | Layer | Assertion | Spec | Owner |
|---|---|---|---|---|
| U83 | Spec | Only compatible AG-UI frontend tool offers named in the agent’s client_tools are visible to the model. Check omission, undeclared names, invalid schemas and collisions with server tools. | F22 | [#412](https://github.com/mlu-ai-lab/agent-harness/issues/412) |
| U84 | Spec | A call leaves an unanswered frontend tool call on the AG-UI segment and the harness run durably paused. An authenticated eligible app’s tool message resumes the same harness run with one recorded result. Invalid, foreign, stale and duplicate replies cannot change it. Race two valid replies and verify the first committed answer wins. | F22 | [#412](https://github.com/mlu-ai-lab/agent-harness/issues/412) |
| U85 | Spec | With an injected clock, no eligible reply by the deadline resumes the model with app unavailable without an open SSE connection. Check the ten-minute default, a configured override and a reply racing expiry. | F22 | [#412](https://github.com/mlu-ai-lab/agent-harness/issues/412) |
| U86 | Spec | Act proceeds by default. When agent policy requires approval, approve authorises the exact call and deny never dispatches it. Two eligible sessions see at most one execution authorisation for a mutating act. | F22 | [#412](https://github.com/mlu-ai-lab/agent-harness/issues/412) |
| X21 | Crash | Kill and restart the serving worker during a client-tool wait and after an act may have executed. The wait, deadline, winner and replay result are durable. Recovery does not authorise a second execution of the same act. | F22 | [#412](https://github.com/mlu-ai-lab/agent-harness/issues/412) |
| UI2 | Conformance | The pinned AG-UI adapter reads standard frontend tool offers and tool messages and emits valid tool-call events with stable wire call IDs and valid pending-call completion. | F22 | [#412](https://github.com/mlu-ai-lab/agent-harness/issues/412) |
| U87 | Spec | Sign in through the configured OIDC provider (Google by default), then forward a harness request as the matching caller. Use a fake issuer in CI. Missing, invalid and expired sessions are refused. | W1 | [#410](https://github.com/mlu-ai-lab/agent-harness/issues/410) |
| U88 | Spec | Local development can use a server-configured API key. Production refuses development key mode. The browser receives neither harness credentials nor provider tokens, and cannot override the forwarded identity. | W1 | [#410](https://github.com/mlu-ai-lab/agent-harness/issues/410) |
| U89 | Spec | Send chat input through the authenticated server layer and render AG-UI text incrementally. Drop and reconnect with the last outbox cursor through a pause and resume. Text is neither duplicated nor lost and the terminal status is correct. | W2 | [#410](https://github.com/mlu-ai-lab/agent-harness/issues/410) |
| U90 | Spec | Render a streamed question and approval as cards and round-trip answer, approve and deny through the existing resume route. Invalid or stale actions leave the correct server state. Replayed events do not duplicate cards. | W3 | [#411](https://github.com/mlu-ai-lab/agent-harness/issues/411) |
| U91 | Spec | Offer snapshot, act and query and drive a supported UI SDK component through all three. Click, type and choose are limited to supported components and invalid or stale targets return structured failures. | W4 | [#412](https://github.com/mlu-ai-lab/agent-harness/issues/412) |
| U92 | Spec | Two web sessions watch a pending act. Only the session authorised to execute it mutates the component. Closing a tab mid-action permits another eligible session to answer when safe or the run continues after timeout without repeating an uncertain act. | W4 | [#412](https://github.com/mlu-ai-lab/agent-harness/issues/412) |
| U93 | Spec | List a selected thread’s runs and status using the existing authenticated run list. A finished run remains visible after reload. Other tenants’ runs are inaccessible. | W5 | [#413](https://github.com/mlu-ai-lab/agent-harness/issues/413) |
| U94 | Spec | The production-configured web app returns its restrictive CSP and the policy permits the intended sign-in and app flows. | W6 | [#414](https://github.com/mlu-ai-lab/agent-harness/issues/414) |
| U95 | Spec | Protected pages, proxy routes and mutations fail closed across missing/invalid sessions, wrong tenants and cross-origin requests. Auth and proxy responses keep credentials server-side. | W6 | [#414](https://github.com/mlu-ai-lab/agent-harness/issues/414) |
| J7 | Browser | Sign in, see streamed chat, approve a card action, watch a UI SDK component change, close the browser tab during a later client action, see the run continue correctly and find it in history. Run against the local harness with a scripted model. | W7 | [#414](https://github.com/mlu-ai-lab/agent-harness/issues/414) |
| L7 | Live browser | Run the browser journey nightly with one real model, on an appropriately configured CI runner using server-side credentials. Record an actual passing live execution for F1 completion. | W7 | [#414](https://github.com/mlu-ai-lab/agent-harness/issues/414) |
| CI3 | CI | The scripted Playwright journey runs and gates pull requests. A nightly schedule runs the live browser journey, reports its outcome and surfaces missing credentials without counting that as a live pass. | W7 | [#414](https://github.com/mlu-ai-lab/agent-harness/issues/414) |

### M4 experiment agent

T0 ([#422](https://github.com/mlu-ai-lab/agent-harness/issues/422)) writes the cases in these three tables against stubs first. Each starts strict-xfail with its owning ticket as the reason. Assert through the server or the public add-on contract. The same dataset contract runs for both dataset add-ons, with the cases split by the ticket that can turn them green.

#### Seam 1 · Campaign through the server

Use the public start, stream, resume and history interfaces with a scripted model and a fake job runner that can finish on command, fail or stay silent. Follow F1’s pause and crash cases. Observe launches at the fake runner and assess the campaign through the model inputs, server output and owner-visible actions. Mark M4-S2 as crash and keep the fake runner outside the server process that is killed. Drive the deadline with a controlled clock.

| ID | Assertion | Spec | Owner |
|---|---|---|---|
| M4-S1 | Submit a baseline training config. While the runner withholds completion, the run is paused and makes no further model call. Complete the job and see that same run resume with its validation score. | M4.1 | [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423) |
| M4-S2 | On SQLite and Postgres, kill the server with a job outstanding after the run has paused. Restart it and deliver the job’s result. The same run finishes with the result and the runner sees a single launch. | M4.1 | [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423) |
| M4-S3 | Record experiments and query the journal through its tools. Verify each record’s campaign, dataset, hypothesis, config, validation metrics, verdict, applicable reason and cost, and verify exact answers for the best validation NDCG so far and whether a config has been tried. | M4.2 | [#424](https://github.com/mlu-ai-lab/agent-harness/issues/424) |
| M4-S4 | End a campaign with a chosen config. Observe one final scoring call through the dataset boundary and one final score in the owner’s report, alongside the best config, validation score, gain over baseline, cost and steps. Reconnect to the run stream using its cursor and confirm scoring did not run again. | M4.2 | [#424](https://github.com/mlu-ai-lab/agent-harness/issues/424) |
| M4-S5 | Present the proposed plan and job budget through the existing approval-card interface. The runner sees zero launches until the owner approves. Approval starts the executor on the approved config and budget. | M4.3 | [#425](https://github.com/mlu-ai-lab/agent-harness/issues/425) |
| M4-S6 | Reject the plan with a note through the server. The planner presents a revised plan in response to the note and the runner still sees zero launches. | M4.3 | [#425](https://github.com/mlu-ai-lab/agent-harness/issues/425) |
| M4-S7 | Use known job-minute costs and propose a launch that exceeds the approved balance. Verify job spend is counted, the proposed launch never reaches the runner before a budget increase, and the owner receives a durable question. Model usage still counts against the kernel cost cap, independently of job cost. | M4.3 | [#425](https://github.com/mlu-ai-lab/agent-harness/issues/425) |
| M4-S8 | Observe the critic challenge the planner’s hypotheses before the approval request. Give the planner known journal results, runbook guidance, memory lessons and dataset research notes through its public inputs, and verify they are available to the scripted planning turn. | M4.3 | [#425](https://github.com/mlu-ai-lab/agent-harness/issues/425) |
| M4-S9 | Run an approved campaign through validation, combination and exploitation. Observe multiple validation launches before releasing any completion, then release results and verify the run continues with the corresponding results. The later phases use the best validated candidates and stop within budget. Find the campaign runs through the existing history interface. | M4.4 | [#426](https://github.com/mlu-ai-lab/agent-harness/issues/426) |
| M4-S10 | Inject an infrastructure error, an out-of-memory failure and an exploding loss. The executor retries the infrastructure failure once and drops the other jobs. Each retry or drop appears in the journal with its reason. | M4.4 | [#426](https://github.com/mlu-ai-lab/agent-harness/issues/426) |
| M4-S11 | Leave a job unreported and advance the controlled clock past the configured deadline. The run resumes with `job did not report`. | M4.4 | [#426](https://github.com/mlu-ai-lab/agent-harness/issues/426) |
| M4-S12 | Enable ask-on-every-failure and inject a routine failure. The executor asks the owner before retrying or dropping the job. | M4.4 | [#426](https://github.com/mlu-ai-lab/agent-harness/issues/426) |
| M4-S13 | Script a request to change the approved plan. The executor asks the owner before acting on the change. Attempts to edit training code or select a feature off the menu produce no launch for those inputs. | M4.4 | [#426](https://github.com/mlu-ai-lab/agent-harness/issues/426) |
| M4-S14 | Run the same scripted campaign with the MIND-small dataset add-on selected and the agent code unchanged. Observe completion and a final report for the new dataset. | M4.5 | [#427](https://github.com/mlu-ai-lab/agent-harness/issues/427) |
| M4-S15 | Start through the server using the existing customisation settings. Verify that overriding the job deadline, ask-on-every-failure and default job budget there controls the observed wait, routine-failure pause and proposed budget. | M4.6 | [#428](https://github.com/mlu-ai-lab/agent-harness/issues/428) |
| M4-S16 | Exercise the MovieLens campaign used by the nightly path with the scripted model and fake runner, and verify that the reporting path records gain over the published baseline, cost and steps. | M4.6 | [#428](https://github.com/mlu-ai-lab/agent-harness/issues/428) |

#### Seam 2 · Job-runner contract

Run the cases against the local sandbox runner. Later runners must pass the same contract. Use controlled training outcomes so that a hang or cancellation does not require waiting for a real long-running job.

| ID | Assertion | Spec | Owner |
|---|---|---|---|
| M4-J1 | Launch a config and receive a job ID whose status can be queried. | M4.1 | [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423) |
| M4-J2 | Complete a job. Its ID reports completion and retrieves validation metrics, logs and cost. | M4.1 | [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423) |
| M4-J3 | Fail a job. Its ID reports failure with failure information available to the caller. | M4.1 | [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423) |
| M4-J4 | Withhold job completion. Status is still queryable and the runner reports no completion or validation result. | M4.1 | [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423) |
| M4-J5 | Cancel an outstanding job by ID. Its status reflects cancellation and it yields no successful result. | M4.1 | [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423) |

#### Seam 3 · Dataset contract

Use public dataset files downloaded at test time. The contract covers both the agent-facing training boundary and the harness-only final scoring boundary. Full coverage for MovieLens is delivered across #423 and #424. The swap ticket runs that same coverage against MIND-small.

| ID | Assertion | Spec | Owner |
|---|---|---|---|
| M4-D1 | On MovieLens, discover the feature menu and baseline config through the dataset contract. Train the baseline through the public entry point and receive validation NDCG@k as the only agent-facing score. | M4.1 | [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423) |
| M4-D2 | On MovieLens, exercise the agent’s available tool paths and attempts to request held-out data or scoring. Verify no tool exposes test-split rows, artifacts or metrics. The harness-only scorer scores the chosen config once at campaign end. | M4.2 | [#424](https://github.com/mlu-ai-lab/agent-harness/issues/424) |
| M4-D3 | Repeat the M4-D1 and M4-D2 contract cases against MIND-small with the same assertions. | M4.5 | [#427](https://github.com/mlu-ai-lab/agent-harness/issues/427) |

[#428](https://github.com/mlu-ai-lab/agent-harness/issues/428) also verifies the actual nightly real-model MovieLens run and its recorded gain over the published baseline, cost and steps outside the PR merge gate. It documents the three settings and their defaults on the experiment-agent page, which the existing strict docs build checks.

### F2 Mac and iPhone shells

[T0 (#436)](https://github.com/mlu-ai-lab/agent-harness/issues/436) writes the acceptance cases first against stub interfaces, with strict expected failures or the expected Swift UI test skips specified in that ticket. Each case has one implementation owner. Assert what callers and the owner can observe at the three seams described in the [F2 spec](https://github.com/mlu-ai-lab/agent-harness/issues/435).

#### Seam 1 · Server with the Tailscale sign-in add-on

| ID | Assertion | Spec | Owner |
|---|---|---|---|
| F2-S1 | Open the web app through trusted Tailscale Serve on loopback. It opens without a sign-in screen and the server signs in the mapped harness user and tenant. | F2.1 | [#437](https://github.com/mlu-ai-lab/agent-harness/issues/437) |
| F2-S2 | Present the same identity headers outside the trusted Serve path, including a loopback request without the Serve marker. The server refuses those headers. | F2.1 | [#437](https://github.com/mlu-ai-lab/agent-harness/issues/437) |
| F2-S3 | Select Google with the existing sign-in setting and verify that its sign-in flow still authenticates the caller. Use the F1 fake issuer in CI. | F2.1 | [#437](https://github.com/mlu-ai-lab/agent-harness/issues/437) |
| F2-S4 | As a mapped Tailscale user, call the run API. The response is scoped to the mapped user and tenant. | F2.1 | [#437](https://github.com/mlu-ai-lab/agent-harness/issues/437) |

#### Seam 2 · Notification add-on contract

Use a fake sender and observe its sends across process restarts. Drive the add-on through run events and authenticated registration through the server.

| ID | Assertion | Spec | Owner |
|---|---|---|---|
| F2-N1 | With notifications enabled, a pause for approval, a pause for an answer, a finish and a failure each send exactly one notification for the corresponding run. | F2.5 | [#441](https://github.com/mlu-ai-lab/agent-harness/issues/441) |
| F2-N2 | For each event in F2-N1, interrupt delivery with a crash and restart and verify recovery sends each pending notification once and leaves already sent notifications at one send. | F2.5 | [#441](https://github.com/mlu-ai-lab/agent-harness/issues/441) |
| F2-N3 | Switch each notification type off in settings and verify the corresponding event produces no send while enabled types still send. | F2.5 | [#441](https://github.com/mlu-ai-lab/agent-harness/issues/441) |
| F2-N4 | Register a device token through the server. An authenticated request registers it and an unauthenticated request is refused. | F2.5 | [#441](https://github.com/mlu-ai-lab/agent-harness/issues/441) |

#### Seam 3 · Swift app UI on a macOS runner

Build both targets and use Apple's UI tests against the F1 local launcher. Run the iPhone cases in the iOS simulator.

| ID | Assertion | Spec | Owner |
|---|---|---|---|
| F2-UI1 | On macOS, set the server address, open the hosted app, chat and approve a card. With the server down, the shell shows its unreachable-server screen. | F2.3 | [#439](https://github.com/mlu-ai-lab/agent-harness/issues/439) |
| F2-UI2 | In the iOS simulator, set the server address, open the hosted app, chat and approve a card. With the server down, the shell shows its unreachable-server screen. | F2.4 | [#440](https://github.com/mlu-ai-lab/agent-harness/issues/440) |
| F2-UI3 | Tap a simulated notification and verify that the shell opens the run named by the notification. | F2.5 | [#441](https://github.com/mlu-ai-lab/agent-harness/issues/441) |

#### Deployment and device checks

| ID | Assertion | Spec | Owner |
|---|---|---|---|
| F2-D1 | On a clean macOS runner with stand-ins for Tailscale and Doppler, run the install and uninstall commands and verify that services start and are removed. | F2.2 | [#438](https://github.com/mlu-ai-lab/agent-harness/issues/438) |

The owner or a bot runs the [#438 Mac mini check](https://github.com/mlu-ai-lab/agent-harness/issues/438) to verify the services are up after reboot and the web app is reachable on the tailnet and unreachable off it. After Apple enrolment, the owner checks real push on the iPhone and records the result on [#441](https://github.com/mlu-ai-lab/agent-harness/issues/441).

### R1 Ready for real data

[T0 (#461)](https://github.com/mlu-ai-lab/agent-harness/issues/461) writes the cases below against stub interfaces first. Each starts strict-xfail with its single implementation owner as the reason. Use synthetic readers only, a scripted model and stand-ins for external services. Assert what callers and add-ons can observe through the three seams in the [R1 spec](https://github.com/mlu-ai-lab/agent-harness/issues/460).

For the [#479](https://github.com/mlu-ai-lab/agent-harness/issues/479) follow-up, use a controlled clock and an asynchronous trace stand-in. The new cases exercise pending receipts and rechecks through the same three seams.

#### Seam 1 · Real-data run through the server

Drive the public server and settings interfaces. Inspect what the scripted model, test destinations, and the public read and export paths receive. Use the existing redaction and retention cases as prior art and a controlled clock for retention.

| ID | Assertion | Spec | Owner |
|---|---|---|---|
| R1-S1 | Read the deployment's default settings and verify real-data mode is off. Enable it through the existing customisation dials and run against listed destinations successfully. | R1.1 | [#462](https://github.com/mlu-ai-lab/agent-harness/issues/462) |
| R1-S2 | In real-data mode, exercise unlisted model, trace, storage and other outbound destinations. Each attempt is refused with a clear error and an audit entry, and the unlisted destination receives no call. | R1.1 | [#462](https://github.com/mlu-ai-lab/agent-harness/issues/462) |
| R1-S3 | Return declared personal fields from a synthetic source. Verify that the scripted model, step log, recordings, memory, traces and audit see stand-in codes wherever they carry those identifiers, and never see the raw values. Repeat with the same reader in another run and verify the same code. | R1.2 | [#463](https://github.com/mlu-ai-lab/agent-harness/issues/463) |
| R1-S4 | Have the model send a stand-in code to a tool. Verify its adapter resolves it for the call to its own source and no other source receives the resolved value. Supply the key through a stand-in deployment secret store. | R1.2 | [#463](https://github.com/mlu-ai-lab/agent-harness/issues/463) |
| R1-S5 | Supply an undeclared synthetic email. Verify the safety net masks it before storage, trace export or delivery to the model, and the audit warning omits the raw email. | R1.2 | [#463](https://github.com/mlu-ai-lab/agent-harness/issues/463) |
| R1-S6 | Enable real-data mode with a tool missing its personal field declaration, then with a source missing its declaration. The deployment refuses each configuration. | R1.2 | [#463](https://github.com/mlu-ai-lab/agent-harness/issues/463) |
| R1-S7 | With Mac mini sign-in and with an OIDC stand-in for IAP, map authenticated users to runner and admin. Runners start runs and see their own results, and are refused access to another runner's results and admin actions. Admins can see all runs and change settings. | R1.3 | [#464](https://github.com/mlu-ai-lab/agent-harness/issues/464) |
| R1-S8 | Run automation using the deployment's service identity and verify the authenticated operation succeeds without a shared key. | R1.3 | [#464](https://github.com/mlu-ai-lab/agent-harness/issues/464) |
| R1-S9 | As an admin, erase a synthetic reader by identifier through the server route and through the command, using fresh fixtures for each. Verify that memory, run records, recordings, sessions and traces no longer hold that reader's data. The receipt lists what each store removed, and the audit trail records the request and completion using the code. | R1.4 | [#465](https://github.com/mlu-ai-lab/agent-harness/issues/465) |
| R1-S10 | Run the existing retention job before and after the real-data window expires and verify that it keeps the full record before expiry and only the existing stub after expiry. Exercise the default 30-day window and a changed window. | R1.4 | [#465](https://github.com/mlu-ai-lab/agent-harness/issues/465) |
| R1-S11 | Save a chosen run as an eval case and verify that the case stays masked and remains available after the source run becomes a retention stub. | R1.4 | [#465](https://github.com/mlu-ai-lab/agent-harness/issues/465) |
| R1-S12 | As an admin, erase a synthetic reader through the route and command with separate fixtures. A synchronous store reports its removal count while an async store accepts deletion and still holds the target. Verify both entry points show the expected per-store results, the receipt stays open, and the audit trail has a coded request without a completion. | R1.4 | [#479](https://github.com/mlu-ai-lab/agent-harness/issues/479) |
| R1-S13 | Advance a controlled clock to just before and then to the recheck deadline, once with the default 24-hour delay and once with an overridden delay. A stand-in reintroduces a matching record after initial deletion. Verify the job leaves it until the deadline, then deletes it, confirms absence, closes the same receipt, and records the coded recheck and completion. If matching data survives or verification fails, verify the receipt stays open with an alert and no completion audit. | R1.4 | [#479](https://github.com/mlu-ai-lab/agent-harness/issues/479) |

#### Seam 2 · Storage and audit contracts

Drive each registered storage add-on through its public contract. Use SQLite and Postgres for the database-backed cases and inject crashes with test doubles. Drive the file and Cloud Logging sinks with the same contract events, including synthetic stand-in codes. The sink cases use those events directly, so they can verify the sink independently of the server slices that generate them.

| ID | Assertion | Spec | Owner |
|---|---|---|---|
| R1-C1 | Seed two synthetic readers in each registered store, including traces through the tracing adapter. Erase by code and verify each store reports what it removed, the targeted data is gone, and the other reader's data is still available. Run on both databases. | R1.4 | [#465](https://github.com/mlu-ai-lab/agent-harness/issues/465) |
| R1-C2 | Interrupt erase by code with a process crash and exercise it after restart on both databases. Verify through the same contract that the target's data is absent, the other reader's data remains and the completed operation reports what was removed. | R1.4 | [#465](https://github.com/mlu-ai-lab/agent-harness/issues/465) |
| R1-C3 | Through the local file sink's audit contract, record run starts, tools and sources touched, destination refusals, detector warnings, erasure requests and completions, and settings changes. Read the emitted events and verify that personal identifiers appear only as stand-in codes. | R1.1 | [#462](https://github.com/mlu-ai-lab/agent-harness/issues/462) |
| R1-C4 | Run the R1-C3 audit contract with the Cloud Logging sink and a stand-in for the logging service. | R1.5 | [#466](https://github.com/mlu-ai-lab/agent-harness/issues/466) |
| R1-C5 | Through erase by code, verify an async store reports pending on acceptance and confirms removal only after verifying absence. Keep a second reader's data intact through erasure and recheck. | R1.4 | [#479](https://github.com/mlu-ai-lab/agent-harness/issues/479) |
| R1-C6 | On SQLite and Postgres, interrupt a recheck after deletion and before confirmation is saved. Restart and retry the same pending erasure. Verify it resumes, preserves earlier confirmed counts, leaves the other reader's data intact and produces a single completed receipt and completion audit. Repeat the recheck after completion and verify the recorded result is unchanged. | R1.4 | [#479](https://github.com/mlu-ai-lab/agent-harness/issues/479) |

#### Seam 3 · Deployment profile contract

| ID | Assertion | Spec | Owner |
|---|---|---|---|
| R1-D1 | With stand-ins in CI, run the same start, sign-in, synthetic-reader run, erase, audit and stop sequence against the Mac mini and GCP profiles. Verify that the caller can complete the sequence and observe the receipt and coded audit events on both profiles. | R1.5 | [#466](https://github.com/mlu-ai-lab/agent-harness/issues/466) |
| R1-D2 | Run the generic GCP profile with an asynchronous Langfuse stand-in in CI. Erase a synthetic reader and observe the trace store pending in the receipt. Run the recheck after the delay and observe verified trace removal, receipt completion and coded audit. | R1.5 | [#479](https://github.com/mlu-ai-lab/agent-harness/issues/479) |

[#466](https://github.com/mlu-ai-lab/agent-harness/issues/466) also delivers the real-data deployment guide and allowlist preset. The existing strict docs build checks the guide.

### OS-level sandbox backend

[T0 (#469)](https://github.com/mlu-ai-lab/agent-harness/issues/469) writes these cases first against stubs. Each starts strict-xfail with its single implementation owner as the reason. Use public test data and controlled fixtures.

#### Seam 1 · Sandbox backend contract

Run the OS-level backend contract on Linux CI with bubblewrap installed and on macOS CI with Seatbelt. Exercise rebuild via the existing sandbox feature that owns the log, using the same backend.

| ID | Assertion | Spec | Owner |
|---|---|---|---|
| OSB-C1 | Create a named sandbox, write and read a file, and run commands in the private scratch folder. Verify a file change, command output and both zero and nonzero exit codes. Verify a command cannot change a host fixture or another run's scratch folder. Delete twice and verify attach reports `SandboxGone`. | F7, ADR 0262 | [#470](https://github.com/mlu-ai-lab/agent-harness/issues/470) |
| OSB-C2 | Reattach by name from a fresh backend instance. The existing files and changes made by finished commands are available without replaying those commands. | F7, ADR 0262 | [#470](https://github.com/mlu-ai-lab/agent-harness/issues/470) |
| OSB-C3 | Remove the scratch folder between attempts. The sandbox feature rebuilds it from finished commands in log order and restores the expected contents. | F7, ADR 0262 | [#470](https://github.com/mlu-ai-lab/agent-harness/issues/470) |
| OSB-C4 | During rebuild, make a logged command return a different exit code. The next call that would run fails once as `permanent`, naming the mismatching command before the new command runs. Later calls use the rebuilt sandbox and saved ledger answers remain available, as in ADR 0096. | F7, ADR 0262 | [#470](https://github.com/mlu-ai-lab/agent-harness/issues/470) |

#### Seam 2 · Agent run through the server

Select the backend in the agent config. Drive the public run API with a scripted model. Use controlled endpoints for the domain cases.

| ID | Assertion | Spec | Owner |
|---|---|---|---|
| OSB-S1 | Start the configured agent through the server. Its contained command runs in the run's private scratch folder and returns the expected result without an approval pause. | F7, ADR 0262 | [#470](https://github.com/mlu-ai-lab/agent-harness/issues/470) |
| OSB-S2 | Kill the worker during a contained command. On resume, its result is `unknown_outcome` and the run finishes without reissuing that command, rerunning finished commands in the surviving folder, or repeating a model call. | F7, ADR 0262 | [#470](https://github.com/mlu-ai-lab/agent-harness/issues/470) |
| OSB-S3 | Run with sandbox-runtime missing, and again with OS sandbox support unavailable. Each run stops with an error identifying the missing prerequisite. No command runs and no other backend is started. | F7, ADR 0264 | [#470](https://github.com/mlu-ai-lab/agent-harness/issues/470) |
| OSB-S4 | Omit the domain allowlist. Verify it defaults to empty and the test destination receives no request. | F7, ADR 0263 | [#471](https://github.com/mlu-ai-lab/agent-harness/issues/471) |
| OSB-S5 | Configure a domain for one agent. A request to that domain succeeds and a request to an unlisted domain is refused before it reaches the destination. With auditing enabled, the refusal appears in the audit trail. A second agent without that domain on its list is also refused. | F7, ADR 0263 | [#471](https://github.com/mlu-ai-lab/agent-harness/issues/471) |

[#471](https://github.com/mlu-ai-lab/agent-harness/issues/471) also delivers a guide comparing Docker, E2B and the OS-level backend on isolation strength, startup, network policy and crash recovery, with setup for macOS and Linux. The existing strict docs build checks the guide.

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
| A dead worker | What if the process running a run dies and nobody restarts it by hand? | X7, DB11 |
| A stale executor | What if a process that lost its thread's lock keeps running and writing? | DB8 |
| A leaked secret | Can a credential reach run state, a store, a recording, a trace, an event or the model? | U42, O2, U49, U55, O3, U64 |
| An escape from the sandbox | Can a sandbox command reach the network, a real file or a secret without the ledger and an approval? | U48, U49, U50 |
| Another tenant | Can one tenant's token or key read, stream, steer, cancel, rate or fork another tenant's run? | U63, U62 |
| Input or a cancel mid-run | Can a steer, follow-up or cancel arrive mid-step and break a batch, skip the ledger, lose input or apply it twice? | U60, U61, X18 |
| A trigger fired twice | Can a schedule or webhook delivered twice start two runs? | U68 |
| Old and new code | Can a deploy make a run in flight resume on code it didn't start with? | U67, X19 |
| Runaway spend across runs | Can many runs, a careless allowance or a kill push a user's or tenant's day or month past its ceiling, or count a call twice? | U77, U78, X20 |
| An invented number | Can the data agent report a number no query produced, cite a query it didn't run, or round a figure its query doesn't hold? | U79, A3 |
| A query that writes | Can a `sql` call change the data, read outside its folder or reach the network? | U74, DQ1 |
| Eval code that acts | Can a scorer, a sink or a cache warning change a run, or a trial reach a real side effect? | U76, U80, U81, U82 |

## 6. Tickets

- **T0 · Test harness** is the first M0 ticket and blocks all others. It delivers: markers and layout, fixtures (section 4), interface stubs (section 3), every M0 test in section 5 marked strict-xfail with the ticket that will satisfy it, and CI.
- **T0 is written by a different agent** from the implementers (Codex), from this plan and the spec. Mi reviews it like spec.
- **Every later milestone starts with its own T0** (`docs/prompts/t0-codex.md`): that milestone's tests from this plan, strict-xfail, before any implementation.
- **Every ticket lists the test IDs it must turn green.**

## 7. Tests scheduled after M0

- **Mutation testing** on `kernel/` and `contract/` after M0 (e.g. `mutmut`), to check the tests actually catch broken logic.
- **New crash scenarios** for each new guarantee (the building blocks' are X12–X17; M2's are X7, X18 and X19).
- **Standing check on the 'own the loop' decision:** re-run `reference/spikes/pydantic_ai_trunk` on major Pydantic AI releases (Temporal and DBOS). It is reference code, not part of CI.
- **M1a:** in the catalogue above (U22, U35–U40, P1, P2, P5, P6, L1).
- **M1b:** in the catalogue above (U41–U44, DB1–DB8, X8, X10, P3, P4, O1's M1b part, O2, L2, CI1), plus R2 and the crash catalogue on Postgres.
- **Developer tools** (after M1b): in the catalogue above (G5, U45–U47, X11). `just resume` (D3, #147) was grilled with M2: U65.
- **Building blocks:** in the catalogue above (U48–U58, X12–X17, SB1, M1, H1–H4, O3, UI1, G6, L3–L5, J1–J3).
- **M2a** (a run as a service): in the catalogue above (U59–U66, A2, X18, DB9, DB10, SM1, J4). Migrations are tested on a fresh database and on the previous release's schema, on both backends (DB9).
- **M3** (data agent v1): in the catalogue above (U72–U82, A3, X20, RR1, DQ1, EM1, MF1, H5, BT1, PE1, G7, J6, L6, CI2). Any Later component gets its tests in the grilling that schedules it.
- **F1** (front-end plumbing before M4): in the catalogue above (U83–U95, X21, UI2, J7, L7, CI3). PR CI uses the scripted model. The nightly browser journey must record a real-model pass for the milestone.
- **Eval building blocks** get tests in their milestone:
  - E2 (M1a): U37 and U38. E2 (M2b): replay from step k re-runs only steps after k (U70, as S8's fork). E2 (M3): a recorded public or synthetic run promoted to an eval case replays in E3 (U82).
  - E3 (M3): U82 and PE1. E5 (M3): U81, and the citation grader in U79. E1 (M3): RR1, U80, BT1.
  - Later: E6 adapters pass the same `Scorer` conformance test; E7 simulated approvers go through C2 like real ones.
- **M2b** (operations): in the catalogue above (U67–U71, X7, X19, DB11, WH1, J5). Editing a paused run's state in place and full tenant or thread erasure get tests when they are decided (prd.md open questions 6 and 7). Live memory deletion has follow-up coverage under #262.
- **A2A (later):** S6 maps `input-required` to our interrupts and a replay sends no duplicate task updates; A6 resumes the same remote task after a crash (crash scenario with a fake A2A server).
- **New runtimes** (DBOS, Temporal, LangSmith Deployment) must pass R1, R2 and the full crash suite before use.
