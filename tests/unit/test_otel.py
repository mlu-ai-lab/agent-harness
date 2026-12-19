"""#101 (P4, O1, O2): the OpenTelemetry adapter, the trace metadata hosts keep
for it (`AgentSpan`) and Pydantic AI's model spans through `PydanticAIModel`."""

import json
import re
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
from contract.observer import (
    AgentSpan,
    AgentSpans,
    Observers,
    RunInfo,
)
from contract.version import VersionStamp
from kernel.agent import Registry
from kernel.effects import CallTool, EffectResult, ToolCall
from kernel.ids import RunScope
from kernel.observer import EffectContext
from kernel.ports import Finished, ModelRequest, Paused
from ports.model import TRACE_CONTENT, PydanticAIModel
from ports.otel import HarnessSpanProcessor, OpenTelemetryObserver
from ports.recording_observer import RecordingObserver
from runtimes.plain import PlainHost
from runtimes.wiring import derived_trace_id
from tests.support import ScriptedModel, Tools, span_capture

ROOT = Path(__file__).resolve().parents[2]
MODEL = "scripted-model"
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
    return f"RESULT-{metric}"


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a report."""
    return "published"


def script(*, publish_too=False):
    """The lead calls `lookup` and its helper in one turn, then finishes."""

    def reply(messages, info: AgentInfo) -> ModelResponse:
        lead = any(t.name == "ask_helper" for t in info.function_tools)
        answered = any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts)
        if lead and not answered:
            calls = [
                ToolCallPart("lookup", {"metric": "ARGS-signups"}, tool_call_id="c1"),
                ToolCallPart("ask_helper", {"task": "Check."}, tool_call_id="c2"),
            ]
            if publish_too:
                calls.append(ToolCallPart("publish", {"text": "x"}, tool_call_id="c3"))
        else:
            answer = "ANSWER-lead" if lead else "clean"
            calls = [
                ToolCallPart("final_answer", {"answer": answer}, tool_call_id="c9")
            ]
        return ModelResponse(
            parts=calls, usage=RequestUsage(input_tokens=10, output_tokens=2)
        )

    return reply


class Spans(RecordingObserver, AgentSpans):
    """Every `agent_span` call a host makes."""

    def __init__(self):
        super().__init__()
        self.calls: list[tuple[RunScope, AgentSpan, VersionStamp]] = []

    def agent_span(self, scope, span, stamp):
        self.calls.append((scope, span, stamp))

    def by_path(self):
        return {scope.path: span for scope, span, _ in self.calls}


def harness(
    tmp_path, provider, *, runtime, content=False, observers=(), **script_options
):
    folder = tmp_path / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "lead.md").write_text(LEAD)
    (folder / "helper.md").write_text(HELPER)
    model = PydanticAIModel(
        FunctionModel(script(**script_options), model_name=MODEL), instrument=provider
    )
    return Harness.from_dir(
        folder,
        model=model,
        tools=[lookup, publish],
        runtime=runtime,
        home=tmp_path / "home",
        observers=[OpenTelemetryObserver(provider, content=content), *observers],
    )


def capture():
    spans = span_capture()
    spans.provider.add_span_processor(HarnessSpanProcessor())
    return spans


def named(spans, prefix):
    return [s for s in spans if s["name"].startswith(prefix)]


# The kernel's fan-out


def test_agent_span_reaches_only_observers_that_take_it_and_errors_are_dropped():
    class Raising(AgentSpans):
        def agent_span(self, scope, span, stamp):
            raise RuntimeError("down")

    class Plain:
        pass

    seen = Spans()
    scope = RunScope(thread_id="t", run_id="r", path=("agent:0.1",))
    span = AgentSpan(trace_id="1" * 32, span_id="2" * 16, started_at=5)
    stamp = VersionStamp.model_validate(
        {"agent": "a", "prompt_hash": "h", "model": None, "tool_schemas": {}}
        | {"skills": {}, "state_version": 1}
    )
    Observers([Raising(), Plain(), seen]).agent_span(scope, span, stamp)
    [(got_scope, got_span, got_stamp)] = seen.calls
    assert (got_scope, got_span, got_stamp) == (scope, span, stamp)


def test_agent_span_ids_are_hex_and_nonzero():
    with pytest.raises(ValueError):
        AgentSpan(trace_id="0" * 32, span_id="2" * 16, started_at=1)
    with pytest.raises(ValueError):
        AgentSpan(trace_id="1" * 32, span_id="xyz", started_at=1)


# Hosts: trace id at run start, each agent's span allocated in its version step


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_hosts_report_every_agent_span_under_one_trace(tmp_path, runtime):
    spans, seen = capture(), Spans()
    done = await harness(
        tmp_path, spans.provider, runtime=runtime, observers=[seen]
    ).run("lead", "Why?", thread="t1")
    assert isinstance(done, Finished)
    by_path = seen.by_path()
    assert set(by_path) == {(), ("agent:0.1",)}
    assert len({s.trace_id for s in by_path.values()}) == 1
    assert by_path[()].span_id != by_path[("agent:0.1",)].span_id
    assert by_path[()].started_at <= by_path[("agent:0.1",)].started_at
    [stamp] = {stamp.agent for scope, _, stamp in seen.calls if scope.path == ()}
    assert stamp == "lead"


async def test_langgraph_keeps_the_trace_and_agent_spans_across_a_pause(tmp_path):
    spans = capture()
    first, second = Spans(), Spans()

    def build(seen):
        options = {"observers": [seen], "publish_too": True}
        return harness(tmp_path, spans.provider, runtime="langgraph", **options)

    paused = await build(first).run("lead", "Why?", thread="t1")
    assert isinstance(paused, Paused)
    [request] = paused.requests
    done = await build(second).resume(
        paused, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished)
    # The resumed process reads the root's span back; the finished helper's
    # step is replayed, so it isn't reported again.
    assert second.by_path() == {(): first.by_path()[()]}
    exported = spans.spans()
    assert len({s["trace_id"] for s in exported}) == 1
    [root] = named(exported, "invoke_agent lead")
    assert root["span_id"] == first.by_path()[()].span_id
    assert root["trace_id"] == first.by_path()[()].trace_id


def test_an_agent_saved_before_101_gets_a_span_derived_from_its_path():
    host = PlainHost(
        Registry(agents={}, run_step_budget=5), model=ScriptedModel({}), tools=Tools()
    )
    scope = RunScope(thread_id="t", run_id="r", path=("agent:0.1",))
    old, again = host._span(scope, None), host._span(scope, {"span_id": "garbage"})
    assert old.trace_id == again.trace_id == derived_trace_id("r")
    assert old.span_id == again.span_id  # the same in every process
    assert host._span(scope.model_copy(update={"path": ()}), None).span_id != (
        old.span_id
    )


# The observer's spans


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_one_coherent_trace_on_either_host(tmp_path, runtime):
    spans = capture()
    done = await harness(tmp_path, spans.provider, runtime=runtime).run(
        "lead", "Why?", thread="t1"
    )
    assert isinstance(done, Finished)
    exported = spans.spans()
    assert len({s["trace_id"] for s in exported}) == 1
    [lead] = named(exported, "invoke_agent lead")
    [helper] = named(exported, "invoke_agent helper")
    [lookup_span] = named(exported, "execute_tool lookup")
    chats = named(exported, "chat ")
    assert lead["parent_id"] is None
    assert helper["parent_id"] == lead["span_id"]
    assert lookup_span["parent_id"] == lead["span_id"]
    parents = sorted(
        (tuple(c["attributes"]["harness.effect_path"]), c["parent_id"]) for c in chats
    )
    assert parents == [
        (("agent:0.1", "llm:0"), helper["span_id"]),
        (("llm:0",), lead["span_id"]),
        (("llm:1",), lead["span_id"]),
    ]
    assert lead["attributes"]["harness.effect_path"] == []
    stamp = json.loads(lead["attributes"]["harness.version_stamp"])
    assert stamp["agent"] == "lead"
    assert lead["attributes"]["harness.prompt_hash"] == stamp["prompt_hash"]


async def test_content_is_off_by_default_and_on_when_asked(tmp_path):
    off, on = capture(), capture()
    await harness(tmp_path / "off", off.provider, runtime="plain").run("lead", "TASK-x")
    await harness(tmp_path / "on", on.provider, runtime="plain", content=True).run(
        "lead", "TASK-x"
    )
    sentinels = ["TASK-x", "ANSWER-lead", "ARGS-signups", "RESULT-ARGS-signups"]
    assert [s for s in sentinels if s in json.dumps(off.spans())] == []
    shown = json.dumps(on.spans())
    assert [s for s in sentinels if s in shown] == sentinels
    [tool_span] = named(on.spans(), "execute_tool lookup")
    assert json.loads(tool_span["attributes"]["gen_ai.tool.call.arguments"]) == {
        "metric": "ARGS-signups"
    }


async def test_a_failed_tool_span_carries_its_kind_not_its_message(tmp_path):
    @tool(name="lookup")
    def broken(metric: str) -> str:
        """Look up how a metric moved."""
        raise ValueError(f"SECRET-{metric}")

    spans = capture()
    folder = tmp_path / "agents"
    folder.mkdir()
    lead = LEAD.replace(", publish", "").replace("delegates: [helper]\n", "")
    (folder / "lead.md").write_text(lead)

    def reply(messages, info):
        call = (
            ToolCallPart("lookup", {"metric": "m"}, tool_call_id="c1")
            if not any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts)
            else ToolCallPart("final_answer", {"answer": "a"}, tool_call_id="c9")
        )
        return ModelResponse(parts=[call])

    h = Harness.from_dir(
        folder,
        model=PydanticAIModel(FunctionModel(reply, model_name=MODEL)),
        tools=[broken],
        home=tmp_path / "home",
        observers=[OpenTelemetryObserver(spans.provider)],
    )
    await h.run("lead", "Why?")
    [failed] = [
        s
        for s in spans.exporter.get_finished_spans()
        if s.name.startswith("execute_tool")
    ]
    assert failed.status.status_code.name == "ERROR"
    assert failed.attributes["error.type"] == "permanent"
    assert "SECRET" not in json.dumps(spans.spans()) + str(failed.status.description)


def test_the_observer_survives_callbacks_it_has_no_context_for():
    spans = span_capture()
    observer = OpenTelemetryObserver(spans.provider)
    ctx = EffectContext(thread_id="t", run_id="r", path=("tool:0.0",), attempt=1)
    effect = CallTool(
        kind="tool", effect_id="tool:0.0", call=ToolCall(id="c", name="x", args={})
    )
    observer.effect_finished(
        ctx, effect, EffectResult(effect_id="tool:0.0", value=1), None
    )
    observer.run_finished(
        RunInfo(thread_id="t", run_id="r", agent="a"),
        Paused(run_id="r", segment=0, requests=[]),
    )
    assert spans.spans() == []


# Pydantic AI's model spans


def chat_model(provider):
    def reply(messages, info):
        return ModelResponse(parts=[ToolCallPart("final_answer", {"answer": "OUT-y"})])

    return PydanticAIModel(FunctionModel(reply, model_name=MODEL), instrument=provider)


REQUEST = ModelRequest(
    path=("llm:0",),
    messages=[{"role": "user", "parts": [{"type": "text", "text": "PROMPT-x"}]}],
    tools=[],
)


async def test_model_spans_carry_no_content_unless_their_provider_is_asked():
    spans = span_capture()
    model = chat_model(spans.provider)
    await model.complete(REQUEST)
    token = TRACE_CONTENT.set((object(),))  # another provider's content
    try:
        await model.complete(REQUEST)
    finally:
        TRACE_CONTENT.reset(token)
    token = TRACE_CONTENT.set((spans.provider,))
    try:
        await model.complete(REQUEST)
    finally:
        TRACE_CONTENT.reset(token)
    first, second, third = (json.dumps(s) for s in spans.spans())
    assert all(json.loads(s)["name"] == f"chat {MODEL}" for s in (first, third))
    for metadata in (first, second):
        assert "PROMPT-x" not in metadata and "OUT-y" not in metadata
    assert "PROMPT-x" in third and "OUT-y" in third


async def test_no_instrument_no_spans():
    spans = span_capture()
    model = PydanticAIModel(FunctionModel(lambda m, i: ModelResponse(parts=[])))
    await model.complete(REQUEST)
    assert spans.spans() == []


def test_the_span_processor_leaves_spans_outside_a_model_call_alone():
    spans = span_capture()
    spans.provider.add_span_processor(HarnessSpanProcessor())
    spans.provider.get_tracer("other").start_span("work").end()
    [span] = spans.spans()
    assert not any(k.startswith("harness.") for k in span["attributes"])


# Langfuse for development


def test_just_langfuse_starts_pinned_images_and_names_no_keys():
    justfile = (ROOT / "justfile").read_text()
    assert re.search(r"^langfuse:", justfile, re.M)
    compose = (ROOT / "docker" / "langfuse" / "compose.yaml").read_text()
    images = re.findall(r"image:\s*(\S+)", compose)
    pinned = r"(:\d[\w.\-]*|@sha256:[0-9a-f]{64})$"  # a version, or a digest
    assert images and all(re.search(pinned, i) for i in images), images
    assert not re.search(r"[ps]k-lf-", justfile + compose)  # no Langfuse keys
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" in justfile + compose


def test_the_observer_leaves_the_providers_own_tracer_alone():
    """Pinned agent span ids go through the observer's own copy of the tracer;
    another user of the same scope keeps the provider's id generator."""
    capture = span_capture()
    shared = capture.provider.get_tracer("agent-harness")
    before = shared.id_generator
    OpenTelemetryObserver(capture.provider)
    assert capture.provider.get_tracer("agent-harness").id_generator is before
