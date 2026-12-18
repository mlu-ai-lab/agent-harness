"""How the stores encode and decode their rows: one format for both backends.

The SQLite stores (contract/sqlite.py) and the Postgres stores
(ports/postgres.py) keep the same encodings, so each store's SQL is the only
part that differs. Every stored row depends on these: never change one.
"""

import json
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import JsonValue, TypeAdapter

from contract.approvals import SavedChoice
from contract.audit import AuditLine
from contract.feedback import Feedback
from contract.forks import ForkSource
from contract.ledger import LedgerEntry, LedgerRecord
from contract.recording import RecordedDecision, RecordedRun, Recording
from contract.runs import Stamped, typed
from contract.start_keys import StartKey
from contract.tenancy import APIKey
from contract.timeline import Fact
from kernel.context import RunContext
from kernel.effects import AgentResult, Choice, Decision, EffectResult
from kernel.ids import RunScope
from kernel.version import VersionStamp


def scope_key(scope: RunScope) -> tuple[str, str, str]:
    """A run scope as its (thread id, run id, path) columns."""
    return (
        scope.thread_id,
        scope.run_id,
        json.dumps(list(scope.path), ensure_ascii=False),
    )


def json_text(value: JsonValue) -> str:
    """Compact JSON, as recordings and outbox events are stored."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


type ApprovalRow = tuple[str, bool, str, str | None, str | None]


def approval_row(answer: Decision | SavedChoice) -> ApprovalRow:
    """An answer as its (args_hash, approved, approver, message, choice) columns.

    A decision keeps its M0 columns and no choice. A question's answer (F9)
    keeps the question's hash as `args_hash`, `approved` true (answered), the
    answerer as `approver`, its note as `message`, and the `Choice` as JSON.
    """
    if isinstance(answer, Decision):
        return (
            answer.args_hash,
            answer.approved,
            answer.approver,
            answer.message,
            None,
        )
    choice = answer.choice
    return (
        answer.question_hash,
        choice is not None,
        choice.answerer if choice else "harness",
        choice.note if choice else answer.stopped,
        choice.model_dump_json() if choice else "null",
    )


def approval_answer(row: Sequence[Any]) -> Decision | SavedChoice:
    """An (args_hash, approved, approver, message, choice) row as its answer."""
    args_hash, approved, approver, message, choice = row
    if choice is not None:
        if (
            not approved
            and approver == "harness"
            and message in ("cancelled", "timeout")
        ):
            return SavedChoice(question_hash=args_hash, stopped=message)
        parsed = Choice.model_validate_json(choice)
        return SavedChoice(question_hash=args_hash, choice=parsed)
    return Decision(
        args_hash=args_hash, approved=bool(approved), approver=approver, message=message
    )


_ANSWER: TypeAdapter[Decision | Choice] = TypeAdapter(Decision | Choice)


def ledger_entry(status: str, result: str | None) -> LedgerEntry:
    parsed = None if result is None else EffectResult.model_validate_json(result)
    return LedgerEntry.model_validate({"status": status, "result": parsed})


def ledger_records(
    rows: Sequence[Sequence[Any]], scope: RunScope
) -> list[LedgerRecord]:
    """(path, tool, status, result) rows of one run, kept under `scope`'s path."""
    records = []
    for path, tool, status, result in rows:
        entry_path = tuple(json.loads(path))
        # A path prefix, element by element: agent:0.1 never matches agent:0.10.
        if entry_path[: len(scope.path)] != scope.path:
            continue
        records.append(
            LedgerRecord(path=entry_path, tool=tool, entry=ledger_entry(status, result))
        )
    return sorted(records, key=lambda record: record.path)


def recording(run_id: str, row: Sequence[Any]) -> Recording:
    """A (thread id, path, attempt, kind, request hash, result) row."""
    thread_id, path, attempt, kind, request_hash, result = row
    return Recording(
        thread_id=thread_id,
        run_id=run_id,
        path=tuple(json.loads(path)),
        attempt=attempt,
        kind=kind,
        request_hash=request_hash,
        result=json.loads(result),
    )


def recorded_run(run_id: str, row: Sequence[Any]) -> RecordedRun:
    """Decode a recorded run row, including its optional E1 metadata."""
    thread_id, agent, task, max_cost_usd, context, previous = row[:6]
    trace, finished, redact = row[6:] or (None, None, False)
    return RecordedRun(
        thread_id=thread_id,
        run_id=run_id,
        agent=agent,
        task=task,
        max_cost_usd=max_cost_usd,
        context=RunContext()
        if context is None
        else RunContext.model_validate_json(context),
        previous=None if previous is None else json.loads(previous),
        trace_id=trace,
        finished=None
        if finished is None
        else AgentResult.model_validate_json(finished),
        redact=bool(redact),
    )


def recorded_decision(run_id: str, row: Sequence[Any]) -> RecordedDecision:
    """A (thread id, path, approval id, args hash, decision, stale) row."""
    thread_id, path, approval_id, args_hash, decision, stale = row
    return RecordedDecision(
        thread_id=thread_id,
        run_id=run_id,
        path=tuple(json.loads(path)),
        approval_id=approval_id,
        args_hash=args_hash,
        decision=None if decision is None else _ANSWER.validate_json(decision),
        stale=stale,
    )


def stamp_path(scope: RunScope) -> str:
    """A stamp row's path, encoded as the LangGraph host always has."""
    return json.dumps(scope.path)


def stamped(rows: Sequence[tuple[str, str]]) -> Stamped:
    """(path, stamp) rows, oldest first, as stamps by agent path."""
    stamps: Stamped = {}
    for path, stamp in rows:
        key = tuple(json.loads(path))
        stamps.setdefault(key, []).append(VersionStamp.model_validate_json(stamp))
    return stamps


def answer_rows(
    thread_id: str, given: Mapping[str, object], now: float
) -> list[tuple[str, str, str, float]]:
    """The rows `given`'s typed answers are saved as; untyped ones are left out."""
    return [
        (thread_id, approval_id, decision.model_dump_json(), now)
        for approval_id, answer in given.items()
        if (decision := typed(answer)) is not None
    ]


def still_open(
    saved: Sequence[tuple[str, str, float]], open_ids: Mapping[str, str]
) -> dict[str, tuple[JsonValue, float]]:
    """Saved (approval id, answer, arrival) rows of the questions still open."""
    return {
        approval_id: (json.loads(answer), at)
        for approval_id, answer, at in saved
        if approval_id in open_ids
    }


def audit_row(line: AuditLine) -> tuple[Any, ...]:
    """An audit line as its (at, who, tenant_id, action, thread_id, run_id,
    outcome, detail) columns."""
    return (
        line.at,
        line.who,
        line.tenant_id,
        line.action,
        line.thread_id,
        line.run_id,
        line.outcome,
        json_text(line.detail),
    )


def audit_line(row: Sequence[Any]) -> AuditLine:
    at, who, tenant_id, action, thread_id, run_id, outcome, detail = row
    return AuditLine(
        at=at,
        who=who,
        tenant_id=tenant_id,
        action=action,
        thread_id=thread_id,
        run_id=run_id,
        outcome=outcome,
        detail=json.loads(detail),
    )


def feedback_row(feedback: Feedback) -> tuple[Any, ...]:
    """A feedback as its (thread_id, run_id, tenant_id, user_id, rating, labels,
    comment, at) columns."""
    return (
        feedback.thread_id,
        feedback.run_id,
        feedback.tenant_id,
        feedback.user_id,
        feedback.rating,
        json_text(list[JsonValue](feedback.labels)),
        feedback.comment,
        feedback.at,
    )


def feedback_entry(row: Sequence[Any]) -> Feedback:
    thread_id, run_id, tenant_id, user_id, rating, labels, comment, at = row
    return Feedback(
        thread_id=thread_id,
        run_id=run_id,
        tenant_id=tenant_id,
        user_id=user_id,
        rating=rating,
        labels=json.loads(labels),
        comment=comment,
        at=at,
    )


def api_key(row: Sequence[Any]) -> APIKey:
    """A (key_id, user_id, tenant_id, created_at, revoked_at) row."""
    key_id, user_id, tenant_id, created_at, revoked_at = row
    return APIKey(
        key_id=key_id,
        user_id=user_id,
        tenant_id=tenant_id,
        created_at=created_at,
        revoked_at=revoked_at,
    )


def timeline_fact(row: Sequence[Any]) -> Fact:
    """A (seq, run_id, path, kind, fact) timeline row."""
    seq, run_id, path, kind, fact = row
    return Fact(
        seq=seq,
        run_id=run_id,
        path=tuple(json.loads(path)),
        kind=kind,
        fact=json.loads(fact),
    )


def fork_source(row: Sequence[Any]) -> ForkSource:
    """A (source_thread, source_run, from_step) fork row."""
    thread_id, run_id, from_step = row
    return ForkSource(thread_id=thread_id, run_id=run_id, from_step=from_step)


# The start_keys columns, in the order start_key reads them.
START_KEY_COLUMNS = "tenant_id, key, request, thread_id, after_seq, run_id, claimed_at"


def start_key(row: Sequence[Any]) -> StartKey:
    """A row of START_KEY_COLUMNS."""
    tenant_id, key, request, thread_id, after, run_id, claimed_at = row
    return StartKey(
        tenant_id=tenant_id,
        key=key,
        request=request,
        thread_id=thread_id,
        after=after,
        run_id=run_id,
        claimed_at=claimed_at,
    )
