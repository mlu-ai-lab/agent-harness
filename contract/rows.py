"""How the stores encode and decode their rows: one format for both backends.

The SQLite stores (contract/sqlite.py) and the Postgres stores
(ports/postgres.py) keep the same encodings, and share queries where their SQL agrees.
Each backend opens the connection and owns its transaction.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any

from pydantic import JsonValue, TypeAdapter

from contract.approvals import SavedChoice
from contract.audit import AuditLine
from contract.feedback import Feedback
from contract.files import RunFile, check_window, file_path
from contract.forks import ForkSource
from contract.ledger import LedgerEntry, LedgerRecord
from contract.recording import RecordedDecision, RecordedRun, Recording
from contract.records import EffectRecord
from contract.run_input import task_text
from contract.runs import Stamped, typed
from contract.start_keys import StartKey
from contract.tenancy import APIKey
from contract.timeline import Fact
from contract.version import VersionStamp
from kernel.context import RunContext
from kernel.effects import AgentResult, Choice, Decision, EffectResult
from kernel.ids import RunScope
from kernel.observer import EffectContext

if TYPE_CHECKING:
    from contract.inbox import Query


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
    trace, finished, redact = row[6:9] or (None, None, False)
    if len(row) > 9 and row[9] is not None:
        task = json.loads(row[9])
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
        real_data=len(row) > 10 and bool(row[10]),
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


_TENANT = "(SELECT tenant_id FROM threads WHERE thread_id = ?)"


class _QueryStore:
    def _query(self, *, fenced: bool = False) -> AbstractContextManager[Query]:
        raise NotImplementedError


class _RecordingQueries(_QueryStore):
    """Record and replay the same rows on both engines."""

    _insert_first: str
    _first_conflict: str
    _ask_order: str

    def put(self, recording: Recording) -> None:
        ctx = EffectContext(
            thread_id=recording.thread_id,
            run_id=recording.run_id,
            path=recording.path,
            attempt=recording.attempt,
        )
        self._put(ctx, None, recording)

    def put_effect(
        self, ctx: EffectContext, effect: EffectRecord, recording: Recording | None
    ) -> None:
        self._put(ctx, effect, recording)

    def _put(
        self,
        ctx: EffectContext,
        effect: EffectRecord | None,
        recording: Recording | None,
    ) -> None:
        # The legacy discriminator is used only by replay. E1-only rows
        # carry their actual kind in the effect and never enter the replay view.
        kind = recording.kind if recording is not None else "tool"
        scope = RunScope(thread_id=ctx.thread_id, run_id=ctx.run_id, path=ctx.path)
        with self._query(fenced=True) as query:
            query(
                f"{self._insert_first} INTO recordings (thread_id, run_id, path, attempt,"
                " kind, request_hash, result, effect, replayable, tenant_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, "
                + _TENANT
                + f"){self._first_conflict}",
                (
                    *scope_key(scope),
                    ctx.attempt,
                    kind,
                    "" if recording is None else recording.request_hash,
                    json_text(None if recording is None else recording.result),
                    None if effect is None else effect.model_dump_json(),
                    recording is not None,
                    ctx.thread_id,
                ),
            )

    def run(self, run_id: str) -> list[Recording]:
        with self._query() as query:
            rows = query(
                "SELECT thread_id, path, attempt, kind, request_hash, result"
                " FROM recordings WHERE run_id=? AND replayable"
                " ORDER BY thread_id, path, attempt",
                (run_id,),
            ).fetchall()
        return [recording(run_id, row) for row in rows]

    def effects(self, run_id: str) -> list[EffectRecord]:
        with self._query() as query:
            rows = query(
                "SELECT effect FROM recordings WHERE run_id=? AND effect IS NOT NULL"
                " ORDER BY path, attempt",
                (run_id,),
            ).fetchall()
        return [EffectRecord.model_validate_json(row[0]) for row in rows]

    def begin(self, run: RecordedRun) -> None:
        with self._query(fenced=True) as query:
            query(
                f"{self._insert_first} INTO recorded_runs (run_id, thread_id, agent, task,"
                " max_cost_usd, context, previous, redact, input_message, real_data, tenant_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                + _TENANT
                + f"){self._first_conflict}",
                (
                    run.run_id,
                    run.thread_id,
                    run.agent,
                    task_text(run.task),
                    run.max_cost_usd,
                    run.context.model_dump_json(),
                    None if run.previous is None else json_text(run.previous),
                    run.redact,
                    None if isinstance(run.task, str) else json_text(run.task),
                    run.real_data,
                    run.thread_id,
                ),
            )

    def started(self, run_id: str) -> RecordedRun | None:
        with self._query() as query:
            row = query(
                "SELECT thread_id, agent, task, max_cost_usd, context, previous, trace_id, finished, redact, input_message, real_data"
                " FROM recorded_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
        return None if row is None else recorded_run(run_id, row)

    def trace(self, run_id: str, trace_id: str) -> None:
        with self._query(fenced=True) as query:
            query(
                "UPDATE recorded_runs SET trace_id=? WHERE run_id=? AND trace_id IS NULL",
                (trace_id, run_id),
            )

    def finish(self, run_id: str, result: AgentResult) -> bool:
        with self._query(fenced=True) as query:
            return (
                query(
                    "UPDATE recorded_runs SET finished=? WHERE run_id=? AND finished IS NULL",
                    (result.model_dump_json(), run_id),
                ).rowcount
                == 1
            )

    def decide(self, decided: RecordedDecision) -> None:
        scope = RunScope(
            thread_id=decided.thread_id, run_id=decided.run_id, path=decided.path
        )
        decision = decided.decision
        with self._query(fenced=True) as query:
            query(
                f"{self._insert_first} INTO recorded_asks (thread_id, run_id, path,"
                " approval_id, args_hash, decision, stale, tenant_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, " + _TENANT + f"){self._first_conflict}",
                (
                    *scope_key(scope),
                    decided.approval_id,
                    decided.args_hash,
                    None if decision is None else decision.model_dump_json(),
                    decided.stale,
                    decided.thread_id,
                ),
            )

    def decisions(self, run_id: str) -> list[RecordedDecision]:
        """In the order they were recorded."""
        with self._query() as query:
            rows = query(
                "SELECT thread_id, path, approval_id, args_hash, decision, stale"
                f" FROM recorded_asks WHERE run_id=? ORDER BY {self._ask_order}",
                (run_id,),
            ).fetchall()
        return [recorded_decision(run_id, row) for row in rows]


class _StampQueries(_QueryStore):
    def begin(self, thread_id: str, run_id: str) -> None:
        with self._query(fenced=True) as query:
            query(
                "INSERT INTO langgraph_runs (thread_id, run_id, waiting, tenant_id)"
                " VALUES (?, ?, '[]', " + _TENANT + ") ON CONFLICT (thread_id)"
                " DO UPDATE SET run_id = excluded.run_id, waiting = '[]'",
                (thread_id, run_id, thread_id),
            )

    def paused(self, thread_id: str, waiting: Sequence[tuple[str, ...]]) -> None:
        """The paths of the questions the thread's segment paused on; [] while a
        segment runs, so a kill leaves none."""
        with self._query(fenced=True) as query:
            query(
                "UPDATE langgraph_runs SET waiting = ? WHERE thread_id = ?",
                (json.dumps(list(waiting)), thread_id),
            )

    def waiting(self, thread_id: str) -> list[tuple[str, ...]]:
        with self._query() as query:
            row = query(
                "SELECT waiting FROM langgraph_runs WHERE thread_id = ?", (thread_id,)
            ).fetchone()
        return [] if row is None else [tuple(path) for path in json.loads(row[0])]

    def put(self, scope: RunScope, index: int, stamp: VersionStamp) -> None:
        with self._query(fenced=True) as query:
            query(
                "INSERT INTO langgraph_stamps (thread_id, run_id, path, idx, stamp,"
                " tenant_id) VALUES (?, ?, ?, ?, ?, " + _TENANT + ") ON CONFLICT"
                " (thread_id, run_id, path, idx) DO UPDATE SET stamp = excluded.stamp",
                (
                    scope.thread_id,
                    scope.run_id,
                    stamp_path(scope),
                    index,
                    stamp.model_dump_json(),
                    scope.thread_id,
                ),
            )

    def latest(self, thread_id: str) -> tuple[str, Stamped] | None:
        with self._query() as query:
            run = query(
                "SELECT run_id FROM langgraph_runs WHERE thread_id = ?", (thread_id,)
            ).fetchone()
            if run is None:
                return None
            rows = query(
                "SELECT path, stamp FROM langgraph_stamps WHERE thread_id = ?"
                " AND run_id = ? ORDER BY idx",
                (thread_id, run[0]),
            ).fetchall()
        return run[0], stamped(rows)

    def for_run(self, thread_id: str, run_id: str) -> Stamped:
        with self._query() as query:
            rows = query(
                "SELECT path, stamp FROM langgraph_stamps WHERE thread_id = ?"
                " AND run_id = ? ORDER BY path, idx",
                (thread_id, run_id),
            ).fetchall()
        return stamped(rows)


class _FileQueries(_QueryStore):
    _file_slice: str

    def put(self, scope: RunScope, data: bytes) -> RunFile:
        saved = RunFile(path=file_path(scope), size=len(data))
        with self._query(fenced=True) as query:
            query(
                "INSERT INTO run_files (thread_id, run_id, path, data, tenant_id)"
                " VALUES (?, ?, ?, ?, " + _TENANT + ") ON CONFLICT"
                " (thread_id, run_id, path) DO UPDATE SET data = excluded.data",
                (scope.thread_id, scope.run_id, saved.path, data, scope.thread_id),
            )
        return saved

    def read(
        self,
        thread_id: str,
        run_id: str,
        path: str,
        *,
        offset: int = 0,
        limit: int | None = None,
    ) -> bytes:
        check_window(offset, limit)
        with self._query() as query:
            row = query(
                f"SELECT {self._file_slice} FROM run_files"
                " WHERE thread_id = ? AND run_id = ? AND path = ?",
                (offset + 1, limit, thread_id, run_id, path),
            ).fetchone()
        if row is None:
            raise FileNotFoundError(f"{path!r} is not a file of this run")
        return bytes(row[0])


class _AuditQueries(_QueryStore):
    _audit_tenant_param: str

    def write(self, line: AuditLine) -> None:
        with self._query() as query:
            query(
                "INSERT INTO audit (at, who, tenant_id, action, thread_id, run_id,"
                " outcome, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                audit_row(line),
            )

    def lines(self, *, tenant_id: str | None = None) -> list[AuditLine]:
        with self._query() as query:
            rows = query(
                "SELECT at, who, tenant_id, action, thread_id, run_id, outcome,"
                f" detail FROM audit WHERE {self._audit_tenant_param} IS NULL"
                " OR tenant_id = ? ORDER BY seq",
                (tenant_id, tenant_id),
            ).fetchall()
        return [audit_line(row) for row in rows]


FEEDBACK_COLUMNS = "thread_id, run_id, tenant_id, user_id, rating, labels, comment, at"


class _FeedbackQueries(_QueryStore):
    def add(self, feedback: Feedback) -> None:
        with self._query() as query:
            query(
                f"INSERT INTO feedback ({FEEDBACK_COLUMNS})"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                feedback_row(feedback),
            )

    def run(self, thread_id: str, run_id: str, *, tenant_id: str) -> list[Feedback]:
        with self._query() as query:
            rows = query(
                f"SELECT {FEEDBACK_COLUMNS} FROM feedback WHERE tenant_id = ?"
                " AND thread_id = ? AND run_id = ? ORDER BY seq",
                (tenant_id, thread_id, run_id),
            ).fetchall()
        return [feedback_entry(row) for row in rows]


class _StartKeyQueries(_QueryStore):
    def claim(
        self,
        tenant_id: str,
        key: str,
        *,
        request: str,
        thread_id: str,
        after: int,
        claimed_at: float,
    ) -> StartKey | None:
        with self._query() as query:
            inserted = query(
                "INSERT INTO start_keys (tenant_id, key, request, thread_id, after_seq,"
                " claimed_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (tenant_id, key, request, thread_id, after, claimed_at),
            ).rowcount
            if inserted:
                return None
            row = query(
                f"SELECT {START_KEY_COLUMNS} FROM start_keys"
                " WHERE tenant_id = ? AND key = ?",
                (tenant_id, key),
            ).fetchone()
        assert row is not None  # keys are never deleted once settled
        return start_key(row)

    def get(self, tenant_id: str, key: str) -> StartKey | None:
        with self._query() as query:
            row = query(
                f"SELECT {START_KEY_COLUMNS} FROM start_keys"
                " WHERE tenant_id = ? AND key = ?",
                (tenant_id, key),
            ).fetchone()
        return None if row is None else start_key(row)

    def settle(self, tenant_id: str, key: str, run_id: str) -> None:
        with self._query() as query:
            query(
                "UPDATE start_keys SET run_id = ?"
                " WHERE tenant_id = ? AND key = ? AND run_id IS NULL",
                (run_id, tenant_id, key),
            )

    def release(self, tenant_id: str, key: str, *, claimed_at: float) -> None:
        with self._query() as query:
            query(
                "DELETE FROM start_keys WHERE tenant_id = ? AND key = ?"
                " AND run_id IS NULL AND claimed_at = ?",
                (tenant_id, key, claimed_at),
            )

    def take_over(
        self,
        tenant_id: str,
        key: str,
        *,
        stale_before: float,
        claimed_at: float,
        after: int,
    ) -> bool:
        with self._query() as query:
            return (
                query(
                    "UPDATE start_keys SET claimed_at = ?, after_seq = ?"
                    " WHERE tenant_id = ? AND key = ? AND run_id IS NULL"
                    " AND claimed_at < ?",
                    (claimed_at, after, tenant_id, key, stale_before),
                ).rowcount
                == 1
            )
