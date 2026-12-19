"""Version contract readback on a replacement worker."""

import pytest

from contract.leases import leased
from contract.runs import RunRequest
from contract.version import VersionStamp
from ports.postgres import PostgresLeaseStore
from tests.unit.kernel_compatibility import (
    FIXTURES,
    THREAD,
    build,
    readback,
    restore,
    step,
)


@pytest.mark.parametrize("tmp_stores", ["postgres"], indirect=True)
async def test_replacement_worker_reads_pre_moveout_version_step(tmp_stores, tmp_path):
    database = tmp_stores.database
    scenario = "kept_charge"
    await step(database, tmp_path, scenario, "init")
    expected = restore(database, FIXTURES / f"{scenario}.postgres.jsonl")
    runtime, backend, guard, log, agent = build(
        database, tmp_path, scenario, spend_enabled=False
    )
    run_id = expected["after"]["status"]["run_id"]
    code_version = "captured-v1"
    backend.requests.put(
        THREAD,
        RunRequest(
            run_id=run_id,
            agent=agent,
            task="Compatibility test.",
            code_version=code_version,
            max_cost_usd=expected["before"]["profile"]["max_cost_usd"],
        ),
    )

    now = 100.0
    leases = PostgresLeaseStore(database, clock=lambda: now)
    leases.enqueue(THREAD, run_id, code_version=code_version)
    lost = leases.claim("lost", code_version=code_version, ttl_s=10)
    assert lost is not None
    assert leases.claim("replacement", code_version=code_version, ttl_s=10) is None
    now += 11
    assert leases.claim("new-deploy", code_version="v2", ttl_s=10) is None
    replacement = leases.claim("replacement", code_version=code_version, ttl_s=10)
    assert replacement is not None and replacement.token > lost.token
    assert replacement.run_id == run_id

    with leased(replacement):
        status = await runtime.resume(THREAD, {})
    actual = await readback(runtime, backend, guard, log)
    assert {"status": status.model_dump(mode="json"), **actual} == expected["after"]
    assert isinstance((await runtime.stamps(THREAD))[()][0], VersionStamp)
