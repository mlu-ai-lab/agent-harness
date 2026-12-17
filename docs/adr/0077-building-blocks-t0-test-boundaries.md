# 0077 · Concrete building-blocks test boundaries

Status: proposed for Mi's review in the building-blocks T0 PR (#155), 2026-12-17

`prd.md` section 7 "Public interface (building blocks)" fixes module paths and the protocols, but leaves constructors, some tool arguments and a few read surfaces unstated. As ADR 0053 did for M1b, T0 records its choices here so the block tickets share one definition of done. Every new operation is a `NotImplementedError` stub naming its ticket, and every building-blocks test is `xfail(strict=True, raises=NotImplementedError, reason="#<ticket>")`.

## Stubs

- A changed signature raises only for a non-default value: `Harness(sandbox, memory)`, each new agent-file key (naming its block's ticket), `ToolLoopBrain(compaction, ask_user)`, `OpenTelemetryObserver(redactor)`, `Host.resume` with a `Choice`, and `to_interrupt` with a `Question`. `make_agent` raises for any `contained` tool. Reason: M1b behaviour stays unchanged until each block lands.
- `kernel/approval.py:approval_of` narrows a pause's request to an `ApprovalRequest` and raises for a `Question` until #132. Reason: `AskHuman.request` is now a union, and every host and store that reads it must say what a question does.
- The stubs import no `pydantic_ai_harness`, `mem0` or `a2ui`. `mem0ai` 2.2.1 and `a2ui-agent-sdk` 0.14.1 are pinned in the dev group, for `mem0_local` and UI1's schema check, until #164 and #132 move them to the runtime dependencies. `mem0ai` caps protobuf below 7, so the lock moves protobuf from 7.37.0 to 6.33.6; the OpenTelemetry suites pass on it. Reason: G2 allows one module per library, and #156 pins Harness.
- Constructors: `SandboxExtension(backend, log, *, image, network, ttl_s)`, `WorkspaceExtension(folder)`, `CompactionExtension(*, trims, threshold_tokens, compact_tool, keep_tokens)`, `LargeOutputsExtension(files, *, limit_chars, head_chars, tail_chars)`, `MemoryExtension(provider, *, scope)`, `DockerSandbox(*, image)`, `E2BSandbox(*, template)`, `HarnessMemory(database)` (a SQLite path or a Postgres URL), `Mem0Memory(config)` (mem0's `Memory.from_config` dict), `HarnessRedactor()` and `HarnessInjectionCheck()`. Reason: each mirrors its agent-file key or its store's twin.
- `harness_trims(trims)` returns the pure view step `list[Msg] -> list[Msg]`; `harness_limits(limit_chars=, head_chars=, tail_chars=)` returns `str -> (head, tail) | None`. `ask_user_spec()` is a function, `validate_question` returns the broken rules (empty when valid), `render_text` takes one request and `to_a2ui` returns a list of A2UI messages. Reason: the smallest shapes H1, H2, U57 and U58 can test.
- `HarnessFileSystem(root, *, allowed_patterns, denied_patterns, read_only_patterns)` in `ports/harness.py`, with `tools()` and `call(tool, args)`, keeps Harness `FileSystem`'s tool names (`read_file`, `write_file`, `edit_file`, `list_directory`, `search_files`, `find_files`). Section 7 names no file-system adapter, but H4 tests one. Reason: borrow the names Harness 0.82 already has.
- Agent-file keys are typed models in `agents/agentfile.py`. `outputs:` needs all three numbers. `memory: {scope}` applies when the run context names no `memory_scope`. `workspace:` is relative to the agent file's folder. A bare YAML `off` for `guardrails.injection` is read as `"off"`. Reason: PyYAML reads `off` as false.

## Read surfaces the tests need

- `run_command`'s result is its `CommandResult` as JSON. Contained calls are listed in `AgentResult.side_effects`, as writes are. Reason: the ledger lists them like writes (invariant 6).
- A summary step's effect id is `summary:<n>`, counted from 0 per agent, and its `CallLLM` carries no tools. Reason: a scripted model and the crash suite must find the summary call by path.
- A truncated result shows `RunFile.path` verbatim, and the path contains the effect path. Reason: the model must be able to pass it to `read_output`.
- A sandbox older than its `ttl_s` is deleted when a Harness on the same backend starts a run. Reason: `SandboxBackend` has no listing, so the harness must track and sweep its own sandboxes; #160 may pick another trigger with Mi.
- Each question and approval in a pause reaches the outbox as an AG-UI `CUSTOM` event named `a2ui` whose value is `to_a2ui(request)`. Reason: the outbox stores AG-UI events only.
- `ask_user` takes `question`, and for a decision question `options` (`id`, `label`, `gets`, `gives_up`, optional `recommended` and `current`), `qualities` and `scores`. Per-option `recommended` is how a model can send two, which U57 refuses. A `Choice` reaches the model as the `ask_user` result. Reason: `Question.recommended` is one id, so the rule must be checked on the arguments.
- A run whose memory scope lacks its ids raises `FailClosed` from `Harness.run` before any effect. Reason: invariant 9's fail-closed.
- `remember` and `recall` are the only memory tools section 7 names, so U54 checks `remember` through the ledger; M1 covers `forget` at the provider.
- A reference agent's folder: `agents/<name>.md` is its entry agent, `tools.py` its `@tool` module, `data/` its data; the coding agent's toy project is `project/`, and the recommender's `data/checks.json` holds the fixed user, its catalogue, its seen items, an item-id pattern, and the fixed question and answer. Its verify journey is `scripts/journeys/<name>.json` in the verify skill. Reason: L3–L5, G6 and J1–J3 must find them.

## Test choices

- H1–H4 and UI1 compare with JSON pins the owning ticket records from Harness 0.82.0 and `a2ui-agent-sdk`, approved by Mi as U22's golden is; T0 writes the inputs and the checks beside each pin. Reason: T0 can't produce an adapter's output without writing the adapter.
- U51's views without compaction are pinned now (path, message count and SHA-256 per call), from today's tool loop. Reason: "exactly the views it sent before" needs the before.
- G6 requires the coding agent and checks every other reference agent present. Reason: #157 owns G6, and #158 and #159 must keep it green.
- `mem0_local` keeps Qdrant on disk under the test's folder, with a hash embedder patched into mem0's factory and telemetry off. Reason: X16's processes share it; nothing reaches the network.
- `fake_sandbox` keeps each sandbox in a folder, with an event log of creates, deletes, commands and writes. Reason: a sandbox outlives a killed process, as a container does, and a test can look after the sandbox is gone.
- `long_runs` are scripted stand-ins until #157 and #159 record real runs. Reason: the reference agents don't exist yet.
- `docker_sandbox` runs `python:3.14.2-alpine3.23`. Reason: small, pinned, and a coding agent's tests need Python.
- X14 checks the real file's modification time across the resume, X16 logs the idempotency key of every `remember` the provider receives, and X17 kills just before the approved tool starts. Reason: each is the observable form of "applied once" for its block.
- L3–L5 use `HARNESS_REFERENCE_MODEL`, else the first provider with a key, else `HARNESS_LIVE_MODEL` (Vertex); otherwise they skip. Reason: ADR 0064's providers.

Open edges: none beyond #164, which moves `mem0ai` to the runtime dependencies with its protobuf cap.
