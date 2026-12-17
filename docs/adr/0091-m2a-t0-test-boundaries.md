# 0091 · Concrete M2a test boundaries

Status: proposed for Mi's review in the M2a T0 PR (#174), 2026-12-17

`prd.md` section 7 "Public interface (M2)" fixes module paths, the routes and the new protocols, but leaves constructors, response shapes and a few read surfaces unstated. As ADR 0053 and ADR 0077 did, T0 records its choices here so the M2a tickets share one definition of done. Every new operation is a `NotImplementedError` stub naming its ticket, and every M2a test is `xfail(strict=True, raises=NotImplementedError, reason="#<ticket>")`.

## Stubs

- A changed signature raises only for a non-default value: `Host.start(timeout_s)`, `Harness.run(timeout_s)`, `make_agent(timeout_s)` and the agent-file key `timeout_s` (#177); `pool=` on every Postgres store, `PostgresThreadLock` and `LangGraphHost` (#110); an `MCPServer(oauth=True)` given to `MCPTools` (#103). Reason: M1b and building-blocks behaviour stays unchanged until each ticket lands.
- `NoActiveRun` lives in `kernel/ports.py` beside `Host`; `CANCELLED` and `TIMEOUT` in `kernel/agent.py` beside `COST_SPENT`. Reason: the Host protocol raises it, and the CLI maps the errors to reasons as it maps `COST_SPENT`.
- `contract/audit.py` (`AuditLine`, `AuditLog`) with `SQLiteAuditLog` and `PostgresAuditLog`, opened as `Backend(database).audit`, table `audit`. A line is `at`, `who`, `tenant_id`, `action` (the route's template, or `secret`), `thread_id`, `run_id`, `outcome` (the HTTP status code, or `found`/`missing`) and `detail`. Reason: the server (S3) and the broker in `ports/` (S4) both write lines, and retention (S9) keeps them, so the protocol sits in `contract/`.
- `Backend(database).inbox` opens `SQLiteInboxStore` or `PostgresInboxStore`. Reason: the host finds every store there.
- Each backend's migrations are a function, `contract.sqlite.migrations()` and `ports.postgres.migrations()`, numbered from 1 with no gaps; `harness_migrations` has a column `v`; `migrate` takes an autocommit connection. Reason: a stub constant can't raise, and DB9 reads the version table.
- `ports/secrets.py`: a `SecretStore` protocol (`read(path) -> str | None`) and `SecretManagerCredentials(store, *, template, audit=None)`, which the three named resolvers extend. A handle ref is `<kind>:<id>`; the template's fields are `{kind}`, `{id}` and `{name}`; the defaults are `{kind}-{id}-{name}` (Google), `{kind}/{id}/{name}` (AWS) and `{kind}_{id}_{name}` upper-cased (Doppler). No handle is `CredentialMissing`. Reason: `fake_secret_manager` is a backend "that serves secrets by path", and the three adapters share everything but the read.
- MCP OAuth: `MCPServer.oauth`, and `MCPTokens(database, *, server, user_id, tenant_id, key)`, the mcp SDK's `TokenStorage`, encrypted with the tenant token key: the secret `TOKEN_KEY` (`MCP_TOKEN_KEY`, a Fernet key) for the handle `tenant:<id>`. Another tenant's key reads `None`; the time tokens were set is kept with them. Reason: the SDK refreshes through its storage, and a resumed process must know a stored token expired.
- `ports.langfuse.send_score(*, trace_id, name, value, comment=None)`; a feedback sends `rating` and one score per label with value 1. Reason: Langfuse scores are a name and a value.
- `server.app.create_app(harness, *, auth, scores=None)`. `auth` is the `server.auth.Auth` protocol (`authenticate(headers) -> Caller`, raising `Unauthorized`, a 401); `Authenticator(oidc=OIDCVerifier(OIDCConfig), keys=api_keys(database))` is the real one. `OIDCConfig` reads the user from `sub` and the tenant from `tenant` by default; an API key comes in `X-API-Key`, Agent Server's header. Reason: the run API's tests (#175) can use a test `Auth` and not wait on #176.
- `agents.cli.resume(argv, *, model=None)` is `just resume`, beside `main`; the recipe calls it with `python -c`, so an agent named `resume` still works with `just run`. It takes `just run`'s `--tools`, `--model` and `--runtime`. Reason: M2b adds `inspect`, `fork` and `retention` the same way.

## Read surfaces the tests need

- `POST /threads` returns `{thread_id}`; starting a run returns `{run_id, status}`, and resuming returns the same; a status is `running`, `paused`, `done`, `stopped` or `failed`. Listing returns `[{run_id, agent, status, ...}]`, oldest first. An unknown agent is a 422. Reason: a client waits by listing.
- The SSE stream sends `id` (the outbox sequence number), `event` (the AG-UI type) and `data` (the event's JSON), every event of the run after `Last-Event-ID`, and ends once the run is paused or over. Reason: a pause can last a week, so a stream that stays open would hang a client, and an in-process client only sees a stream once it ends.
- Resume takes `{answers: {id: fields}}` or AG-UI's `{resume: [ResumeEntry]}`; the approver or answerer recorded is the caller's user id, whatever the body says. An answer that doesn't validate, or an id not open in the pause, is a 422 with nothing applied. Input to a thread with no unfinished run is a 409. Reason: the shell's rule (D3), for HTTP.
- Feedback lists `[{rating, labels, comment, user_id, at}]`, oldest first.
- Every table but LangGraph's own, `harness_migrations` and `thread_fences` has a `tenant_id` column (U63). Reason: "every store row carries its tenant"; a fence token names a thread, not a run's content.
- A string message reaches a tool-loop brain's model as a user text message. The per-model-call timeout is `CallLLM.settings["timeout_s"]`. Reason: section 7 names neither.
- `just resume`'s `--answers` maps ids to a Decision's `approved` and `message` or a Choice's fields; the CLI fills `args_hash` from the pause. A question appears in `just run --json`'s `requests` with its `question_id`. Reason: a shell user never sees an arguments hash.

## Test choices

- U59 trusts the kit's test headers (`HeaderAuth`). U62, U63, U66 and A2 verify `fake_oidc`'s tokens.
- A route another ticket builds is checked once it exists: `require_route` raises that ticket's `NotImplementedError` until then (U63's inspect and fork legs, #51).
- A tool step reports what its tool raised as the tool's failure, and `just run` reports a setup error as a failed run, so each test hits a stub directly before it goes through either (U61's CLI case, U64, U65, X18's stub file).
- A held model call nothing drops raises `NeverDropped`, a `NotImplementedError`, after 8 seconds, so K10's tests fail for the stub's reason rather than hang.
- `previous_schema` is origin/main at 6c1eb88: no release is tagged yet. Its dumps are in `tests/contract/schemas/previous/`.
- DB10's pool connects through its own connection class with LangGraph's settings (`autocommit`, `prepare_threshold=0`); every other way to connect is forbidden while a test watches.
- X18 makes its tool the other sender, and kills at `x18.after_steer`, `x18.after_cancel` and `before_llm:/llm:1` (in its test model, before anything is logged).
- The fake MCP server gains an OAuth mode: a bearer check and a refresh-token endpoint at `/token`, where the SDK looks without metadata.
- SM1 reads fixed secrets Mi creates (#187) and is skipped while each backend's credentials are unset.
- J4 runs `tests/server_app.py` under uvicorn with the test headers, on SQLite; its `hold` tool waits for a file.
- `fastapi` 0.168.1 is a runtime dependency (the stubs import it); `httpx`, `pyjwt[crypto]` and `uvicorn`, already in the lock through `mcp`, are pinned in the dev group for the kit. #176 still picks Authlib or PyJWT for production.

Open edges: #187 (SM1's fixed secrets).
