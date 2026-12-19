"""ADR 0061's open tracing edges (P4): a run that raised (#118), approval spans
at their durable times, once per question (#119), and the context two
OpenTelemetry observers set around one step (#121)."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from opentelemetry import trace
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

import runtimes.langgraph
import runtimes.plain
from agents.harness import Harness
from agents.tools import tool
from contract.fence import Fence, StaleFence
from contract.model_step import (
    ModelStep,
)
from contract.observer import AgentSpan, Observers
from contract.version import VersionStamp
from kernel.effects import CallLLM
from kernel.ids import RunScope
from kernel.ports import Finished, Paused
from kernel.steps import (
    ToolStep,
)
from ports.model import TRACE_CONTENT, PydanticAIModel
from ports.otel import OpenTelemetryObserver
from runtimes.langgraph import LangGraphHost
from tests.support import ScriptedModel, Tools, call, final, response, spec
from tests.unit.test_otel import (
    HELPER,
    LEAD,
    MODEL,
    capture,
    lookup,
    named,
    publish,
    script,
)

TTL = 3600  # `publish`'s approval TTL, the default


def build(tmp_path, provider, reply, *, runtime, content=False, human=None):
    folder = tmp_path / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "lead.md").write_text(LEAD)
    (folder / "helper.md").write_text(HELPER)
    model = PydanticAIModel(FunctionModel(reply, model_name=MODEL), instrument=provider)
    return Harness.from_dir(
        folder,
        model=model,
        tools=[lookup, publish],
        runtime=runtime,
        home=tmp_path / "home",
        human=human,
        observers=[OpenTelemetryObserver(provider, content=content)],
    )


def finished(spans, name):
    return [s for s in spans.exporter.get_finished_spans() if s.name == name]


# A run that raised (#118)


def helper_raises(messages, info: AgentInfo) -> ModelResponse:
    if not any(t.name == "ask_helper" for t in info.function_tools):
        raise RuntimeError("SECRET-bug")  # not a ModelFailure: the run raises (K2)
    return script()(messages, info)


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_a_run_that_raised_emits_its_agent_spans_with_an_error(tmp_path, runtime):
    spans = capture()
    h = build(tmp_path, spans.provider, helper_raises, runtime=runtime)
    with pytest.raises(RuntimeError, match="SECRET-bug"):
        await h.run("lead", "Why?", thread="t1")
    exported = spans.spans()
    ids = {s["span_id"] for s in exported}
    assert all(s["parent_id"] in ids for s in exported if s["parent_id"])
    [lead] = named(exported, "invoke_agent lead")
    [helper] = named(exported, "invoke_agent helper")
    assert lead["parent_id"] is None
    assert helper["parent_id"] == lead["span_id"]
    for name in ("invoke_agent lead", "invoke_agent helper"):
        [span] = finished(spans, name)
        assert span.status.status_code.name == "ERROR"
        assert span.attributes["error.type"] == "RuntimeError"
        assert "SECRET" not in str(span.status.description)
    assert "SECRET" not in json.dumps(exported)


async def test_a_segment_that_lost_its_fence_is_no_raised_run(tmp_path):
    """It may be resumed, so its root span waits for the run's real end."""
    entered, release = asyncio.Event(), asyncio.Event()

    @tool(risk="write")
    async def send(value: str) -> str:
        """Send a value."""
        entered.set()
        await release.wait()
        return "sent " + value

    lead = tmp_path / "lead.md"
    lead.write_text("---\ndescription: Sends\ntools: [send]\n---\nSend x.\n")
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("call_0", "send", {"value": "x"})]),
            ("llm:1",): final("done"),
        }
    )
    spans = capture()
    h = Harness(
        [lead],
        model=model,
        tools=[send],
        runtime="langgraph",
        home=tmp_path / "home",
        observers=[OpenTelemetryObserver(spans.provider)],
    )
    run = asyncio.create_task(h.run("lead", "Send x", thread="t1"))
    await asyncio.wait_for(entered.wait(), 30)
    assert isinstance(h.host, LangGraphHost)
    threads = h.host.backend.threads
    threads.release(Fence(thread_id="t1", token=1))  # the lock is lost mid-step
    taken = threads.acquire("t1")
    release.set()
    with pytest.raises(StaleFence):
        await asyncio.wait_for(run, 30)
    assert named(spans.spans(), "invoke_agent ") == []
    threads.release(taken)
    assert isinstance(await h.resume("t1", {}), Finished)
    [root] = named(spans.spans(), "invoke_agent lead")
    assert root["parent_id"] is None


# Approval spans (#119)


def publishes_twice(messages, info: AgentInfo) -> ModelResponse:
    if not any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts):
        calls = [
            ToolCallPart("publish", {"text": "a"}, tool_call_id="c1"),
            ToolCallPart("publish", {"text": "b"}, tool_call_id="c2"),
        ]
    else:
        calls = [ToolCallPart("final_answer", {"answer": "done"}, tool_call_id="c9")]
    return ModelResponse(parts=calls)


def clock(monkeypatch, module, now):
    """The host's clock reads `now`, far from the callbacks' real one."""
    monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: now))


def at(span):
    assert span.start_time == span.end_time  # a point span
    return span.start_time / 1e9


async def test_langgraph_approval_spans_are_asked_once_at_durable_times(
    tmp_path, monkeypatch
):
    spans = capture()
    h = build(tmp_path, spans.provider, publishes_twice, runtime="langgraph")
    clock(monkeypatch, runtimes.langgraph, 1000.0)  # both questions stamped
    paused = await h.run("lead", "Why?", thread="t1")
    assert isinstance(paused, Paused)
    first, second = paused.requests
    clock(monkeypatch, runtimes.langgraph, 2000.0)  # the first answer arrives
    again = await h.resume(paused, {first.approval_id: Harness.approve(first, "Mi")})
    assert isinstance(again, Paused)  # the second question, asked again
    assert [r.approval_id for r in again.requests] == [second.approval_id]
    clock(monkeypatch, runtimes.langgraph, 3000.0)  # the second answer arrives
    done = await h.resume(again, {second.approval_id: Harness.approve(second, "Mi")})
    assert isinstance(done, Finished)

    asked = finished(spans, "approval.requested")
    by_id = {s.attributes["harness.approval_id"]: at(s) for s in asked}
    assert len(asked) == 2  # once per question, not once per pause
    assert by_id == pytest.approx(
        {first.approval_id: 1000.0, second.approval_id: 1000.0}
    )
    resolved = finished(spans, "approval.resolved")
    by_id = {s.attributes["harness.approval_id"]: at(s) for s in resolved}
    assert by_id == pytest.approx(
        {first.approval_id: 2000.0, second.approval_id: 3000.0}
    )
    assert first.expires_at == pytest.approx(1000.0 + TTL)


class OneAtATime:
    """Answers only the first question it is shown, so the rest are asked again."""

    async def ask(self, requests):
        first = requests[0]
        return {first.approval_id: Harness.approve(first, "Mi")}


async def test_plain_approval_spans_are_asked_once_at_the_hosts_times(
    tmp_path, monkeypatch
):
    spans = capture()
    h = build(
        tmp_path, spans.provider, publishes_twice, runtime="plain", human=OneAtATime()
    )
    clock(monkeypatch, runtimes.plain, 1000.0)
    assert isinstance(await h.run("lead", "Why?", thread="t1"), Finished)
    asked = finished(spans, "approval.requested")
    resolved = finished(spans, "approval.resolved")
    assert len(asked) == len(resolved) == 2  # the second question once, too
    assert [at(s) for s in asked + resolved] == pytest.approx([1000.0] * 4)


# Context around a step (#121)


SCOPE = RunScope(thread_id="t", run_id="r", path=())
SPAN = AgentSpan(trace_id="1" * 32, span_id="2" * 16, started_at=1)
STAMP = VersionStamp(
    agent="lead",
    prompt_hash="h",
    model=None,
    tool_schemas={},
    skills={},
    state_version=1,
)


def two_observers():
    """Two OpenTelemetry observers, with content, that both know the agent."""
    observers = [
        OpenTelemetryObserver(capture().provider, content=True) for _ in range(2)
    ]
    for observer in observers:
        observer.agent_span(SCOPE, SPAN, STAMP)
    return observers


def untouched():
    """The caller's context: no current span and no provider asked for content."""
    return not trace.get_current_span().get_span_context().is_valid and (
        TRACE_CONTENT.get() == ()
    )


async def test_two_observers_restore_the_context_after_a_model_step():
    a, b = two_observers()
    seen = []

    def reply(request):
        seen.append((trace.get_current_span().get_span_context(), TRACE_CONTENT.get()))
        return response("hi")

    observers = Observers([a, b])
    step = ModelStep(
        ScriptedModel({("llm:0",): reply}),
        [],
        observers,
        effect_call=observers.around_call,
    )
    effect = CallLLM(effect_id="llm:0", messages=[])
    await step.run(effect, SCOPE.model_copy(update={"path": ("llm:0",)}), 1)
    [(current, content)] = seen
    assert format(current.span_id, "016x") == SPAN.span_id  # the agent's span
    assert content == (a.provider, b.provider)
    assert untouched()


async def test_a_model_step_that_raised_restores_the_context():
    observers = Observers(two_observers())
    step = ModelStep(
        ScriptedModel({("llm:0",): RuntimeError("bug")}),
        [],
        observers,
        effect_call=observers.around_call,
    )
    effect = CallLLM(effect_id="llm:0", messages=[])
    with pytest.raises(RuntimeError):
        await step.run(effect, SCOPE.model_copy(update={"path": ("llm:0",)}), 1)
    assert untouched()


async def test_two_observers_restore_the_context_after_a_tool_step():
    seen = []

    def result(tool_call, ctx):
        seen.append(trace.get_current_span().get_span_context().is_valid)
        return "ok"

    observers = Observers(two_observers())
    step = ToolStep(Tools(result), [], observers, effect_call=observers.around_call)
    scope = SCOPE.model_copy(update={"path": ("tool:0.0",)})
    await step.run(call(), scope, spec(), 1)
    assert seen == [True]  # an execute_tool span is current while the tool runs
    assert untouched()
