"""Tenant-scoped erasure and the receipt shared by deployment storage add-ons."""

import json
from collections.abc import Callable, Mapping
from hashlib import sha256
from typing import Protocol, runtime_checkable

from pydantic import BaseModel

from contract.audit import AuditEvent, AuditSink


@runtime_checkable
class EraseStore(Protocol):
    def erase_by_code(self, tenant_id: str, code: str) -> int:
        """Remove matching data and return the cumulative count for this request.

        A retry must include deletions committed before the last call returned.
        Implementations must scope both the deletion and its receipt to the tenant.
        """
        ...


class ErasureReceipt(BaseModel):
    removed: dict[str, int]


def erase_by_code(
    stores: Mapping[str, EraseStore],
    tenant_id: str,
    code: str,
    *,
    audit: AuditSink | None = None,
) -> ErasureReceipt:
    if not tenant_id or not code.strip():
        raise ValueError("Erasure requires a tenant and a stand-in code")
    if audit is not None:
        audit.emit(AuditEvent("erasure_requested", reader_code=code))
    removed = {
        name: store.erase_by_code(tenant_id, code) for name, store in stores.items()
    }
    if audit is not None:
        audit.emit(AuditEvent("erasure_completed", reader_code=code))
    return ErasureReceipt(removed=removed)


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
