**Trace content**:
Prompts, model responses, tool arguments and tool results on a span. Off by default, so spans carry metadata only; on only with `OpenTelemetryObserver(content=True)`, and redacted before export once the observer has a redactor (F6).
_Avoid_: payload, body
