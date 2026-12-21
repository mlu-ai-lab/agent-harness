"""R1-C2: retry the same erasure after a process dies during a store call."""

import multiprocessing

import pytest

from tests.r1 import (
    CRASH_EXIT,
    PRIMARY,
    crash_during_erasure,
    erase_by_code,
    expected_erasure,
    open_erasure_stores,
    seed_erasure_stores,
)
from tests.support import backends, stub_xfail


@stub_xfail("#465")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_R1_C2_process_restart_finishes_erasure_and_reports_prior_removals(
    tmp_path, tmp_stores
):
    database = tmp_stores.database
    with open_erasure_stores(database, tmp_path) as stores:
        expected = seed_erasure_stores(stores)

    ctx = multiprocessing.get_context("spawn")
    worker = ctx.Process(target=crash_during_erasure, args=(database, tmp_path))
    worker.start()
    try:
        worker.join(timeout=30)
        assert worker.exitcode == CRASH_EXIT
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join()
        worker.close()

    with open_erasure_stores(database, tmp_path) as restarted:
        # Prove the process died after a store committed and before all stores finished.
        remaining = [bool(store.read(PRIMARY.code)) for store in restarted.values()]
        assert any(remaining) and not all(remaining)
        receipt = erase_by_code(database, restarted, PRIMARY.code)
        expected_erasure(restarted, expected, receipt)
