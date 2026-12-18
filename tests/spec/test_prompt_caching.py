"""U76 (M3, #222): prompt caching on by default, with cache-bust warnings (P8).

Every request goes through `PydanticAIModel` to a Pydantic AI `FunctionModel`, so
the test sees exactly what reaches the provider: `info.model_settings`, the
tools and the messages. The incoming setting is captured before Pydantic AI
consumes it, and the resolved setting after preparation. A FunctionModel whose `system` is "anthropic" stands for
a provider that supports prompt caching, one whose `system` is "ollama" for one
that doesn't (ADR 0117). Usage sequences are scripted on its responses.

The default `cache=True` changes no signature, so a test of it fails by
assertion, not by a stub: those tests are strict xfail without `raises`.
"""

import json
import logging

import pytest
from pydantic_ai.messages import (
    ModelResponse,
    RequestUsage,
    SystemPromptPart,
    ToolCallPart,
)
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.profiles import ModelProfile

from agents.harness import Harness
from agents.tools import tool
from kernel.ports import Finished, ModelRequest, Paused
from ports.model import PydanticAIModel
from ports.otel import OpenTelemetryObserver
from tests.blocks import agent_files
from tests.support import stub_xfail

OWNER = "#222"
assertion_xfail = pytest.mark.xfail(strict=True, reason=OWNER)

ANALYST = """---
description: Analyses traffic
tools: [count_rows, publish]
---
You analyse traffic.
"""


@tool
def count_rows(table: str) -> int:
    """Count a table's rows."""
    return 42


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a note."""
    return "published"


class Provider:
    """A FunctionModel function: calls `count_rows`, then `publish` (which pauses
    on approval), then answers; records what each request carried."""

    def __init__(self, usages=None):
        self.seen: list[dict] = []
        self.incoming: list[dict] = []
        self.usages = list(usages or [])

    def __call__(self, messages, info):
        turn = len(self.seen)
        system = [
            p.content
            for m in messages
            for p in getattr(m, "parts", [])
            if isinstance(p, SystemPromptPart)
        ]
        self.seen.append(
            {
                "cache": info.model_request_parameters.cache,
                "tools": json.dumps(
                    [
                        [t.name, t.description, t.parameters_json_schema]
                        for t in info.function_tools
                    ],
                    sort_keys=True,
                ),
                "system": json.dumps(system) + json.dumps(info.instructions or ""),
            }
        )
        steps = [
            ("count_rows", {"table": "traffic"}),
            ("publish", {"text": "42 rows"}),
            ("final_answer", {"answer": "42 rows published"}),
        ]
        name, args = steps[min(turn, len(steps) - 1)]
        usage = (
            self.usages[turn]
            if turn < len(self.usages)
            else RequestUsage(
                input_tokens=10000, output_tokens=20, cache_read_tokens=8000
            )
        )
        return ModelResponse(
            parts=[ToolCallPart(name, args, tool_call_id=f"call_{turn}")],
            usage=usage,
            model_name="claude-sonnet-4-5",
        )


class _ProviderModel(FunctionModel):
    async def request(self, messages, model_settings, model_request_parameters):
        if isinstance(self.function, Provider):
            self.function.incoming.append(dict(model_settings or {}))
        return await super().request(messages, model_settings, model_request_parameters)


def provider_model(fn, system="anthropic"):
    model = _ProviderModel(
        fn,
        model_name="claude-sonnet-4-5",
        profile=ModelProfile(supports_cache=system == "anthropic"),
    )
    model._system = system  # the provider name Pydantic AI reports (ADR 0117)
    return model


def request():
    from agents.messages import Msg, TextPart

    return ModelRequest(
        path=("llm:0",),
        messages=[
            Msg(
                role="system", parts=[TextPart(text="You analyse traffic.")]
            ).model_dump(mode="json"),
            Msg(role="user", parts=[TextPart(text="Count the rows.")]).model_dump(
                mode="json"
            ),
        ],
    )


def harness(tmp_path, port, **options):
    return Harness.from_dir(
        agent_files(tmp_path, {"analyst": ANALYST}),
        model=port,
        tools=[count_rows, publish],
        runtime="langgraph",
        home=tmp_path / "home",
        **options,
    )


async def finish(h, status):
    while isinstance(status, Paused):
        status = await h.resume(
            status, {r.approval_id: Harness.approve(r, "Mi") for r in status.requests}
        )
    assert isinstance(status, Finished), status
    return status


@assertion_xfail
async def test_U76_requests_carry_the_cache_setting_where_the_provider_caches():
    caching = Provider()
    await PydanticAIModel(provider_model(caching)).complete(request())
    assert caching.incoming[0].get("cache") not in (None, False)
    assert caching.seen[0]["cache"] not in (None, False)
    plain = Provider()
    await PydanticAIModel(provider_model(plain, system="ollama")).complete(request())
    assert "cache" not in plain.incoming[0]
    assert plain.seen[0]["cache"] is None


@stub_xfail(OWNER)
async def test_U76_cache_false_sends_no_cache_setting():
    off = Provider()
    await PydanticAIModel(provider_model(off), cache=False).complete(request())
    assert "cache" not in off.incoming[0]
    assert off.seen[0]["cache"] is None


@assertion_xfail
async def test_U76_the_cacheable_prefix_is_byte_identical_across_turns_and_a_resume(
    tmp_path,
):
    script = Provider()
    h = harness(tmp_path, PydanticAIModel(provider_model(script)))
    paused = await h.run("analyst", "Count and publish.", thread="t1")
    assert isinstance(paused, Paused)
    # A fresh Harness resumes it, as another process would.
    again = harness(tmp_path, PydanticAIModel(provider_model(script)))
    done = await finish(again, paused)
    assert done.result.answer == "42 rows published"
    assert len(script.seen) == 3
    assert len({s["tools"] for s in script.seen}) == 1  # tools, in one order
    assert len({s["system"] for s in script.seen}) == 1  # system prompt and catalogue
    assert all(
        settings.get("cache") not in (None, False) for settings in script.incoming
    )
    assert all(s["cache"] not in (None, False) for s in script.seen)


@stub_xfail(OWNER)  # compaction is #162's: its stub raises until both land
async def test_U76_the_prefix_holds_with_compaction_on(tmp_path):
    compacting = ANALYST.replace(
        "tools: [count_rows, publish]",
        "tools: [count_rows, publish]\n"
        "compaction: {trims: [clear_tool_results], threshold_tokens: 1000}",
    )
    script = Provider()
    h = Harness.from_dir(
        agent_files(tmp_path, {"analyst": compacting}),
        model=PydanticAIModel(provider_model(script)),
        tools=[count_rows, publish],
        runtime="langgraph",
        home=tmp_path / "home",
    )
    await finish(h, await h.run("analyst", "Count and publish.", thread="t1"))
    assert len({s["tools"] for s in script.seen}) == 1
    assert len({s["system"] for s in script.seen}) == 1


# Established prefix 8,000 + 1,000; the third call reads nothing back (a collapse),
# the fourth reads again, the fifth collapses again: two warnings.
COLLAPSING = [
    RequestUsage(input_tokens=10000, output_tokens=20, cache_write_tokens=8000),
    RequestUsage(
        input_tokens=10000,
        output_tokens=20,
        cache_read_tokens=8000,
        cache_write_tokens=1000,
    ),
    RequestUsage(input_tokens=10000, output_tokens=20, cache_write_tokens=9500),
    RequestUsage(
        input_tokens=10000,
        output_tokens=20,
        cache_read_tokens=9500,
        cache_write_tokens=100,
    ),
    RequestUsage(input_tokens=10000, output_tokens=20, cache_write_tokens=9700),
]


class Chatty:
    """Five calls of count_rows, then an answer, on the scripted usages."""

    def __init__(self, usages):
        self.usages, self.turn = usages, 0

    def __call__(self, messages, info):
        turn, self.turn = self.turn, self.turn + 1
        name, args = (
            ("count_rows", {"table": "traffic"})
            if turn < len(self.usages) - 1
            else ("final_answer", {"answer": "counted"})
        )
        return ModelResponse(
            parts=[ToolCallPart(name, args, tool_call_id=f"call_{turn}")],
            usage=self.usages[turn],
            model_name="claude-sonnet-4-5",
        )


@assertion_xfail
async def test_U76_each_collapse_warns_once_in_the_log_and_as_a_span_event(
    tmp_path, span_exporter, caplog
):
    reader = ANALYST.replace("tools: [count_rows, publish]", "tools: [count_rows]")
    port = PydanticAIModel(
        provider_model(Chatty(COLLAPSING)), instrument=span_exporter.provider
    )
    h = Harness.from_dir(
        agent_files(tmp_path, {"analyst": reader}),
        model=port,
        tools=[count_rows],
        home=tmp_path / "home",
        observers=[OpenTelemetryObserver(span_exporter.provider)],
    )
    with caplog.at_level(logging.WARNING):
        done = await h.run("analyst", "Count again and again.", thread="t1")
    assert isinstance(done, Finished) and done.result.answer == "counted"
    warnings = [r for r in caplog.records if "cache" in r.getMessage().lower()]
    assert len(warnings) == 2, [r.getMessage() for r in warnings]
    events = [
        (span["name"], event)
        for span in span_exporter.spans()
        for event in span["events"]
        if event["name"] == "harness.cache_bust"
    ]
    assert len(events) == 2, events


@assertion_xfail
async def test_U76_a_warning_changes_neither_the_answer_nor_the_effects(tmp_path):
    reader = ANALYST.replace("tools: [count_rows, publish]", "tools: [count_rows]")
    steady = [
        RequestUsage(input_tokens=10000, output_tokens=20, cache_read_tokens=8000 + i)
        for i in range(len(COLLAPSING))
    ]
    results = []
    for name, usages in (("steady", steady), ("collapsing", COLLAPSING)):
        h = Harness.from_dir(
            agent_files(tmp_path / name, {"analyst": reader}),
            model=PydanticAIModel(provider_model(Chatty(usages))),
            tools=[count_rows],
            home=tmp_path / name / "home",
        )
        done = await h.run("analyst", "Count again and again.", thread="t1")
        assert isinstance(done, Finished)
        results.append((done.result.status, done.result.answer, done.result.steps))
    assert results[0] == results[1]
    # And the collapsing run did warn, so the comparison means something.
    from ports.harness import CacheCall, cache_bust_check

    calls = [
        CacheCall(
            at=float(i),
            usage=_usage(u),
            provider="anthropic",
            model="claude-sonnet-4-5",
        )
        for i, u in enumerate(COLLAPSING)
    ]
    assert (
        sum(v is not None and v.warn for v in cache_bust_check(calls, retention_s=300))
        == 2
    )


def _usage(usage):
    from kernel.effects import Usage

    return Usage(
        input=usage.input_tokens,
        output=usage.output_tokens,
        cache_read=usage.cache_read_tokens,
        cache_write=usage.cache_write_tokens,
    )
