import asyncio

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kernel.batch import DoneInBatch, DuplicateEffectId, UnknownEffect, run_batch
from kernel.effects import ApprovalRequest, AskHuman, Done, EffectResult
from kernel.ids import RunScope
from tests.support import call


class BatchRuntime:
    def __init__(self, order=(2, 0, 1)):
        self.order, self.started, self.finished = order, [], []
        self.ready = {str(i): asyncio.Event() for i in range(3)}
        self.release = None

    def tool(self, effect):
        self.started.append(effect.effect_id)

        async def work():
            if len(self.started) == 3 and self.release is None:
                self.release = asyncio.create_task(self.complete_in_order())
            await self.ready[effect.call.args["value"]].wait()
            self.finished.append(effect.effect_id)
            return EffectResult(
                effect_id=effect.effect_id, value=effect.call.args["value"]
            )

        return work()

    async def complete_in_order(self):
        for i in self.order:
            self.ready[str(i)].set()
            await asyncio.sleep(0)
            await asyncio.sleep(0)

    async def ask(self, effects):
        assert len(self.finished) == 3, "pause escaped before siblings finished"
        raise Pause

    def is_control_flow(self, exc):
        return isinstance(exc, Pause)


class Pause(BaseException):
    pass


def effects():
    return [call(effect_id=f"tool:0.{i}", args={"value": str(i)}) for i in range(3)]


@pytest.mark.xfail(strict=True, reason="#2", raises=NotImplementedError)
async def test_U1_join_in_listed_order():
    rt = BatchRuntime()
    results = await asyncio.wait_for(run_batch(effects(), rt), 2)
    assert rt.started == ["tool:0.0", "tool:0.1", "tool:0.2"]
    assert rt.finished == ["tool:0.2", "tool:0.0", "tool:0.1"]
    assert [r.effect_id for r in results] == rt.started
    assert [r.value for r in results] == ["0", "1", "2"]


@pytest.mark.xfail(strict=True, reason="#2", raises=NotImplementedError)
@settings(deadline=None)
@given(order=st.permutations((0, 1, 2)))
def test_U1_any_completion_order(order):
    async def check():
        rt = BatchRuntime(order)
        result = await asyncio.wait_for(run_batch(effects(), rt), 2)
        assert [r.value for r in result] == ["0", "1", "2"]
        assert rt.finished == [f"tool:0.{i}" for i in order]

    asyncio.run(check())


@pytest.mark.xfail(strict=True, reason="#2", raises=NotImplementedError)
async def test_U2_unknown_effect():
    with pytest.raises(UnknownEffect):
        await run_batch([object()], BatchRuntime())


@pytest.mark.xfail(strict=True, reason="#2", raises=NotImplementedError)
async def test_U3_duplicate_ids():
    with pytest.raises(DuplicateEffectId):
        await run_batch([call(), call()], BatchRuntime())


@pytest.mark.xfail(strict=True, reason="#2", raises=NotImplementedError)
async def test_U4_done_cannot_have_siblings():
    with pytest.raises(DoneInBatch):
        await run_batch([call(), Done(answer="premature")], BatchRuntime())


@pytest.mark.xfail(strict=True, reason="#2", raises=NotImplementedError)
async def test_U5_siblings_finish_before_pause():
    request = ApprovalRequest(
        approval_id="ask",
        scope=RunScope(thread_id="t", run_id="r", path=()),
        target_call_id="call_0",
        tool="echo",
        args={},
        args_hash="hash",
        expires_at=9999999999,
    )
    rt = BatchRuntime()
    with pytest.raises(Pause):
        await asyncio.wait_for(
            run_batch([AskHuman(effect_id="ask:0", request=request), *effects()], rt), 2
        )
    assert len(rt.finished) == 3
