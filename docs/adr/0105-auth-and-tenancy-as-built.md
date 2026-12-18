# 0105 · Auth and tenancy as built: PyJWT, hashed keys, thread owners, an audit middleware

Status: proposed for Mi's review in the #176 PR, 2026-12-17

ADR 0083 decided company OIDC, per-user API keys, tenant-scoped stores and an audit line per request. This records how #176 builds them.

- Tokens are verified with PyJWT 2.15.1 (`jwt.PyJWKClient`, `jwt.decode`), not Authlib. Reason: it was already in the lock through `mcp`, its JWKS client caches the key set and fetches it again for an unknown key id (rotation), and it is one small library where Authlib would be a second JOSE stack.
- `jwt.decode` gets the configured issuer and audience, requires `exp`, `iss` and `aud`, and accepts only asymmetric algorithms (`RS256` and `ES256` by default); the user and tenant claims (`sub`, `tenant`) must be non-empty strings. Reason: no `none`, no HMAC keyed by a public key, and a token with no tenant can't name one by omission.
- The JWKS refetch cooldown is a setting, 0 by default. Reason: PyJWT's 30-second default refuses a freshly rotated key for half a minute; a deployment that wants to bound refetches for made-up key ids sets it (rate limits belong at the gateway, which every 401 already reaches).
- A request with an `Authorization` header is judged by it alone; otherwise `X-API-Key`. Reason: a bad token never falls back to a key, so two credentials never combine.
- An API key is `hk_` and 32 random bytes; the store keeps its SHA-256 digest, the user, tenant and times, and finds a key by digest. Reason: a 256-bit random key needs no slow hash, and a digest lookup is one indexed read.
- A thread belongs to its owner tenant (`threads`, `Backend.owners`): set by `POST /threads`, or by the first run started on an unowned thread id, never changed. Every route on a thread checks it first, so another tenant's thread, or one nobody owns, is a 404. Reason: one check before any route logic, and the same 404 as a thread that doesn't exist.
- Every table a run writes gains `tenant_id` (17 `ADD COLUMN` changes after the `threads`, `api_keys` and `audit` tables, numbered migrations on both backends). Each INSERT fills it from its thread's owner in the same statement (`(SELECT tenant_id FROM threads WHERE thread_id = ?)`); the outbox takes the thread from its key, the ledger from its `ledger_scopes` row, a sandbox from the thread `track` is now given. Reason: the stores never see the run context, and threading it through every store and the kernel would be a kernel change for a value the thread already decides. Triggers would do the same, but DB9's unit test keeps each SQLite change one statement with no `;`.
- Rows of a thread nobody owns (a run started outside the server) carry no tenant. Reason: only the server knows tenants in M2a; such a thread is invisible to every tenant over HTTP.
- The run API's outbox reads also filter by the caller's tenant (`Outbox.thread(..., tenant_id=)`). Reason: ADR 0083's "every query filters by it", so a route that missed the owner check would still read nothing.
- The audit line is written by an ASGI middleware when the response starts (or as a 500 when none does): caller and tenant from the verified caller, the route template, the path's ids, the status, and for a resume the ids it answered. A line that fails to write is logged and the response still goes out. Reason: one place covers every route, refusals included, and a write after the action can't undo it.
- The lifespan closes the harness (and its pool) after it stops waiting for its run tasks (#197). Reason: ADR 0101's open edge.

Open edges: API keys are made and revoked through `server.auth.api_keys(...)` only, with no route or `just` recipe yet (#214); the outbox's tenant filter scans like its thread prefix (#193).
