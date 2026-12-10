"""Every store on Postgres (ADR 0046): the one module that imports psycopg.

Each class implements the contract/ protocol its SQLite twin does, and every
one takes the same URL. The URL names the database; its `search_path` option
names the schema (tests: a fresh schema each). Tables are created if missing.
The outbox assigns sequence numbers in commit order: a reader reading after N
never misses a later commit with a lower number.
"""

from collections.abc import Sequence

from contract.approvals import ApprovalStore
from contract.attempts import AttemptStore
from contract.fence import ThreadLock
from contract.ledger import LedgerIndex, LedgerStore
from contract.outbox import OutboxStore
from contract.pinning import PinStore
from contract.recording import RecordingStore, RunRecords
from contract.runs import AnswerStore, SegmentStore, StampLog


class PostgresLedgerStore(LedgerStore, LedgerIndex):
    def __init__(self, url: str):
        raise NotImplementedError("#96: PostgresLedgerStore")


class PostgresApprovalStore(ApprovalStore):
    def __init__(self, url: str):
        raise NotImplementedError("#96: PostgresApprovalStore")


class PostgresPinStore(PinStore):
    def __init__(self, url: str):
        raise NotImplementedError("#96: PostgresPinStore")


class PostgresAttemptStore(AttemptStore):
    def __init__(self, url: str):
        raise NotImplementedError("#96: PostgresAttemptStore")


class PostgresOutboxStore(OutboxStore):
    def __init__(self, url: str):
        raise NotImplementedError("#96: PostgresOutboxStore")


class PostgresRecordingStore(RecordingStore, RunRecords):
    def __init__(self, url: str):
        raise NotImplementedError("#96: PostgresRecordingStore")


class PostgresStampLog(StampLog):
    """Also keeps the `waiting` paths a clean pause saves (#80)."""

    def __init__(self, url: str):
        raise NotImplementedError("#97: PostgresStampLog")

    def paused(self, thread_id: str, waiting: Sequence[tuple[str, ...]]) -> None:
        raise NotImplementedError("#97: PostgresStampLog.paused")

    def waiting(self, thread_id: str) -> list[tuple[str, ...]]:
        raise NotImplementedError("#97: PostgresStampLog.waiting")


class PostgresSegmentStore(SegmentStore):
    def __init__(self, url: str):
        raise NotImplementedError("#97: PostgresSegmentStore")


class PostgresAnswerStore(AnswerStore):
    def __init__(self, url: str):
        raise NotImplementedError("#97: PostgresAnswerStore")


class PostgresThreadLock(ThreadLock):
    """A session advisory lock on a connection held for the execution, plus a
    token row per thread (C6, ADR 0050)."""

    def __init__(self, url: str):
        raise NotImplementedError("#98: PostgresThreadLock")
