# 0049 · Run context saved at run start, and secrets looked up at use

Status: proposed for Mi's review in the M1b spec PR, 2026-12-10 (M1b grilling)

- `RunContext` (`kernel/context.py`) holds `user_id`, `tenant_id`, `budget_usd`, a `credentials` handle, and `permissions` and `memory_scope` as empty typed fields for M2 and M3. Reason: the fields exist now, so M2 and M3 fill them without a migration.
- The run context is saved at run start with the run id, read back on every resume and given unchanged to every sub-agent. Reason: a resumed run must act for the same user and tenant it started for.
- Tools see it as `ToolContext.run_context`, observers as `RunInfo.context`. Reason: these are the ports that act for a user or report on one.
- `budget_usd` is one more cost cap: K11 applies the tightest of the agent's, the run's and the context's caps. This is F8's M1b part. Reason: a per-user or per-tenant budget needs no second enforcement path; spend stores per day and month stay in M3.
- A `CredentialResolver` looks up a secret by handle and name at the moment of use, inside the durable step; `ToolContext.secret(name)` calls it. `EnvCredentials` (`ports/credentials.py`) reads environment variables, which `doppler run` fills. Reason: a secret that is never held can't leak into state.
- A secret is never stored, recorded, traced or shown to the model; only the handle is saved. Reason: checkpoints, recordings and traces outlive the run and leave its trust boundary.
- A missing secret raises `CredentialMissing`, which the tool step returns as a `permanent` failure naming the handle and the name. Reason: retrying won't create a credential, and the model can tell the user what is missing.
- Without a context, a run gets `RunContext()`: no user, tenant, budget or credentials. Reason: local runs and existing callers keep working, and no made-up tenant is ever written.

Open edges: the M2 credentials broker (S4) implements the same protocol.
