# The run API in a server process (J4)

M2a's "a run as a service" (S1, S2, K10, ADR 0081, ADR 0082): the FastAPI app from `server.app.create_app` over a LangGraph Harness, run under uvicorn in its own process and driven over HTTP only. It proves what the in-process tests can't: the outbox stream, the pause and the cancel all survive the server process being killed (SIGKILL) and started again.

## Sub-features

- Start a run (`POST /threads`, `POST /threads/{id}/runs`) and stream it as SSE from the outbox, each event's id its sequence number.
- A steer (`POST .../input`) sent while the run's tool holds reaches the next model call, once (K10, #177).
- The pause comes out as `RUN_FINISHED` with `Interrupt`s. `POST .../resume` accepts the A2UI card's approve action and the run finishes.
- A stream dropped half way is resumed with `Last-Event-ID`: every event once, across both segments.
- A second run starts fresh on the same thread with `fresh: true`, skipping the first run's state while keeping its record. Cancelled mid-tool (`POST .../cancel`), it lets the tool finish and ends `stopped`.
- The server is killed and restarted while the first run is paused, after it finishes and after the cancel.

## How to get to it (user POV)

- `create_app(harness, auth=Authenticator(oidc=..., keys=...))` and serve it with any ASGI server; the journey's server is `python -m tests.server_app <folder> journey <port>`, which trusts the test headers `X-Test-User` and `X-Test-Tenant` unless `HARNESS_TEST_OIDC` holds an `OIDCConfig`.
- Its `hold` tool waits until `<folder>/open` exists, so the journey can act mid-tool.

## Driving it with verify.py

- `$V drive server` (variant `sqlite`). verify.py starts, kills and restarts the server; each HTTP step is `drive.py server sqlite <scratch> <op> <url> ...` in a fresh process.
- Evidence: `scratch/server/server.log`, `executions.log` (each model and tool execution) and `model.jsonl` (what each model call was shown).

## Status

Added in #174 (M2a T0) and enabled by #179. A2 uses signed OIDC tokens in process. J4 uses the journey server's test headers over a real connection.
