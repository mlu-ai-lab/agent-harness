"""A worker can die immediately after it reports a pause (S7)."""

import asyncio

import psycopg
import pytest

from ports.postgres import PostgresLeaseStore
from server.worker import Worker, submit
from tests.contract.test_leases import gated_harness
from tests.support import backends

pytestmark = pytest.mark.parametrize("tmp_stores", backends(None)[1:], indirect=True)


async def test_lease_is_released_before_the_worker_host_reports_a_pause(
    tmp_path, tmp_stores, fake_clock, monkeypatch
):
    url = tmp_stores.database
    store = PostgresLeaseStore(url, clock=fake_clock)
    host = gated_harness(tmp_path, url).host
    resume = host.resume
    observed = []

    async def observe_pause(*args, **kwargs):
        pause = await resume(*args, **kwargs)
        with psycopg.connect(url) as db:
            observed.append(
                db.execute(
                    "SELECT token FROM run_leases WHERE thread_id = 'gated'"
                ).fetchone()
            )
        return pause

    monkeypatch.setattr(host, "resume", observe_pause)
    await submit(host, store, "gated", "gated", "Publish", code_version="v1")
    await asyncio.wait_for(Worker(host, store, code_version="v1").serve(drain=True), 30)
    assert observed == [(None,)]
