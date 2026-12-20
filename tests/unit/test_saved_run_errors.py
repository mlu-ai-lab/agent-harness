"""A restarted HTTP server distinguishes a saved K2 error from a killed run."""

import asyncio

import pytest

from agents.harness import Harness
from kernel.context import RunContext
from server.worker import Worker
from tests.support import ScriptBrain, ScriptedModel, backends


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_saved_k2_error_reports_failed_after_server_restart(
    api_client, tmp_stores, tmp_path, monkeypatch
):
    postgres = tmp_stores.backend == "postgres"
    if postgres:
        monkeypatch.setenv("HARNESS_CODE_VERSION", "test-release")
    invocations = 0

    def crash_brain(state):
        nonlocal invocations
        invocations += 1
        raise RuntimeError("K2 brain error")

    def harness():
        return Harness(
            [ScriptBrain([crash_brain], name="broken")],
            model=ScriptedModel({}),
            runtime="langgraph",
            home=tmp_path / "run-data",
            database=tmp_stores.database if postgres else None,
        )

    first = await api_client(harness=harness(), auth="header")
    if postgres:
        thread, run, status = await first.start(first.client(), "broken", "Go")
        assert status == "queued"
        host = first.harness.host
        await asyncio.wait_for(
            Worker(host, host.backend.leases, code_version="test-release").serve(
                drain=True
            ),
            timeout=15,
        )
    else:
        created = await first.client().post("/threads")
        assert created.status_code == 200
        thread = created.json()["thread_id"]
        with pytest.raises(RuntimeError, match="K2 brain error"):
            await first.harness.run(
                "broken",
                "Go",
                thread=thread,
                context=RunContext(user_id="alice", tenant_id="acme"),
            )
        [event] = first.harness.outbox.thread(thread, tenant_id="acme")
        assert event.event["type"] == "RUN_STARTED"
        run = event.run_id
    first.harness.close()

    restarted = await api_client(harness=harness(), auth="header")
    listed = await restarted.runs(restarted.client(), thread)
    assert listed == [
        {"thread_id": thread, "run_id": run, "agent": "broken", "status": "failed"}
    ]
    resumed = await restarted.client().post(
        f"/threads/{thread}/runs/{run}/resume", json={"answers": {}}
    )
    assert resumed.status_code == 409
    assert "is failed, not paused" in resumed.text
    assert invocations == 1
