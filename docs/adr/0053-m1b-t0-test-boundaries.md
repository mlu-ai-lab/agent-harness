# 0053 · Concrete M1b test boundaries

Status: proposed for Mi's review in the M1b T0 PR (#95), 2026-12-10

`prd.md` section 7 "Public interface (M1b)" fixes module paths and signatures but leaves some constructors, encodings and read surfaces unstated. As ADR 0032 did for M1a, T0 records its choices here so the M1b tickets share one definition of done. Every new operation is a `NotImplementedError` stub naming its ticket. Every M1b test is `xfail(strict=True, raises=NotImplementedError, reason="#<ticket>")`, except X10 (below).

## Stubs

- A changed signature takes its new keyword and raises only for a non-default value: `Host.start(context)` and `Harness.run(context)` (None or `RunContext()` pass), `Harness(database, credentials, mcp)`, `ToolLoopBrain(mcp)`, an agent file with `mcp:`, `from_dir` on a folder with `mcp.yaml`, `PydanticAIModel(instrument)`, `"ollama:"` names, and `LangGraphHost(database="postgresql://...")`. Reason: M1a behaviour stays unchanged until the owning ticket lands.
- `ThreadBusy` is defined in `contract/fence.py` and `StampLog` (with `Stamped`) in `contract/runs.py`; `runtimes/langgraph.py` and `runtimes/wiring.py` import them, so the old names still resolve. Reason: `contract/` must not import `runtimes/`, so a re-export can only point this way.
- The `StampLog` protocol keeps its three methods; `paused` and `waiting` sit on `SQLiteStampLog` and `PostgresStampLog`, as they do on today's `_Stamps`. `SegmentStore` (`first`, `next`) and `AnswerStore` (`deliver`) keep the signatures of today's `_Segments` and `_Answers`. Reason: #97 moves this code; it doesn't redesign it.
- New SQLite stores take the database `Path`, Postgres stores the URL, as their twins do. Reason: one constructor per backend.
- `Harness(credentials=EnvCredentials())` uses a default instance, as section 7 writes it (`noqa: B008`). Reason: `EnvCredentials` holds no state.
- `Brain.mcp` is read with `getattr(brain, "mcp", ())`, like `prompt_hash`. Reason: section 7 says it is optional.
- The stubs for `ports/postgres.py` and `ports/mcp.py` import no psycopg or mcp yet; `ports/otel.py` imports `opentelemetry.sdk.trace` for its signature types. Reason: G2 allows at most one module per library, so G1–G4 stay green.

## Read surfaces the tests need

- `MCPTools(servers, credentials)` and `await MCPTools.pin(server, context) -> list[ToolSpec]`: a server's tools now, with its config applied (what `Pins.mcp` holds). Connections are per run, so a server that goes down after a pin fails the next call before it is sent. Reason: P3 observes specs and results without a Harness.
- An MCP tool's result is a list of message parts as JSON: text becomes `TextPart`, image becomes `ImagePart(media_type, data)`, and an embedded resource becomes `DocumentPart(media_type, data, title=uri)`, with `data` the base64 of a text resource or the blob itself. An equivalent `@tool` returns the same list. Reason: "the same result parts as an equivalent `@tool`" needs one JSON shape that both produce.
- `explain()["mcp"][server]["tools"][tool]` is `{"risk", "idempotent", "approval", "annotations"}`, with `annotations` as the server sent them (camelCase keys, only those set). Reason: U43 checks that annotations sit next to the configured risk.
- A tool name that clashes across servers or with a `@tool` raises `ValueError` or `FailClosed` from the Harness, naming the tool. Reason: ADR 0048 says "fails at build" without naming the error.
- `HarnessSpanProcessor()` takes no arguments; tests add it to the tracer provider before `PydanticAIModel(instrument=provider)`. Reason: section 7 gives no constructor.
- P4's pinned tree (`tests/contract/spans/p4_run.json`) names `invoke_agent <agent>`, `execute_tool <tool>`, point spans `approval.requested` and `approval.resolved`, and Pydantic AI's `chat <model>`. Its attribute keys use GenAI names where they exist and `harness.*` otherwise: `harness.effect_path` (the path as a string array), `harness.attempt`, `harness.thread_id`, `harness.run_id`, `harness.approval_id`, `harness.approved`, `harness.prompt_hash` and `harness.version_stamp`. The model spans' keys are Pydantic AI 2.61's for a priced model with tools, plus the four `harness.*` keys the processor adds. Reason: this is T0's reading of #101 and ADR 0047; #101 changes the file only with Mi's approval, as with U22's golden.
- O2 checks sentinels across every exported span and doesn't fix which spans carry content. Reason: whether prompts and responses ride on Pydantic AI's spans or on ours is #101's choice.
- `fake_credentials` returns a sentinel per handle and name, and its `CredentialMissing` names neither, so the harness's own failure must name both. A missing secret is `permanent` even for a write tool. Reason: ADR 0049; nothing was sent.

## Test choices

- DB1–DB6 pass on SQLite now, because the SQLite stores exist; only their Postgres legs are xfail. DB7 and DB8 are xfail on both. Reason: a strict xfail can't mark a passing leg.
- DB5's out-of-order commits are a stress case: four writers and a reader tailing `read(n)`. Reason: the public API can't force an interleaving.
- DB8 on Postgres runs a Harness whose write tool blocks inside its step. It terminates the advisory-lock holders that appeared after the run started, has a second lock take the thread, and then expects `StaleFence` and every table in the schema, checkpoints included, unchanged. Reason: ADR 0050 leaves the fence's plumbing to #98, so the test stays black-box.
- The crash catalogue reaches Postgres through a database URL passed to `tests/scenario.py`. X4's baseline stays on SQLite. Reason: the baseline is reference counts, not the backend under test.
- X8 exports spans to a file as each ends, so they survive kills, and each process reports the spans it started and never ended. Reason: an in-memory exporter dies with the process.
- X10 (scenario `capped`, cap 0.055, a lead and two counters) kills each process after its second served model call, three times. Today it serves 12 calls against a bound of 8.5, so the test is strict xfail with `raises=(AssertionError, NotImplementedError)`. It also asserts that `checks.toml` expects no break of `cost-cap`. Reason: the bug is live, not a stub, and the Postgres leg fails on a stub until #96 and #97 land.
- A Postgres leg that needs two tickets fails on whichever stub it reaches first; its reason names the owner from #95's map. Reason: one owner per test ID.
- L2 reads `HARNESS_OLLAMA_MODEL` (default `ollama:qwen3:1.7b`) until #54 pins the model in one place. Reason: #54 owns the pin.
- `just postgres` runs `postgres:18.1-alpine` as container `harness-postgres` on port 54329, one server for every worktree. CI's service container uses the same tag, and a unit test checks that they match. Reason: ADR 0046.
- `just langfuse` and `nightly.yml` are left to #101 and #55. Reason: their tickets own them.

Open edges: none.
