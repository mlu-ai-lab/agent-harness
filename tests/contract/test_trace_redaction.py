"""O3 (building blocks, #165): trace content is redacted before export (F6, P4).

The fixed run of tests/contract/test_tracing.py's shape, through `PydanticAIModel`
over a `FunctionModel`, so Pydantic AI's model spans are exported too. The task,
a tool's arguments, its result and the answer each carry a sentinel from
`secret_sentinels`. The redactor is a test double: O3 checks that the observer
runs it over every piece of content, not which detectors it uses (H3 does).
"""

from pydantic_ai.messages import (
    ModelResponse,
    RequestUsage,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from agents.harness import Harness
from agents.tools import tool
from kernel.ports import Finished
from ports.model import PydanticAIModel
from tests.blocks import SecretSentinels
from tests.support import stub_xfail

SENTINELS = SecretSentinels()
LEAD = """---
description: Investigates
tools: [lookup]
---
You investigate.
"""


class SentinelRedactor:
    """Replaces each sentinel with a placeholder; counts its calls."""

    def __init__(self):
        self.calls = 0

    def redact(self, text: str) -> str:
        self.calls += 1
        for value in SENTINELS.values:
            text = text.replace(value, "[redacted]")
        return text


@tool
def lookup(owner: str) -> str:
    """Look up who owns a token."""
    return SENTINELS.text()


def script(messages, info: AgentInfo) -> ModelResponse:
    returned = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
    if not returned:
        calls = [
            ToolCallPart("lookup", {"owner": SENTINELS.personal}, tool_call_id="c1")
        ]
    else:
        answer = f"The token {SENTINELS.secret} is {SENTINELS.personal}'s."
        calls = [ToolCallPart("final_answer", {"answer": answer}, tool_call_id="c2")]
    return ModelResponse(
        parts=calls,
        usage=RequestUsage(input_tokens=100, output_tokens=20),
        finish_reason="tool_call",
    )


async def traced(tmp_path, capture, redactor):
    from ports.otel import HarnessSpanProcessor, OpenTelemetryObserver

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
    task = f"Who owns the token? Ask {SENTINELS.personal}."
    status = await harness.run("lead", task, thread="t1")
    assert isinstance(status, Finished) and status.result.status == "done"
    return capture.spans()


@stub_xfail("#165")
async def test_O3_trace_content_is_redacted_before_export(tmp_path, span_exporter):
    from tests.support import span_capture

    plain = await traced(tmp_path / "plain", span_capture(), None)
    found = SENTINELS.leaks(spans=plain)
    assert found == {"spans": list(SENTINELS.values)}  # no redactor: they appear
    redactor = SentinelRedactor()
    spans = await traced(tmp_path / "redacted", span_exporter, redactor)
    assert SENTINELS.leaks(spans=spans) == {}
    assert redactor.calls > 0
    assert "[redacted]" in str(spans)  # content is still exported, redacted
