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
| `live` | Nightly, from M1a | `uv run pytest -m live` |

## 3. Interface first

Tests import the public interface agreed in each milestone's grilling session: `prd.md` section 7, "Public interface (M0)" (module paths and signatures for effects, `Brain`, `make_agent`, `run_batch`, ports, ledger, approvals, skills, outbox) and "Public interface (M1a)" (message parts, model port, prices, structured answers, version stamps, record and replay, cost cap). **T0 creates stub modules with those signatures that raise `NotImplementedError`**, so every test imports cleanly and fails for the right reason. Implementers replace the stubs; they don't change the signatures without a spec change.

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
| `tmp_stores` | One fresh SQLite file per test, WAL mode (M0), or a per-test Postgres schema (M1b+), for checkpoints, ledger, approvals, pins, attempts, events | — |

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
| U27 | Two approval-gated calls in one batch (and in two parallel sub-agents) come out as one pause; a partial answer applies by interrupt id and the unanswered one is asked again | C2, K3 | new |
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
| A1 | Full investigation scenario on the plain runtime: correct answer, one side effect, valid AG-UI stream | K2, K4, A1, C5 | prototype |

### Crash scenarios: `tests/crash/` (M0 on SQLite, M1b on Postgres)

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
| X7 (M2) | Kill a worker mid-run while a second worker is idle | The second worker takes the run after the lease expires and finishes it; same result as X0; nothing finished re-runs; no thread is ever held by two workers; spans from both workers share one trace id | S7, R1 |
| X8 (M1b) | Run X1 and X3 with the OpenTelemetry adapter and an in-memory exporter | Replayed completed steps emit no spans; the in-flight step emits a second span with `harness.attempt` = 2; every span of the run, before and after the kill, shares one trace id and has the right parent; a pause for approval leaves no open span | P4 |

### Contract suites: `tests/contract/`

| ID | Suite | Applies to | Milestone |
|---|---|---|---|
| R1 | A1 and X0 behaviour identical on every runtime adapter, including parallel sub-agents: same effect paths, answer, side effects, the same multiset of AG-UI events (nothing missing or duplicated) and each agent's own events in the same order; the interleaving of sibling sub-agents and the order of one batch's results are not compared (invariant 4, ADR 0016); pause boundaries are not compared; the parallel sub-agent case passes on SQLite | plain, LangGraph (and any future engine) | M0 |
| R2 | Full crash catalogue passes | every durable runtime | M0 / M1b |
| P1 | Model port conformance, with Pydantic AI's `FunctionModel` (no network): text, a tool call and thinking come back as the same `Msg` shape; provider errors map to `ModelFailure(retryable \| permanent)`; `Usage` carries tokens and cost; `CallLLM.settings["model"]` picks the model; a fallback answers and is named in `ModelResult.model`; strict mode is requested for tools where the provider supports it | `ports/model.py` | M1a |
| P2 | Tool schemas: the schemas `@tool` generates for fixed sample functions (scalars, optional and default values, a nested model, a list, an enum, a docstring description, a `ToolContext` parameter left out) equal pinned JSON files | `ports/model.tool_schema` through `agents/tools.py` | M1a |
| P3 | MCP: same input gives the same kind of output and error as the tool port; a server's tool list is pinned at run start | `mcp` adapter | M1b |
| P4 | Tracing conformance: same input gives the same kind of spans and errors | OpenTelemetry adapter | M1b |
| P5 | Prices: `price` matches `genai-prices` for fixed usage on a sample of models, cache tokens included; an unknown model gives `None` | `ports/prices.py` | M1a |
| P6 | Message parts round trip, one case per part type (text with citations, tool call, tool result with nested parts and `is_error`, thinking with signature, image, document): a `Msg` survives JSON storage unchanged, and `Msg` → Pydantic AI messages → `Msg` is unchanged, with the thinking signature byte-identical; a v1 `ToolLoopState` upgrades to v2 parts | `agents/messages.py`, `ports/model.py` | M1a |
| V1 | Upstream tracking: every vendored file has a header and a `vendor.toml` entry; the upstream-diff job flags a changed source path | `vendor.toml`, T5 job | M1b |
| RR1 | Run record (spec E1): schema round-trips; outcome equals the ledger's committed side effects; version stamp present | run record export | M3 |
| O1 | Observers: callbacks arrive in order with effect paths; after a kill mid-step, the re-run's `EffectContext.attempt` is 2 (`RecordingObserver`, M0); an observer or exporter that raises doesn't change the result, retries or checkpoints; a human wait produces `approval.requested` and `approval.resolved` sharing the approval id; the OpenTelemetry adapter's spans carry the GenAI and `harness.*` attributes, and model spans carry them via the span processor (M1b) | test observer, OpenTelemetry adapter | M0 / M1b |
| M1 | Memory provider: write then read; no duplicate after replay; tenant isolation; delete deletes | built-in and every external provider | M3 |

### Architecture: `tests/arch/`

| ID | Rule | Spec |
|---|---|---|
| G1 | `kernel/` and `contract/` import no agent framework | invariant 1 |
| G2 | Outside `tests/` and `server/`, each third-party library other than pydantic is imported in exactly one module | invariant 1 |
| G3 | Nothing imports `reference/` | AGENTS.md |
| G4 | Only `runtimes/langgraph.py` calls LangGraph `invoke`/`stream` (sync or async), and every call passes `durability="sync"` | R1 |

### Live: `tests/live/` (M1a, nightly)

| ID | Test |
|---|---|
| L1 | One real call per configured provider through `PydanticAIModel`: text, a tool call, `Usage` with a cost, and a thinking round trip (the signed thinking part sent back on the next call is accepted). Starts with Claude on Vertex AI, using Google Application Default Credentials and no key file: `doppler run -- uv run pytest -m live` on Mi's machine, nightly in CI once CI has a Google identity. The same run then replays from its recording with zero live calls (M1a done). Ollama joins later |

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

### Adversarial checklist (use when adding tests for any milestone)

For every guarantee, ask how each of these could break it, and add an outer test for every credible answer:

| Adversary | Ask | Existing tests |
|---|---|---|
| A wrong or malicious model output | Can it call a tool it wasn't given, pass bad arguments, or request a hidden host tool? | U14, U9 |
| A crash at the worst moment | What if the process dies mid-step, after an external commit, after events were sent? | X1, X3, X4, X6 |
| A second run or replay | Can anything from one run (approval, ledger entry, memory) leak into another? | X5, U7 |
| A stale or mismatched human decision | Can an approval for other arguments, another run or an expired time authorise this call? | X2, X5, U6 |
| Untrusted content | Can a skill, memory entry, tool result or MCP annotation grant a tool or override a trusted source? | U11, U14 |
| A missing safeguard | What if an extension the agent needs isn't loaded? | U16 |
| Ordering and concurrency | Does any result depend on which parallel step finished first? | U1 (property-based), X0 |
| Something changing mid-run | What if a skill, prompt, model, tool or config changes while a run is paused? | X5, U12, U36 |
| Runaway spend | Can a loop or a tree of sub-agents spend past the cap? | U40 |
| Watchers that act | Can tracing or eval code change what the agent does, or break a run when it fails? | O1 |
| A dead worker | What if the process running a run dies and nobody restarts it by hand? | X7 |

## 6. Tickets

- **T0 · Test harness** is the first M0 ticket and blocks all others. It delivers: markers and layout, fixtures (section 4), interface stubs (section 3), every M0 test in section 5 marked strict-xfail with the ticket that will satisfy it, and CI.
- **T0 is written by a different agent** from the implementers (Codex), from this plan and the spec. Mi reviews it like spec.
- **Every later milestone starts with its own T0** (`docs/prompts/t0-codex.md`): that milestone's tests from this plan, strict-xfail, before any implementation.
- **Every ticket lists the test IDs it must turn green.**

## 7. Tests scheduled after M0

- **Mutation testing** on `kernel/` and `contract/` after M0 (e.g. `mutmut`), to check the tests actually catch broken logic.
- **New crash scenarios** for each new guarantee (memory writes in M3, cancellation in M2).
- **Standing check on the 'own the loop' decision:** re-run `reference/spikes/pydantic_ai_trunk` on major Pydantic AI releases (Temporal and DBOS). It is reference code, not part of CI.
- **M1a:** in the catalogue above (U22, U35–U40, P1, P2, P5, P6, L1).
- **M1b:** P3 an MCP server's tool list is pinned at run start (a tool added mid-run is unavailable until the next run) and per-user credentials come from the run context; K6 the run context reaches every port; per-user and per-tenant budgets (F8); the crash suite and X8 on Postgres.
- **M2 server:** a client reconnecting with `Last-Event-ID` receives every later event exactly once (S1); a cancel or timeout during tool calls leaves no open call in the transcript (K10); start, approve, cancel, send new input and resume a run over HTTP (S1, S2, K10); cancelling during an irreversible call gives `unknown_outcome`; one tenant never sees another's runs (S3); per-user tokens never appear in the model context (S4); a schedule starts a run (S5); feedback attaches to a run id (E4).
- **M3 features** (F2–F10, A4, P7): their tests are added to this catalogue in the M3 grilling session, before its T0. The same applies to any Later component when it is scheduled.
- **Eval building blocks** get tests in their milestone:
  - E2 (M1a): U37 and U38. E2 (M3): replay from step k re-runs only steps after k; a production run promoted to an eval case replays in E3.
  - E3 (M3): an eval trial never reaches a real side-effect tool; two trials of one case share no state; pass@k and pass^k computed correctly on a fixed set of outcomes.
  - E5 (M3): code graders on known run records; every score carries the grader and judge versions; a rubric judge's calls appear as effects in the trace.
  - Later: E6 adapters pass the same `Scorer` conformance test; E7 simulated approvers go through C2 like real ones.
- **Operations (M2):** S8 inspector shows the effect tree and unresolved side effects; a fork from step k leaves the original thread unchanged; an edited run's edit appears in the audit trail. S9 deletion of a tenant leaves none of its rows in any store, including memory.
- **A2A (later):** S6 maps `input-required` to our interrupts and a replay sends no duplicate task updates; A6 resumes the same remote task after a crash (crash scenario with a fake A2A server).
- **New runtimes** (DBOS, Temporal, LangSmith Deployment) must pass R1, R2 and the full crash suite before use.
