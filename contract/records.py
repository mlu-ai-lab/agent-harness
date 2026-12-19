"""The run record (E1, #225, ADR 0116): a public contract.

What every scorer (E5), the trial runner (E3) and every `RecordSink` read. Its
JSON Schema is pinned in `contract/records.schema.json`: a change to the record
changes `SCHEMA_VERSION` and the pin together, or RR1 fails.

`Harness.record(run_id)` builds it from what the run saved (the recordings, the
ledger and the version stamps); with the guardrails block's redactor, it is
redacted before anyone sees it.

An effect's `kind` is "llm", "human", "tool:<name>" or "agent:<name>", so a
grader can name tools without reading arguments (ADR 0117).
"""

from collections.abc import Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel, JsonValue

from contract.data import Citation
from contract.version import VersionStamp
from kernel.effects import Usage

if TYPE_CHECKING:
    from contract.evals import Score

SCHEMA_VERSION = 1


class EffectRecord(BaseModel):
    path: str  # the effect path, "/"-joined
    kind: str  # "llm", "human", "tool:<name>" or "agent:<name>"
    arguments: JsonValue
    result: JsonValue
    attempts: int
    cost_usd: Decimal | None


class SideEffectRecord(BaseModel):
    path: str
    tool: str
    status: Literal["done", "unknown_outcome"]
    idempotency_key: str


class RunRecord(BaseModel):
    schema_version: int
    thread_id: str
    run_id: str
    trace_id: str | None
    user_id: str | None
    tenant_id: str | None
    input: JsonValue
    answer: JsonValue
    citations: list[Citation]
    effects: list[EffectRecord]
    outcome: list[SideEffectRecord]  # what the ledger committed or left unknown
    stamps: list[VersionStamp]
    usage: Usage
    status: Literal["done", "stopped", "failed"]


class RecordSink(Protocol):
    def export(self, record: RunRecord, scores: Sequence[Score] = ()) -> None:
        """Watch only (invariant 18): the harness logs and swallows its errors."""
        raise NotImplementedError
