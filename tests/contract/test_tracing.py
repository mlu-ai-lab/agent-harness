"""P4, O1 (M1b part) and O2 (M1b): tracing through `ports/otel.py` (ADR 0047).

One fixed run on LangGraph, through `PydanticAIModel` over a Pydantic AI
`FunctionModel` (no network): the lead calls a read tool, a sub-agent and an
approval-gated write tool in one turn, pauses for the approval, and finishes
after it. Pydantic AI writes the model spans; `HarnessSpanProcessor` adds the
`harness.*` attributes to them; `OpenTelemetryObserver` writes the rest.
"""

import json
from pathlib import Path

import pytest
from pydantic_ai.messages import (
    ModelResponse,
    RequestUsage,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from agents.harness import Harness
from agents.tools import tool
from kernel.ports import Finished, Paused
from ports.model import PydanticAIModel
from tests.support import span_capture, stub_xfail

GOLDEN = Path(__file__).with_name("spans") / "p4_run.json"
MODEL = "claude-sonnet-4-5"
TASK = "Why did signups drop? SENTINEL-PROMPT"
LEAD = """---
description: Investigates
tools: [lookup, publish]
delegates: [helper]
---
You investigate.
"""
HELPER = """---
description: Checks data quality
---
You check data quality.
"""


@tool
def lookup(metric: str) -> str:
    """Look up how a metric moved."""
    return "SENTINEL-RESULT paid search -41%"


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a report."""
    return "published"


class Script:
    """Each agent's replies, chosen by its tools and the results it has seen."""

    def __call__(self, messages, info: AgentInfo) -> ModelResponse:
        returned = [
            p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)
        ]
        lead = any(t.name == "ask_helper" for t in info.function_tools)
        if lead and not returned:
            calls = [
                ToolCallPart("lookup", {"metric": "SENTINEL-ARGS"}, tool_call_id="c1"),
                ToolCallPart(
                    "ask_helper", {"task": "Check the data."}, tool_call_id="c2"
                ),
                ToolCallPart("publish", {"text": "draft"}, tool_call_id="c3"),
            ]
        else:
            answer = "SENTINEL-RESPONSE done" if lead else "The data is clean."
            calls = [
                ToolCallPart("final_answer", {"answer": answer}, tool_call_id="c9")
            ]
        return ModelResponse(
            parts=calls,
            usage=RequestUsage(input_tokens=100, output_tokens=20),
            finish_reason="tool_call",
        )


def agents(tmp_path):
    folder = tmp_path / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "lead.md").write_text(LEAD)
    (folder / "helper.md").write_text(HELPER)
    return folder


async def traced_run(tmp_path, capture, *, content=False, provider=None):
    """The fixed run: start, pause for the approval, approve in a new Harness."""
    from ports.otel import HarnessSpanProcessor, OpenTelemetryObserver

    provider = provider or capture.provider
    provider.add_span_processor(HarnessSpanProcessor())

    def build():
        model = PydanticAIModel(
            FunctionModel(Script(), model_name=MODEL), instrument=provider
        )
        return Harness.from_dir(
            agents(tmp_path),
            model=model,
            tools=[lookup, publish],
            runtime="langgraph",
            home=tmp_path / "home",
            observers=[OpenTelemetryObserver(provider, content=content)],
        )

    paused = await build().run("lead", TASK, thread="t1")
    assert isinstance(paused, Paused)
    [request] = paused.requests
    done = await build().resume(
        paused, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.status == "done"
    return done


def tree(spans):
    """Span names, parent links and attribute keys, as a tree; siblings sorted."""
    by_parent: dict[str | None, list[dict]] = {}
    for span in spans:
        by_parent.setdefault(span["parent_id"], []).append(span)

    def node(span):
        children = [node(c) for c in by_parent.get(span["span_id"], [])]
        return {
            "name": span["name"],
            "attributes": sorted(span["attributes"]),
            "children": sorted(children, key=lambda c: json.dumps(c, sort_keys=True)),
        }

    return [node(root) for root in by_parent.get(None, [])]


@stub_xfail("#101")
async def test_P4_span_tree_equals_the_pinned_file(tmp_path, span_exporter):
    await traced_run(tmp_path, span_exporter)
    spans = span_exporter.spans()
    assert len({s["trace_id"] for s in spans}) == 1  # one trace across the pause
    assert tree(spans) == json.loads(GOLDEN.read_text())


def by_name(spans, name):
    return [s for s in spans if s["name"] == name]


@stub_xfail("#101")
async def test_O1_otel_spans_carry_genai_and_harness_attributes(
    tmp_path, span_exporter
):
    done = await traced_run(tmp_path, span_exporter)
    spans = span_exporter.spans()
    common = {"harness.thread_id": "t1", "harness.run_id": done.run_id}
    [lead] = by_name(spans, "invoke_agent lead")
    [helper] = by_name(spans, "invoke_agent helper")
    assert lead["attributes"] | common == lead["attributes"]
    assert lead["attributes"]["gen_ai.agent.name"] == "lead"
    assert helper["attributes"]["harness.effect_path"] == ["agent:0.1"]
    assert helper["parent_id"] == lead["span_id"]
    [tool_span] = by_name(spans, "execute_tool lookup")
    assert (
        tool_span["attributes"]
        | common
        | {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "lookup",
            "gen_ai.tool.call.id": "c1",
            "harness.effect_path": ["tool:0.0"],
            "harness.attempt": 1,
        }
        == tool_span["attributes"]
    )
    # Pydantic AI's model spans, given harness.* by the span processor.
    chats = by_name(spans, f"chat {MODEL}")
    assert len(chats) == 3
    paths = sorted(c["attributes"]["harness.effect_path"] for c in chats)
    assert paths == [["agent:0.1", "llm:0"], ["llm:0"], ["llm:1"]]
    for chat in chats:
        assert chat["attributes"] | common == chat["attributes"]
        assert chat["attributes"]["harness.attempt"] == 1
        assert chat["attributes"]["gen_ai.operation.name"] == "chat"
    # A human wait: requested and resolved share the approval id.
    [asked] = by_name(spans, "approval.requested")
    [resolved] = by_name(spans, "approval.resolved")
    approval_id = asked["attributes"]["harness.approval_id"]
    assert resolved["attributes"]["harness.approval_id"] == approval_id
    assert asked["parent_id"] == resolved["parent_id"] == lead["span_id"]


class Raising:
    """A span exporter that fails on every export."""

    def export(self, spans):
        raise RuntimeError("exporter down")

    def shutdown(self):
        pass

    def force_flush(self, timeout_millis=30000):
        return True


@stub_xfail("#101")
async def test_O1_a_raising_exporter_changes_nothing(tmp_path, span_exporter):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    broken = TracerProvider()
    broken.add_span_processor(SimpleSpanProcessor(Raising()))
    traced = await traced_run(tmp_path / "broken", span_exporter, provider=broken)
    plain = await traced_run(tmp_path / "plain", span_capture())
    assert traced.result == plain.result


SENTINELS = ["SENTINEL-PROMPT", "SENTINEL-RESPONSE", "SENTINEL-ARGS", "SENTINEL-RESULT"]


@stub_xfail("#101")
@pytest.mark.parametrize("content", [False, True], ids=["default", "content_on"])
async def test_O2_content_only_when_asked(tmp_path, span_exporter, content):
    await traced_run(tmp_path, span_exporter, content=content)
    exported = json.dumps(span_exporter.spans())
    found = [s for s in SENTINELS if s in exported]
    assert found == (SENTINELS if content else [])
