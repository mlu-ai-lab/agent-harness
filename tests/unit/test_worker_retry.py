"""Recovery of failed worker invocations without a saved K2 error."""

import asyncio
import time
from contextlib import contextmanager

import psycopg
import pytest
from langgraph.checkpoint.postgres import PostgresSaver

from agents.tools import tool
from contract.leases import held
from ports.postgres import PostgresLeaseStore
from server.worker import Worker
from tests.support import ScriptedModel, backends, final, response

pytestmark = pytest.mark.parametrize("tmp_stores", backends(None)[1:], indirect=True)


@pytest.mark.crash
async def test_postgres_disconnect_mid_step_requeues_the_same_run(
    api_client, tmp_stores, fake_clock, monkeypatch
):
    from runtimes import langgraph

    monkeypatch.setenv("HARNESS_CODE_VERSION", "v1")
    url = tmp_stores.database
    original_saver = langgraph._saver
    broken_connection = None

    @contextmanager
    def saver(database, pool=None):
        nonlocal broken_connection
        if held() is None or broken_connection is not None:
            with original_saver(database, pool) as ordinary:
                yield ordinary
        else:
            # Pin this execution's saver to one real connection. Once the
            # backend dies, it cannot save the step result or a terminal error.
            with original_saver(database) as dedicated:
                assert isinstance(dedicated, PostgresSaver)
                assert isinstance(dedicated.conn, psycopg.Connection)
                broken_connection = dedicated.conn
                yield dedicated

    class DisconnectingModel(ScriptedModel):
        async def complete(self, request):
            if request.path == ("llm:1",) and len(self.requests) == 1:
                assert broken_connection is not None
                with psycopg.connect(url, autocommit=True) as admin:
                    assert admin.execute(
                        "SELECT pg_terminate_backend(%s, 5000)",
                        (broken_connection.info.backend_pid,),
                    ).fetchone() == (True,)
            return await super().complete(request)

    @tool
    def lookup() -> str:
        """Read the report input."""
        return "42"

    model = DisconnectingModel(
        {
            ("llm:0",): response(calls=[("lookup-1", "lookup", {})]),
            ("llm:1",): final("recovered"),
        }
    )
    api, thread, run = await queued(api_client, model, tools=[lookup])
    monkeypatch.setattr(langgraph, "_saver", saver)
    host = api.harness.host
    store = PostgresLeaseStore(url, clock=fake_clock)
    first = store.claim("before-drop", code_version="v1", ttl_s=30)
    assert first is not None and first.run_id == run
    await Worker(host, store, code_version="v1")._run(first, time.monotonic() + 30)

    assert store.claim("before-backoff", code_version="v1", ttl_s=30) is None
    fake_clock.advance(2)
    assert store.claim("wrong-release", code_version="v2", ttl_s=30) is None
    second = store.claim("replacement", code_version="v1", ttl_s=30)
    assert second is not None and second.run_id == run and second.token > first.token
    await Worker(host, store, code_version="v1")._run(second, time.monotonic() + 30)
    await api.wait(api.client(), thread, run, "done", timeout=5)
    assert [req.path for req in model.requests] == [("llm:0",), ("llm:1",), ("llm:1",)]


@pytest.mark.parametrize("configured_attempts", [None, 2])
async def test_retries_stop_at_the_cap_and_show_failure_before_the_first_event(
    api_client, tmp_stores, fake_clock, monkeypatch, tmp_path, configured_attempts
):
    if configured_attempts is not None:
        config = tmp_path / "harness.toml"
        config.write_text(f"worker_max_attempts = {configured_attempts}\n")
        monkeypatch.setenv("HARNESS_CONFIG", str(config))
    attempts = configured_attempts or 3
    monkeypatch.setenv("HARNESS_CODE_VERSION", "v1")
    api, thread, run = await queued(api_client, ScriptedModel({}))
    host = api.harness.host
    failed_attempts = 0

    async def disconnected(thread_id, answers):
        nonlocal failed_attempts
        failed_attempts += 1
        raise ConnectionError("private database detail")

    monkeypatch.setattr(host, "resume", disconnected)
    store = PostgresLeaseStore(tmp_stores.database, clock=fake_clock)
    for attempt in range(attempts):
        lease = store.claim(f"worker-{attempt}", code_version="v1", ttl_s=30)
        assert lease is not None and lease.run_id == run
        await Worker(host, store, code_version="v1")._run(lease, time.monotonic() + 30)
        assert store.claim("immediate", code_version="v1", ttl_s=30) is None
        fake_clock.advance(2**attempt)
    assert failed_attempts == attempts
    fake_clock.advance(60)
    assert store.claim("after-cap", code_version="v1", ttl_s=30) is None
    row = await api.wait(api.client(), thread, run, "failed", timeout=5)
    assert row["error"] == f"Worker recovery failed after {attempts} attempts"
    stream = await asyncio.wait_for(
        api.client().get(f"/threads/{thread}/runs/{run}/stream"), 5
    )
    assert stream.status_code == 200


async def queued(api_client, model, *, tools=()):
    api = await api_client(
        {
            "report": "---\ndescription: Reports\n"
            + ("tools: [lookup]\n" if tools else "")
            + "---\nWrite the report.\n"
        },
        model,
        auth="header",
        tools=tools,
    )
    thread, run, status = await api.start(api.client(), "report", "Daily report")
    assert status == "queued"
    return api, thread, run
