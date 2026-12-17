"""The contained risk level in the kernel (#160, ADR 0096): what make_agent and
the tool step demand of a contained tool, beyond U48."""

import pytest

from agents.toolloop import ToolLoopBrain
from kernel.agent import FailClosed, make_agent, required_capabilities
from kernel.effects import ToolCall, ToolFailure
from kernel.ids import RunScope, idempotency_key
from kernel.pipeline import Stage
from kernel.ports import ToolContext
from kernel.steps import _Boundary
from tests.support import spec


class Provides:
    stage = Stage.TOOL

    def __init__(self, *capabilities):
        self.provides = frozenset(capabilities)


def test_a_contained_tool_needs_a_ledger_and_a_sandbox():
    assert required_capabilities([spec("box", risk="contained")]) == {
        "ledger",
        "sandbox",
    }
    assert required_capabilities([spec("w", risk="write")]) == {"ledger"}


def test_make_agent_names_what_a_contained_tool_misses():
    brain = ToolLoopBrain("box", "Run.", [spec("run_command", risk="contained")])
    with pytest.raises(FailClosed, match="requires a sandbox"):
        make_agent(brain, extensions=[Provides("ledger")])
    with pytest.raises(FailClosed, match="requires a ledger"):
        make_agent(brain, extensions=[Provides("sandbox")])
    assert make_agent(brain, extensions=[Provides("ledger", "sandbox")]).brain is brain


def ctx(risk):
    scope = RunScope(thread_id="t", run_id="r", path=("tool:0.0",))
    return ToolContext(
        scope=scope,
        idempotency_key=idempotency_key(scope),
        attempt=1,
        spec=spec("box", risk=risk, timeout_s=0.01, max_attempts=3),
    )


class Slow:
    def __init__(self):
        self.calls = 0

    async def run(self, call, ctx):
        import asyncio

        self.calls += 1
        await asyncio.sleep(1)


async def test_a_contained_call_that_times_out_is_unknown_and_never_retried():
    tools = Slow()
    with pytest.raises(ToolFailure) as failure:
        await _Boundary(tools).run(
            ToolCall(id="c", name="box", args={}), ctx("contained")
        )
    assert failure.value.kind == "unknown_outcome"  # it may have changed the sandbox
    assert tools.calls == 1
