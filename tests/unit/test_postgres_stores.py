"""Edges of the Postgres stores DB1–DB6 leave open, run on both backends."""

import threading

import pytest

from contract.recording import RecordedRun, Recording
from kernel.ids import RunScope
from tests.support import backends

BOTH = backends(None)


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_stores_opened_at_once_on_a_new_database_all_open(tmp_stores):
    errors: list[BaseException] = []

    def open_all():
        try:
            for name in (
                "ledger",
                "approvals",
                "pins",
                "attempts",
                "events",
                "recordings",
            ):
                getattr(tmp_stores, name)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=open_all) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert (
        tmp_stores.attempts.increment(RunScope(thread_id="t", run_id="r", path=())) == 1
    )


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_a_run_lists_its_recordings_in_byte_order(tmp_stores):
    paths = [("agent:0.0", "llm:0"), ("Agent:0.0", "llm:0"), ("a b",), ("a-b",)]
    for path in paths:
        tmp_stores.recordings.put(
            Recording(
                thread_id="t",
                run_id="r",
                path=path,
                attempt=1,
                kind="model",
                request_hash="r" * 64,
                result=None,
            )
        )
    listed = [r.path for r in tmp_stores.recordings.run("r")]
    assert listed == [
        ("Agent:0.0", "llm:0"),
        ("a b",),
        ("a-b",),
        ("agent:0.0", "llm:0"),
    ]


@pytest.mark.parametrize("tmp_stores", BOTH, indirect=True)
def test_a_run_keeps_its_cap_exactly(tmp_stores):
    run = RecordedRun(
        thread_id="t", run_id="r", agent="a", task="go", max_cost_usd=0.123456789
    )
    tmp_stores.recordings.begin(run)
    assert tmp_stores.recordings.started("r") == run
