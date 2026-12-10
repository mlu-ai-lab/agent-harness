# 0047 · Tracing: Langfuse in Docker for development, an in-memory exporter for tests, metadata only by default

Status: proposed for Mi's review in the M1b spec PR, 2026-12-10 (M1b grilling)

- `OpenTelemetryObserver` in `ports/otel.py` is the one module that imports OpenTelemetry. It writes spans to the tracer provider the caller gives it, which exports over OTLP/HTTP to the endpoint the environment names. Reason: invariant 18 and G2; any OTLP backend works without a code change.
- Development uses self-hosted Langfuse in Docker (`just langfuse`, a pinned version). Reason: traces stay on the developer's machine, with no account and no data leaving it.
- Tests use OpenTelemetry's in-memory span exporter (X8, P4, O1, O2). Reason: tests stay deterministic and need no running backend.
- The production backend is decided with M2. Reason: it depends on where the server is hosted, which M2 decides.
- Spans carry metadata only by default: names, ids, effect paths, attempts, models, token usage, cost and status. Prompts, responses, tool arguments and tool results are added only with `OpenTelemetryObserver(content=True)`. Reason: traces leave the run's own storage, so content must be an explicit choice.
- Until redaction (F6, M3) lands, opted-in content is exported as it is; opt in only in development. Reason: the grilling made content opt-in, and F6 isn't scheduled before M3.
- `PydanticAIModel(instrument=...)` passes a tracer provider to Pydantic AI's instrumentation for model `chat` spans; `ports/model.py` still imports no OpenTelemetry. Reason: P4 takes model spans from Pydantic AI, and G2 keeps OpenTelemetry in one module.

Open edges: choose the production tracing backend (M2).
