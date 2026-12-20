"""Direct host admission must agree with the owner used by HTTP stores."""

import sqlite3

import pytest

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from kernel.agent import FailClosed
from kernel.context import RunContext
from kernel.ports import Finished
from runtimes.wiring import Backend
from tests.support import ScriptedModel, final


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_direct_host_start_checks_tenant_before_writing(tmp_path, runtime):
    model = ScriptedModel({("llm:0",): final("done")})
    harness = Harness(
        [ToolLoopBrain("lead", "Answer.", [])],
        model=model,
        home=tmp_path,
        runtime=runtime,
    )
    backend = Backend(harness.database, pool=harness.pool)
    backend.owners.claim("http-thread", tenant_id="acme", user_id="alice")

    def contents():
        with sqlite3.connect(harness.database) as db:
            return list(db.iterdump())

    before = contents()
    for context in (None, RunContext(tenant_id="other", user_id="alice")):
        with pytest.raises(FailClosed, match="tenant"):
            await harness.host.start("http-thread", "lead", "hello", context=context)
        assert contents() == before
        assert model.requests == []

    result = await harness.host.start(
        "http-thread", "lead", "hello", context=RunContext(tenant_id="acme")
    )
    assert isinstance(result, Finished)
    assert len(model.requests) == 1
