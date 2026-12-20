"""X21: the same client wait, execution reservation and outcome survive SIGKILL."""

import json

import httpx
import pytest

from server.client_tools import ClientToolsPendingImplementation
from tests.f1 import ACT_SCHEMA, AppSession, client_tool_actions, offer, wire_call
from tests.f1_server import f1_harness
from tests.server import API, ServerProcess

pytestmark = [
    pytest.mark.crash,
    pytest.mark.xfail(
        strict=True, raises=ClientToolsPendingImplementation, reason="#412"
    ),
]


@pytest.fixture
def f1_worker(tmp_path, tmp_stores, fake_oidc, fake_clock):
    worker = ServerProcess(
        tmp_path,
        "f1",
        database=tmp_stores.database if tmp_stores.backend == "postgres" else None,
        env={
            "HARNESS_TEST_OIDC": fake_oidc.config.model_dump_json(),
            "F1_CLOCK": str(fake_clock.path),
        },
    )
    worker.start()
    yield worker
    worker.kill()


@pytest.mark.parametrize("tmp_stores", ["sqlite", "postgres"], indirect=True)
@pytest.mark.parametrize("outcome", ["client reply", "uncertain timeout"])
async def test_X21_client_tool_claim_and_result_survive_restart(
    f1_worker, fake_oidc, fake_clock, outcome
):
    async with (
        httpx.AsyncClient(
            base_url=f1_worker.url, headers=fake_oidc.headers("alice", "acme")
        ) as a,
        httpx.AsyncClient(
            base_url=f1_worker.url, headers=fake_oidc.headers("alice", "acme")
        ) as b,
    ):
        first, later = AppSession(a, "first"), AppSession(b, "later")
        made = await a.post("/threads")
        made.raise_for_status()
        thread = made.json()["thread_id"]
        listing = f"/threads/{thread}/runs"
        started = await first.start(listing, [offer("act", ACT_SCHEMA)])
        if (
            started.status_code == 500
            and f"{ClientToolsPendingImplementation.__module__}.{ClientToolsPendingImplementation.__name__}: client tool admission"
            in f1_worker.log()
        ):
            raise ClientToolsPendingImplementation("client tool admission")
        started.raise_for_status()
        run = started.json()["run_id"]
        url = f"{listing}/{run}"
        api = API(None, None, None)
        await api.wait(a, thread, run, "paused")
        f1_worker.kill()
        fake_clock.advance(599)
        f1_worker.start()
        [waiting] = await api.runs(a, thread)
        assert waiting["status"] == "paused"
        events = await first.pending(thread, run)
        call = wire_call(events, "act")
        [grant] = client_tool_actions(events, call)
        assert grant["sessionId"] == first.session_id

        # The fake app has performed its mutation, but has yet to report a result.
        first.executions.append(call)
        f1_worker.kill()
        f1_worker.start()
        again = await later.pending(thread, run)
        assert wire_call(again, "act") == call
        assert client_tool_actions(again, call) == [grant]
        assert first.executions + later.executions == [call]

        if outcome == "client reply":
            (await first.reply(url, call, "BROWSER_COMMITTED")).raise_for_status()
            expected = "browser_committed"
        else:
            fake_clock.advance(1)
            expected = "unknown_outcome"
        await api.wait(a, thread, run, "done")
        f1_worker.kill()
        f1_worker.start()
        await later.reply(url, call, "LATE_RESULT")
        final_stream = await later.pending(thread, run)
        assert client_tool_actions(final_stream, call) == [grant]

        harness = f1_harness(f1_worker.folder, f1_worker.database)
        try:
            [record] = [e for e in harness.record(run).effects if e.kind == "tool:act"]
            assert expected in json.dumps(record.result).lower()
            assert "LATE_RESULT" not in json.dumps(record.result)
            replayed = await harness.replay(run)
            assert replayed.first_divergence is None
            assert replayed.live_calls == 0
            assert replayed.result is not None
            assert replayed.result.answer == "Continued the same run"
        finally:
            harness.close()
