"""Trace redaction (F6, #165) past O3: errors, and a model span's exception."""

import contextlib

from pydantic_ai.messages import ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel

from agents.harness import Harness
from agents.tools import tool
from ports.model import PydanticAIModel
from ports.otel import HarnessSpanProcessor, OpenTelemetryObserver

SECRET = "ghp_SENTINEL0a1b2c3d4e5f6g7h8i9j0k1l2m3n4"
LEAD = "---\ndescription: Looks up\ntools: [lookup]\n---\nYou look up.\n"


class Masks:
    def redact(self, text: str) -> str:
        return text.replace(SECRET, "[redacted]")


@tool
def lookup(owner: str) -> str:
    """Look up an owner."""
    raise RuntimeError(f"token {SECRET} refused")


def exported(capture):
    """Every exported string: attributes, events, status descriptions."""
    texts = []
    for span in capture.exporter.get_finished_spans():
        texts.append(str(dict(span.attributes or {})))
        texts += [str(dict(e.attributes or {})) for e in span.events]
        texts.append(str(span.status.description))
    return "\n".join(texts)


async def traced(tmp_path, capture, script, redactor):
    capture.provider.add_span_processor(HarnessSpanProcessor())
    folder = tmp_path / "agents"
    folder.mkdir(parents=True)
    (folder / "lead.md").write_text(LEAD)
    model = PydanticAIModel(
        FunctionModel(script, model_name="claude-sonnet-4-5"),
        instrument=capture.provider,
    )
    observer = OpenTelemetryObserver(capture.provider, content=True, redactor=redactor)
    harness = Harness.from_dir(
        folder,
        model=model,
        tools=[lookup],
        home=tmp_path / "home",
        observers=[observer],
    )
    # A model failure fails the run; its spans still export.
    with contextlib.suppress(Exception):
        await harness.run("lead", "Who owns it?", thread="t1")
    return exported(capture)


def calls_lookup(messages, info: AgentInfo) -> ModelResponse:
    from pydantic_ai.messages import ToolCallPart, ToolReturnPart

    if any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts):
        return ModelResponse(
            parts=[ToolCallPart("final_answer", {"answer": "no"}, tool_call_id="c2")]
        )
    return ModelResponse(
        parts=[ToolCallPart("lookup", {"owner": "x"}, tool_call_id="c1")]
    )


def fails(messages, info: AgentInfo) -> ModelResponse:
    raise ValueError(f"provider echoed {SECRET}")


async def test_a_tool_error_is_redacted_in_its_span_status(tmp_path, span_exporter):
    shown = await traced(tmp_path, span_exporter, calls_lookup, Masks())
    assert "refused" in shown and SECRET not in shown


async def test_a_model_spans_exception_is_redacted(tmp_path, span_exporter):
    shown = await traced(tmp_path, span_exporter, fails, Masks())
    assert "provider echoed" in shown and SECRET not in shown


async def test_without_a_redactor_the_same_content_is_exported(tmp_path, span_exporter):
    shown = await traced(tmp_path, span_exporter, fails, None)
    assert SECRET in shown
