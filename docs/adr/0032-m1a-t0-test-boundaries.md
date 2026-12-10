# 0032 · Concrete M1a test boundaries

Status: proposed for Mi's review in the M1a T0 PR (#42), 2026-12-10

`prd.md` section 7 "Public interface (M1a)" fixes module paths and signatures but leaves some constructors, encodings and read surfaces unstated. As ADR 0004 did for M0, T0 records its choices here so the M1a tickets share one definition of done. Every new operation is a `NotImplementedError` stub naming its ticket; every M1a test is `xfail(strict=True, raises=NotImplementedError, reason="#<ticket>")`.

## Stubs

- A changed M0 signature takes its new keyword and raises only for a non-default value: `ToolLoopBrain(output, answer_retries, text_nudges)`, `make_agent(max_cost_usd)`, `Host.start(max_cost_usd)`, `Host.resume(accept_new_version)`, and a `Done` with `error` set. Reason: M0 behaviour stays unchanged until the owning ticket lands.
- `Usage` lives in `kernel/effects.py` and `kernel/ports.py` re-exports it. Reason: `AgentResult.usage` needs it, and `kernel/ports.py` already imports `kernel/effects.py`.
- `Usage.input` counts every input token, cache reads and writes included. Reason: Pydantic AI's `RequestUsage` and genai-prices count it that way, so P5 compares like with like.
- Caps compare as `Decimal(str(max_cost_usd))`. Reason: the float 0.02 is a little more than `Decimal("0.02")`, so two 0.01 calls would never count as reaching a 0.02 cap.
- Each message part's `type` has a default, as the effect kinds do (ADR 0004). Reason: parts can be built briefly; JSON always carries `type`, so the union still validates on it.
- Frontmatter `output`, `answer_retries`, `text_nudges` and `max_cost_usd` default to None, meaning "the brain's or kernel's default". The Harness passes the A3 keys to the brain only when they are set. Reason: custom `brain:` factories that don't take them keep working.
- `ToolLoopBrain.upgrades[1]` is a stub; the kernel never calls it while `ToolLoopState` is v1. Reason: P6 tests the v1 → v2 upgrade through the brain's own `upgrades`.

## Read surfaces the tests need

- `PydanticAIModel(model: str | Model, *, fallback: Sequence[str | Model] = ...)`: a Pydantic AI `Model` instance stands in for a name. Reason: P1 runs over `FunctionModel` with no network, and a string can't name one. This widens the section 7 signature, so Mi confirms it.
- `ports/model.py` also exports `to_pydantic_ai(list[Msg])` and `from_pydantic_ai(list[ModelMessage])`. Reason: P6's "`Msg` → Pydantic AI → `Msg`" can't be observed through `complete` for request-side parts (tool results, images, documents).
- `ModelResult.model` is the answering model's name as Pydantic AI reports it. `settings["model"] = "test"` selects Pydantic AI's built-in `TestModel`. Reason: both are observable without network.
- P1 maps HTTP 429 and every 5xx (529 included) to `retryable`, other 4xx to `permanent`. Reason: those are the statuses a provider SDK retries.
- `price(model, usage)` takes "provider:name" or a bare name. `anthropic-vertex:` is priced as Vertex (genai-prices provider `google`); for Claude, Vertex prices match Anthropic's at 0.1.13. Reason: the harness names models the way Pydantic AI does.
- `stamps(thread_id)` on both hosts (`HostBase` in `runtimes/wiring.py`) returns the latest run's stamps by agent path, oldest first. The `Host` protocol is unchanged. Reason: U36 must see what each agent recorded, and section 7 gives no reader.
- `VersionChanged.diff` uses `VersionStamp` field names; a changed tool carries both whole `tool_schemas` maps. Reason: one diff shape for every field.
- `Recorder(store)`, `ReplayModel(store, run_id)`, `ReplayTools(store, run_id)` and `SQLiteRecordingStore(path)`. Reason: the smallest constructors that name what replay serves.

## Test choices

- U22 keeps its M0 test unchanged and adds `test_U22_changed_effect_paths_need_a_k9_migration` over `tests/spec/golden/u22_investigation.json` (paths plus `state_version`). Reason: the exact comparison keeps guarding paths while #47 is open; only the migration rule waits for it.
- U23's second answer is now a `final_answer` call instead of a text reply. Reason: from M1a a text-only reply gets a nudge (A1, A3), so the old script would need a third model call; the test's intent is unchanged.
- U37 and U40 replay through a second Harness on the same `home` whose model and tools raise `LiveCall`; its human approves. Reason: how a recorded approval is answered on replay is #48's call (its ADR), and an approving human allows either answer.
- U40 checks side effects on a capped sub-agent's result, where K4 lists them. A root run lists none, as with `max_steps` in M0. Reason: the cap shouldn't change what a root result reports.
- The scripted model reports `USAGE` (100 in, 20 out, 30 cache read, 10 cache write) at `PRICE` (0.01) per call; `UNPRICED` has no cost. Reason: U39 and U40 can then count spend exactly.
- L1 reads its model from `HARNESS_LIVE_MODEL` (default `anthropic-vertex:claude-sonnet-5-5`) and asks for thinking with `settings={"thinking": "low"}`, Pydantic AI's unified setting. Reason: one live test file runs against any configured provider.

## For the owning tickets

- A text-only reply no longer ends a run (#46). The investigation scenario in `tests/scenario.py` (A1, U22, R1, X0–X9) and several unit tests end runs with text replies. #46 turns those into `final_answer` calls; none of them is protected.
- `tests/support.py`'s `response()` and `tests/scenario.py`'s `tool_texts` read the M0 `Msg` shape. #43 moves them to parts. The M1a tests use `response()`, so they follow.
