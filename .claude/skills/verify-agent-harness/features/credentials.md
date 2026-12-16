# Run context and credentials

A run carries a `RunContext` (who it acts for, and a credentials handle, never a secret). A tool asks `ctx.secret(name)` at use, and the harness's resolver answers inside the tool's durable step. The secret reaches no store, event, recording or model, and a replay never needs it (K6, ADR 0049, ADR 0055).

## Sub-features

- `credentials-plain`, `credentials-langgraph`: `run` with `RunContext(user_id="u-verify", credentials=CredentialsHandle(ref="user:verify"))` and `VERIFY_TOKEN` set (the default `EnvCredentials` reads it). `fetch` logs a hash of the secret and the run's user. `replay` runs in a fresh process with `VERIFY_TOKEN` empty, a model that raises and the same tools.
- Checks: the run finishes; `fetch` got the secret for user `u-verify`; no file in the data dir holds the secret's bytes; the replay gives the same result with no live call and needs no secret; no tool ran again.

## How to get to it (user POV)

- `async def fetch(ctx: ToolContext) -> str: token = await ctx.secret("API_TOKEN")`; `await harness.run(agent, task, context=RunContext(...))`.

## Driving it with verify.py

- Run `$V drive credentials`. Expect `PASS credentials.plain` and `PASS credentials.langgraph`.
- **Proof.** `evidence/credentials.<variant>/scratch/executions.log` holds the secret's hash, never the secret.

## Gotchas

- verify.py sets the secret itself (`VERIFY_TOKEN`); Doppler is not needed.
