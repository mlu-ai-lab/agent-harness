"""Follow-up to #4: concurrent first opens of a brand-new SQLite file."""

import multiprocessing
from pathlib import Path

import pytest

from contract.sqlite import SQLiteLedgerStore

WORKERS, ROUNDS = 8, 40


def _open_fresh_files(root, barrier, report):
    """Every worker opens the same new file at once, ROUNDS times; reports its errors."""
    errors = []
    for n in range(ROUNDS):
        barrier.wait(timeout=60)
        try:
            SQLiteLedgerStore(Path(root) / f"{n}.sqlite")
        except Exception as error:
            errors.append(f"round {n}: {type(error).__name__}: {error}")
    report.put(errors)


@pytest.mark.xfail(
    strict=True, reason="WAL switch on a new file can fail with SQLITE_BUSY"
)
def test_concurrent_first_opens_of_a_new_file_all_succeed(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    barrier, report = ctx.Barrier(WORKERS), ctx.Queue()
    workers = [
        ctx.Process(target=_open_fresh_files, args=(tmp_path, barrier, report))
        for _ in range(WORKERS)
    ]
    for worker in workers:
        worker.start()
    errors = [error for _ in workers for error in report.get(timeout=120)]
    for worker in workers:
        worker.join(timeout=30)
    assert errors == []
