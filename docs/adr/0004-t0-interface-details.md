# 0004 · Concrete M0 test boundaries

Status: proposed for Mi's review in T0, 2026-10-27

The PRD fixes the public module names and selected signatures but leaves constructor and store details unstated. T0 makes those details explicit below so independent implementation tickets can use one interface. These are interface stubs, not production implementations. The signatures printed in the PRD remain unchanged.

- Data contracts are constructible Pydantic models. Operations raise `NotImplementedError`; exception constructors only retain their error data. Reason: tests must reach a missing operation rather than fail on imports or fixture setup.
- Hosts receive a registry and injected model, tool, human, sink, validator, pinner, attempts and observers, plus a database path. `PlainHost` uses its human inline; `LangGraphHost` pauses. Reason: every external operation and crash is controlled at a port, without production test hooks.
- `Runtime.llm/tool/agent` synchronously register an effect and return an awaitable; `ask` receives the batch's collected human effects. Reason: ordered starts and one aggregated pause must coexist with concurrent siblings.
- `SQLite{Ledger,Approval,Pin,Outbox,Attempt}Store(path)` share one database file. Their protocols expose get/start/finish/clear, get/put, append/read and increment as appropriate. `Outbox.read(after)` returns ordered event JSON, excluding keys and sequence metadata. Reason: tests inspect persisted behavior through ports rather than private tables.
- A `RunScope` stores a tuple of positional effect ids. The idempotency hash uses UTF-8 compact JSON `[thread_id, run_id, [effect_ids...]]` with `ensure_ascii=False`. Reason: the PRD requires SHA-256 of the scope but leaves byte encoding unspecified; an unambiguous encoding prevents scope collisions.
- `SkillLibrary.snapshot(names)` returns `Pins`; `read(pins, name, file)` returns pinned text. Skill errors may be raised during parsing or returned by `validate`. `Prompts.files` maps POSIX relative paths to text; `Prompts.hash` is the content hash. Reason: tests need observable pin and prompt results without choosing storage internals.
- `RecordingObserver.records` is an ordered list of JSON records with `kind`, and callback arguments under their parameter names (`ctx`, `effect`, `result`, `usage`, `request`, `decision`, `run`, `outcome`). Reason: tests need a durable-independent view of the public callbacks.
- Expected failures specify `raises=NotImplementedError` as well as `strict=True` and the owning issue. G1–G4 are ordinary source checks, as issue #1 explicitly requires. Reason: an assertion, import, signature or subprocess error must fail CI instead of becoming an expected failure.

No changes are made to `prd.md` or `docs/test-plan.md`. Mi should review these unspecified interface details with the tests before implementations depend on them.
