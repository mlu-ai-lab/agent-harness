"""Tenant-scoped erasure and the receipt shared by deployment storage add-ons."""

import json
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from hashlib import sha256
from typing import Protocol, runtime_checkable
from uuid import uuid4

from pydantic import BaseModel, Field

from contract.audit import AuditEvent, AuditKind, AuditSink


@runtime_checkable
class EraseStore(Protocol):
    def erase_by_code(self, tenant_id: str, code: str) -> int | PendingErasure:
        """Remove matching data and return the cumulative count for this request.

        A retry must include deletions committed before the last call returned.
        Implementations must scope both the deletion and its receipt to the tenant.
        """
        ...


class PendingErasure:
    """The store accepted deletion and still needs to verify absence."""


@runtime_checkable
class RecheckStore(EraseStore, Protocol):
    def recheck_by_code(self, tenant_id: str, code: str) -> int | PendingErasure:
        """Re-delete matches and report a cumulative count only after confirming absence."""
        ...


class ErasureReceipt(BaseModel):
    removed: dict[str, int]
    pending: list[str] = Field(default_factory=list)
    receipt_id: str | None = None
    alert: bool = False


class ErasureWork(BaseModel):
    receipt: ErasureReceipt
    started: bool = False
    due: float | None = None
    audit: list[AuditEvent] = Field(default_factory=list)


class ErasureJournal(Protocol):
    def lock(self, tenant: str, code: str) -> AbstractContextManager[bool]: ...
    def erasure_work(self, tenant: str, code: str) -> ErasureWork | None: ...
    def save_erasure_work(self, tenant: str, code: str, work: ErasureWork) -> None: ...
    def due_erasures(self, tenant: str, now: float) -> list[str]: ...


RECHECK_DELAY = 24 * 60 * 60
RETRY_DELAY = 60


class ErasureJob:
    def __init__(
        self,
        journal: ErasureJournal,
        stores: Mapping[str, EraseStore],
        *,
        audit: AuditSink | None = None,
    ):
        self.journal, self.stores, self.audit = journal, stores, audit

    def erase(
        self, tenant: str, code: str, *, now: float, delay: float = RECHECK_DELAY
    ) -> ErasureReceipt:
        _validate(tenant, code)
        with self.journal.lock(tenant, code) as acquired:
            if not acquired:
                raise ErasureUnavailable("The erasure is already running")
            work = self.journal.erasure_work(tenant, code)
            if work is None:
                work = ErasureWork(
                    receipt=ErasureReceipt(removed={}, receipt_id=str(uuid4()))
                )
                self._event(work, "erasure_requested", code, now)
                self.journal.save_erasure_work(tenant, code, work)
            self._deliver(tenant, code, work)
            if not work.started:
                receipt = work.receipt
                for name, store in self.stores.items():
                    if name in receipt.removed or name in receipt.pending:
                        continue
                    result = store.erase_by_code(tenant, code)
                    if isinstance(result, PendingErasure):
                        receipt.pending.append(name)
                    else:
                        receipt.removed[name] = result
                    self.journal.save_erasure_work(tenant, code, work)
                work.started = True
                if receipt.pending:
                    work.due = now + delay
                else:
                    self._event(work, "erasure_completed", code, now)
                self.journal.save_erasure_work(tenant, code, work)
                self._deliver(tenant, code, work)
            return work.receipt

    def recheck(self, tenant: str, *, now: float) -> list[ErasureReceipt]:
        receipts = []
        for code in self.journal.due_erasures(tenant, now):
            with self.journal.lock(tenant, code) as acquired:
                if not acquired:
                    continue
                work = self.journal.erasure_work(tenant, code)
                if work is None:
                    continue
                self._deliver(tenant, code, work)
                if work.due is None or work.due > now:
                    continue
                receipts.append(self._recheck(tenant, code, work, now))
        return receipts

    def _recheck(
        self, tenant: str, code: str, work: ErasureWork, now: float
    ) -> ErasureReceipt:
        receipt = work.receipt
        for name in list(receipt.pending):
            store = self.stores.get(name)
            try:
                result = (
                    store.recheck_by_code(tenant, code)
                    if isinstance(store, RecheckStore)
                    else PendingErasure()
                )
            except Exception:
                # The adapter may include request details in its exception.
                result = PendingErasure()
            if isinstance(result, int):
                receipt.removed[name] = result
                receipt.pending.remove(name)
                self.journal.save_erasure_work(tenant, code, work)
        receipt.alert = bool(receipt.pending)
        work.due = now + RETRY_DELAY if receipt.alert else None
        self._event(work, "erasure_rechecked", code, now)
        self._event(
            work, "erasure_alert" if receipt.alert else "erasure_completed", code, now
        )
        self.journal.save_erasure_work(tenant, code, work)
        self._deliver(tenant, code, work)
        return receipt

    def _event(self, work: ErasureWork, kind: AuditKind, code: str, now: float) -> None:
        if self.audit is not None:
            work.audit.append(
                AuditEvent(
                    kind,
                    reader_code=code,
                    event_id=str(uuid4()),
                    occurred_at=now,
                    receipt_id=work.receipt.receipt_id,
                )
            )

    def _deliver(self, tenant: str, code: str, work: ErasureWork) -> None:
        if self.audit is None:
            return
        while work.audit:
            self.audit.emit(work.audit[0])
            work.audit.pop(0)
            self.journal.save_erasure_work(tenant, code, work)


def _validate(tenant_id: str, code: str) -> None:
    if not tenant_id or not code.strip():
        raise ValueError("Erasure requires a tenant and a stand-in code")


def erase_by_code(
    stores: Mapping[str, EraseStore],
    tenant_id: str,
    code: str,
    *,
    audit: AuditSink | None = None,
) -> ErasureReceipt:
    """Erase through stand-alone store bindings; use ErasureJob for durable receipts."""
    _validate(tenant_id, code)
    if audit is not None:
        audit.emit(AuditEvent("erasure_requested", reader_code=code))
    receipt = ErasureReceipt(removed={})
    for name, store in stores.items():
        result = store.erase_by_code(tenant_id, code)
        if isinstance(result, PendingErasure):
            receipt.pending.append(name)
        else:
            receipt.removed[name] = result
    if audit is not None and not receipt.pending:
        audit.emit(AuditEvent("erasure_completed", reader_code=code))
    return receipt


def erasure_key(tenant_id: str, code: str) -> str:
    return sha256(json.dumps([tenant_id, code]).encode()).hexdigest()


def contains_code(value: object, code: str) -> bool:
    """Look inside JSON values and byte payloads, including embedded text."""
    if isinstance(value, str):
        return code in value
    if isinstance(value, bytes | memoryview):
        return code.encode() in bytes(value)
    if isinstance(value, BaseModel):
        return contains_code(value.model_dump(mode="python"), code)
    if isinstance(value, Mapping):
        return any(contains_code(item, code) for pair in value.items() for item in pair)
    if isinstance(value, list | tuple):
        return any(contains_code(item, code) for item in value)
    return False


class ErasureUnavailable(RuntimeError):
    """The composition cannot complete erasure for all its stores."""


class TraceErasureUnwired(ErasureUnavailable):
    """The deployment has an observer without a trace erasure binding."""


class Eraser:
    def __init__(self, remove: Callable[[str, str], int]):
        self.remove = remove

    def erase_by_code(self, tenant_id: str, code: str) -> int:
        return self.remove(tenant_id, code)
