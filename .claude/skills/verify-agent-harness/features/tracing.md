# Tracing: one trace per run

`OpenTelemetryObserver` exports an `invoke_agent` span per agent, an `execute_tool` span per tool call and two point spans per approval, all in one trace per run, even when a pause splits the run across processes. Task text and secrets stay out of spans unless content is turned on (P4, ADR 0047, ADR 0061).

## Sub-features

- `tracing-sqlite`, `tracing-postgres`: the `postgres` journey's `lead.md` on LangGraphHost. `start` pauses on the approval and `resume` finishes, each in its own process, each exporting spans to `scratch/spans.jsonl` as they end. `spans` reads them back.
- Checks: exactly `invoke_agent lead`, `execute_tool fetch`, `execute_tool publish`, `approval.requested` and `approval.resolved`; one trace id across both processes; every span but the lead's hangs off the lead's span; no span holds the task text or the secret.

## How to get to it (user POV)

- `Harness(..., observers=[OpenTelemetryObserver(tracer_provider)])`; `just langfuse` for a local Langfuse.

## Driving it with verify.py

Preconditions:

- For `postgres`: `just postgres` and `TEST_DATABASE_URL`.

- Run `$V drive tracing`. Expect `PASS tracing.sqlite` and `PASS tracing.postgres`.
- **Proof.** `evidence/tracing.<variant>/scratch/spans.jsonl`, one JSON span per line.

## Gotchas

- The scripted model makes no `chat` spans: those come from Pydantic AI's instrumentation in `PydanticAIModel` and are covered by `tests/unit/test_otel.py`.
