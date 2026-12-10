"""Tracing (P4, ADR 0047): the one module that imports OpenTelemetry.

`OpenTelemetryObserver` writes the harness's spans to the tracer provider it is
given; metadata only by default, and `content=True` adds prompts, responses,
tool arguments and tool results. `HarnessSpanProcessor` adds `harness.*`
attributes to Pydantic AI's model spans as they start.
"""

from opentelemetry.sdk.trace import SpanProcessor, TracerProvider

from kernel.observer import Observer


class OpenTelemetryObserver(Observer):
    def __init__(self, tracer_provider: TracerProvider, *, content: bool = False):
        raise NotImplementedError("#101: OpenTelemetryObserver")


class HarnessSpanProcessor(SpanProcessor):
    def __init__(self) -> None:
        raise NotImplementedError("#101: HarnessSpanProcessor")
