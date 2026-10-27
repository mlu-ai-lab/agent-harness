# 0004 · Concrete M0 test boundaries

Status: proposed for Mi's review in T0, updated 2026-10-27

The PRD fixes public module names and selected signatures but leaves some data shapes, constructors and byte encodings unstated. T0 records those choices below for review before implementation tickets depend on them. Operations remain `NotImplementedError` stubs; no execution logic is implemented.

- Data contracts are constructible Pydantic models; exception constructors only retain error data. Reason: a missing operation must fail in the test body, not during imports or fixture setup.
- Hosts receive a registry and explicitly injected model, tool, human, sink, validator, pinner, attempts and observers, plus a database path. `PlainHost` uses its human inline; `LangGraphHost` pauses. The test helper installs no extensions, validators or attempt stores implicitly. Reason: an owning ticket must not depend on unrelated future implementations.
- `Registry(agents, run_step_budget)` is a data-only dataclass. The test helper constructs valid registry data directly; U29 tests `build_registry` validation separately. Reason: the kernel-loop tests (#2) cannot depend on registry validation (#6).
- `Runtime.llm/tool/agent` synchronously register an effect and return an awaitable; `ask` receives the collected human effects. Reason: ordered starts and one aggregated pause must coexist with concurrent siblings.
- `SQLite{Ledger,Approval,Pin,Outbox,Attempt}Store(path)` share one database file. Protocols expose get/start/finish/clear, get/put, append/read and increment as appropriate. `Outbox.read(after)` returns ordered event JSON. `tmp_stores` exposes these stores lazily and the shared checkpoint database path. Reason: fixtures must import and set up cleanly before stores are implemented, and tests should inspect behavior through ports.
- `RunScope.path` is a tuple of positional effect ids. Its idempotency hash uses UTF-8 compact JSON `[thread_id, run_id, [effect_ids...]]`, `ensure_ascii=False`. Reason: the PRD leaves the SHA-256 input encoding unspecified; an unambiguous encoding prevents scope collisions.
- `EffectResult` stores `effect_id: str`, `value: JsonValue = None`, `error_kind: ErrorKind | None = None`, and `error: str | None = None`. Its serialized `status` is a computed property: no error kind means `ok`; `unknown_outcome` means `unknown`; the other three kinds mean `error`. `status` is not an independent input field. Reason: `error_kind` is authoritative, so the two representations cannot disagree.
- `review(request, decision)` returns `Literal["approved", "denied", "stale"]`. A stale decision causes another question, never an `invalid_args` result or strike. A denial becomes a permanent tool error with the human's message at the execution boundary. Reason: stale approval and invalid tool arguments have different recovery rules.
- `ApprovalRequest.expires_at: float | None = None`; the host stamps it when emitting the interrupt and checks expiry on arrival. A recorded decision remains usable after expiry. Reason: issuing a pure `AskHuman` must not require reading a clock.
- Extension metadata is declared on the stubs: ledger at `Stage.LEDGER` provides `{"ledger"}`; approvals at `Stage.APPROVAL` provides `{"approvals"}`; permissions at `Stage.ALLOWLIST` provides `{"permissions"}`; skills at `Stage.TOOL` provides `{"skills"}`. Reason: ordering and fail-closed checks must use one shared capability vocabulary before implementations exist.
- `SkillLibrary.snapshot(names)` returns `Pins`; `read(pins, name, file)` returns pinned text. `SkillsExtension.catalogue(pins)` is pure level-one model-view text, labels untrusted skills and includes no skill/file bodies. Skill errors may be raised by parsing or returned by `validate`. `SkillCatalogue` in `contract/pinning.py` types the library's snapshot boundary. Reason: skills and pinning tests must not depend on the later tool-loop brain or import the feature layer from the contract.
- `Prompts.files` maps POSIX relative paths to text. `Prompts.hash` hashes the sorted `(relative path, raw bytes)` pairs. The proposed byte framing is, per pair: eight-byte unsigned big-endian UTF-8 path length, UTF-8 path bytes, eight-byte unsigned big-endian content length, raw content bytes. No newline normalization or root path enters the hash. The fixed U21 vector is `nested/é.md` with UTF-8 `héllo\r\n`, then `system.md` with `system\n`, yielding `d37da83eb67864a65abe836fd4cf26c20c243f64085a1fa32c6a2bb01968e53d`. Reason: A2 requires sorted path/raw-byte pairs but leaves framing unspecified; lengths preserve pair boundaries even when content contains NUL bytes.
- `RecordingObserver.records` is an ordered list of JSON records with `kind`, and callback arguments under their parameter names. Physical attempts include tasks re-entered after kills and pauses; only completed effects are forbidden from re-running. Reason: replay comparisons must distinguish effect identity from physical execution count.
- Expected failures specify `raises=NotImplementedError`, `strict=True` and the owning issue. G1–G4 are normal passing checks per #1. Reason: assertions, imports, signatures and subprocess errors must fail CI rather than become expected failures.

## Defaults differing from the PRD §7 example block

`CallTool.kind="tool"` and `Done.kind="done"` have defaults, as do the other effect discriminators. `AgentResult.error=None` and `AgentResult.side_effects=Field(default_factory=list)` are optional at construction, though the block prints them without defaults. `ApprovalRequest.expires_at` starts unset until the host stamps it. `EffectResult` is the data shape above, not a second independently stored status field. Reason: these defaults allow concise, pure effect construction and empty successful outcomes; this is an explicit proposal rather than a claim that the example block already supplied those defaults.

## Ownership conflicts requiring Mi's decision

The requested reassignments are applied: X9 belongs to **#12**; U24's invalid-resume case belongs to **#8**. No other owner or issue edge is changed.

- **U17 full execution order**, still **#3**: exercises real ledger/store **#4** and approvals/store **#5**, which come after #3. Its isolated pipeline-order and invalid-args tests no longer require those implementations.
- **U27**, still **#5**: pause/partial-resume needs **#8**, which is blocked by #5; its parallel-child variant additionally needs sibling ticket **#6**.
- **U28**, still **#5**: host expiry and recorded-decision resume need **#8**, which is blocked by #5.
- **U22**, still **#11**: golden paths are observed through `RecordingObserver`/callbacks **#10**; #10 is not a blocker of #11.

These tests retain their existing strict-xfail owners and behavior. Mi must reassign the integration cases or change issue edges before claiming every ticket can turn its tests green independently. The O1 crash case instead uses a small scripted brain, removing its former dependencies on skills, AG-UI and the tool-loop brain; O1/R2 crash cases live under `tests/crash` so the required local crash command includes them.

`prd.md`, `docs/test-plan.md`, and issue dependencies are unchanged.
