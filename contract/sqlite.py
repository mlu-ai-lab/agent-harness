from pathlib import Path

from contract.approvals import ApprovalStore
from contract.attempts import AttemptStore
from contract.ledger import LedgerStore
from contract.outbox import OutboxStore
from contract.pinning import PinStore


class SQLiteLedgerStore(LedgerStore):
    def __init__(self, path: Path):
        raise NotImplementedError


class SQLiteApprovalStore(ApprovalStore):
    def __init__(self, path: Path):
        raise NotImplementedError


class SQLitePinStore(PinStore):
    def __init__(self, path: Path):
        raise NotImplementedError


class SQLiteOutboxStore(OutboxStore):
    def __init__(self, path: Path):
        raise NotImplementedError


class SQLiteAttemptStore(AttemptStore):
    def __init__(self, path: Path):
        raise NotImplementedError
