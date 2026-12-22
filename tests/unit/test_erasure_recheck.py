"""R1-S13, C5 and C6: scheduled verification against a durable async store."""

import multiprocessing
import os

import pytest

from contract.erasure import ErasureJob, PendingErasure
from ports.file_audit import FileAudit
from runtimes.langgraph import LangGraphStores
from tests.r1 import CRASH_EXIT, PRIMARY, SECONDARY
from tests.support import backends

TENANT = "synthetic-tenant"
DEADLINE = 100 + 24 * 60 * 60


class AsyncStore:
    def __init__(self, root, *, crash=False, failure=None):
        self.target = root / PRIMARY.code
        self.other = root / SECONDARY.code
        self.crash = crash
        self.failure = failure

    def erase_by_code(self, tenant, code):
        assert (tenant, code) == (TENANT, PRIMARY.code)
        # The external service accepts the request before it deletes anything.
        return PendingErasure()

    def recheck_by_code(self, tenant, code):
        assert (tenant, code) == (TENANT, PRIMARY.code)
        if self.failure == "inconclusive":
            raise TimeoutError("Verification is temporarily unavailable")
        if self.failure:
            return PendingErasure()
        self.target.unlink(missing_ok=True)
        if self.crash:
            os._exit(CRASH_EXIT)
        assert not self.target.exists()
        return 1


class SyncStore:
    def erase_by_code(self, tenant, code):
        return 7


def job(database, root, **options):
    return ErasureJob(
        LangGraphStores(database).erasure,
        {"sync": SyncStore(), "traces": AsyncStore(root, **options)},
        audit=FileAudit(root / "audit.jsonl"),
    )


def crash_during_recheck(database, root):
    job(database, root, crash=True).recheck(TENANT, now=DEADLINE)


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
@pytest.mark.crash
def test_R1_C5_R1_C6_recheck_survives_process_exit(tmp_stores, tmp_path):
    database = tmp_stores.database
    store = AsyncStore(tmp_path)
    store.target.touch()
    store.other.touch()
    operation = job(database, tmp_path)
    pending = operation.erase(TENANT, PRIMARY.code, now=100)
    assert pending.removed == {"sync": 7}
    assert pending.pending == ["traces"]
    assert store.target.exists()

    # Simulate a late copy arriving after the first accepted deletion ran.
    store.target.unlink()
    store.target.touch()
    assert operation.recheck(TENANT, now=DEADLINE - 1) == []
    assert store.target.exists()

    process = multiprocessing.get_context("spawn").Process(
        target=crash_during_recheck, args=(database, tmp_path)
    )
    process.start()
    try:
        process.join(timeout=30)
        assert process.exitcode == CRASH_EXIT
    finally:
        if process.is_alive():
            process.kill()
            process.join()
        process.close()
    assert not store.target.exists()
    assert store.other.exists()

    restarted = job(database, tmp_path)
    (complete,) = restarted.recheck(TENANT, now=DEADLINE)
    assert complete.receipt_id == pending.receipt_id
    assert complete.removed == {"sync": 7, "traces": 1}
    assert complete.pending == []
    assert restarted.recheck(TENANT, now=DEADLINE + 1) == []
    assert restarted.erase(TENANT, PRIMARY.code, now=DEADLINE + 1) == complete
    events = FileAudit.read(tmp_path / "audit.jsonl")
    assert [event["kind"] for event in events] == [
        "erasure_requested",
        "erasure_rechecked",
        "erasure_completed",
    ]
    assert all(event["reader_code"] == PRIMARY.code for event in events)


@pytest.mark.parametrize("failure", ["survives", "inconclusive"])
def test_R1_S13_failed_recheck_stays_open_and_alerts(tmp_path, failure):
    store = AsyncStore(tmp_path)
    store.target.touch()
    operation = job(tmp_path / "db.sqlite", tmp_path, failure=failure)
    pending = operation.erase(TENANT, PRIMARY.code, now=100, delay=10)
    assert operation.recheck(TENANT, now=109) == []
    assert operation.recheck("other-tenant", now=110) == []
    (still_pending,) = operation.recheck(TENANT, now=110)
    assert still_pending.pending == pending.pending
    assert still_pending.alert
    assert store.target.exists()
    assert {event["kind"] for event in FileAudit.read(tmp_path / "audit.jsonl")} == {
        "erasure_requested",
        "erasure_rechecked",
        "erasure_alert",
    }


class InterruptAfterAudit(FileAudit):
    def emit(self, event):
        super().emit(event)
        if event.kind == "erasure_completed":
            raise OSError("Interrupted after the external audit write")


def test_completion_audit_is_deduplicated_after_redelivery(tmp_path):
    audit_path = tmp_path / "audit.jsonl"
    database = tmp_path / "db.sqlite"
    rows = LangGraphStores(database).erasure
    stores = {"traces": AsyncStore(tmp_path)}
    operation = ErasureJob(rows, stores, audit=InterruptAfterAudit(audit_path))
    receipt = operation.erase(TENANT, PRIMARY.code, now=100)
    with pytest.raises(OSError, match="Interrupted"):
        operation.recheck(TENANT, now=DEADLINE)
    restarted = ErasureJob(rows, stores, audit=FileAudit(audit_path))
    assert restarted.recheck(TENANT, now=DEADLINE) == []
    assert (
        restarted.erase(TENANT, PRIMARY.code, now=DEADLINE).receipt_id
        == receipt.receipt_id
    )
    assert [event["kind"] for event in FileAudit.read(audit_path)].count(
        "erasure_completed"
    ) == 1
