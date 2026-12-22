"""Shared erasure SQL for SQLite and Postgres, using their store transactions."""

import json
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import LiteralString

from contract.erasure import ErasureWork, contains_code, erasure_key
from contract.inbox import Query
from contract.outbox import prefix_end, thread_prefix
from contract.retention import (
    RUN_TABLES,
    THREAD_TABLES,
    EndedRun,
    ended_run,
    spent,
)

ERASURE_SCHEMA: tuple[LiteralString, ...] = (
    "CREATE TABLE IF NOT EXISTS erasure_counts (tenant_id TEXT NOT NULL,"
    " operation TEXT NOT NULL, store TEXT NOT NULL, count BIGINT NOT NULL,"
    " PRIMARY KEY (tenant_id, operation, store))",
    "CREATE TABLE IF NOT EXISTS erasure_pending (tenant_id TEXT NOT NULL,"
    " operation TEXT NOT NULL, thread_id TEXT NOT NULL,"
    " PRIMARY KEY (tenant_id, operation, thread_id))",
    "CREATE TABLE IF NOT EXISTS saved_eval_cases (tenant_id TEXT NOT NULL,"
    " case_id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY (tenant_id, case_id))",
)


RECHECK_SCHEMA: tuple[LiteralString, ...] = (
    "CREATE TABLE IF NOT EXISTS erasure_receipts (tenant_id TEXT NOT NULL,"
    " code TEXT NOT NULL, due DOUBLE PRECISION, has_audit INTEGER NOT NULL,"
    " work TEXT NOT NULL, PRIMARY KEY (tenant_id, code))",
    "CREATE INDEX IF NOT EXISTS erasure_rechecks ON erasure_receipts (tenant_id, due)"
    " WHERE due IS NOT NULL OR has_audit = 1",
    "CREATE TABLE IF NOT EXISTS erasure_trace_refs (tenant_id TEXT NOT NULL,"
    " operation TEXT NOT NULL, trace_id TEXT NOT NULL, seen INTEGER NOT NULL DEFAULT 0,"
    " PRIMARY KEY (tenant_id, operation, trace_id))",
)


MEMORY_SCOPES = (
    "CREATE TABLE IF NOT EXISTS memory_scope_owners"
    " (prefix TEXT PRIMARY KEY, tenant_id TEXT NOT NULL)"
)


class ErasureRows:
    def __init__(
        self,
        read: Callable[[], AbstractContextManager[Query]],
        transaction: Callable[[], AbstractContextManager[Query]],
        lock: Callable[[str, str], AbstractContextManager[bool]],
        *,
        postgres: bool,
    ):
        self.read, self.transaction, self.lock = read, transaction, lock
        self.memory_table = "agent_memory" if postgres else "memory_files"
        self.lock_outbox = postgres
        self.outbox_key = 'key COLLATE "C"' if postgres else "key"

    def erasure_work(self, tenant: str, code: str) -> ErasureWork | None:
        with self.read() as query:
            row = query(
                "SELECT work FROM erasure_receipts WHERE tenant_id = ? AND code = ?",
                (tenant, code),
            ).fetchone()
        return None if row is None else ErasureWork.model_validate_json(row[0])

    def save_erasure_work(self, tenant: str, code: str, work: ErasureWork) -> None:
        with self.transaction() as query:
            query(
                "INSERT INTO erasure_receipts VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT (tenant_id, code) DO UPDATE SET due = excluded.due,"
                " has_audit = excluded.has_audit, work = excluded.work",
                (tenant, code, work.due, int(bool(work.audit)), work.model_dump_json()),
            )

    def due_erasures(self, tenant: str, now: float) -> list[str]:
        with self.read() as query:
            return [
                row[0]
                for row in query(
                    "SELECT code FROM erasure_receipts WHERE tenant_id = ?"
                    " AND (due <= ? OR has_audit = 1) ORDER BY due, code",
                    (tenant, now),
                )
            ]

    def remember_trace(
        self, tenant: str, operation: str, trace_id: str, *, seen: bool = False
    ) -> None:
        with self.transaction() as query:
            query(
                "INSERT INTO erasure_trace_refs VALUES (?, ?, ?, ?)"
                " ON CONFLICT (tenant_id, operation, trace_id) DO UPDATE"
                " SET seen = excluded.seen WHERE excluded.seen = 1",
                (tenant, operation, trace_id, int(seen)),
            )

    def trace_refs(self, tenant: str, operation: str) -> dict[str, bool]:
        with self.read() as query:
            return {
                trace_id: bool(seen)
                for trace_id, seen in query(
                    "SELECT trace_id, seen FROM erasure_trace_refs"
                    " WHERE tenant_id = ? AND operation = ? ORDER BY trace_id",
                    (tenant, operation),
                )
            }

    def threads(self, tenant_id: str) -> list[str]:
        with self.read() as query:
            return [
                row[0]
                for row in query(
                    "SELECT thread_id FROM threads WHERE tenant_id = ? ORDER BY thread_id",
                    (tenant_id,),
                )
            ]

    def matches_thread(self, thread: str, code: str) -> bool:
        with self.read() as query:
            for table in (*RUN_TABLES, *THREAD_TABLES):
                rows = query(f"SELECT * FROM {table} WHERE thread_id = ?", (thread,))
                if any(contains_code(row, code) for row in rows):
                    return True
            return any(
                contains_code(row, code)
                for row in query(
                    f"SELECT key, event FROM outbox WHERE {self.outbox_key} >= ? AND {self.outbox_key} < ?",
                    _outbox_bounds(thread),
                )
            ) or any(
                contains_code(row, code)
                for row in query(
                    "SELECT l.result, l.client_execution FROM ledger l"
                    " JOIN ledger_scopes s ON l.key = s.key WHERE s.thread_id = ?",
                    (thread,),
                )
            )

    def pending(self, tenant_id: str, operation: str) -> set[str]:
        with self.read() as query:
            return {
                row[0]
                for row in query(
                    "SELECT thread_id FROM erasure_pending WHERE tenant_id = ? AND operation = ?",
                    (tenant_id, operation),
                )
            }

    def plan_thread(self, tenant_id: str, operation: str, thread: str) -> None:
        with self.transaction() as query:
            query(
                "INSERT INTO erasure_pending (tenant_id, operation, thread_id) VALUES (?, ?, ?)"
                " ON CONFLICT DO NOTHING",
                (tenant_id, operation, thread),
            )

    def erase_thread(self, operation: str, tenant_id: str, thread: str) -> None:
        """Delete one fenced session and commit its counts with the deletes."""
        with self.transaction() as query:
            if self.lock_outbox:
                query("LOCK TABLE outbox IN EXCLUSIVE MODE", ())
            events = query(
                f"DELETE FROM outbox WHERE {self.outbox_key} >= ? AND {self.outbox_key} < ? RETURNING seq, key, event, at",
                _outbox_bounds(thread),
            ).fetchall()
            latest = {}
            for seq, key, event, at in sorted(events):
                _, run_id, run = ended_run(key, event, at, tenant_id)
                latest[run_id] = (seq, at, run)
            records = query(
                "DELETE FROM recorded_runs WHERE thread_id = ? RETURNING run_id",
                (thread,),
            ).fetchall()
            recordings = query(
                "DELETE FROM recordings WHERE thread_id = ? RETURNING run_id",
                (thread,),
            ).fetchall()
            ledger = {}
            for key, run_id, path in query(
                "SELECT key, run_id, path FROM ledger_scopes WHERE thread_id = ?",
                (thread,),
            ).fetchall():
                ledger.setdefault(run_id, []).append(key)
                query(
                    "UPDATE ledger SET result = CASE WHEN status = 'done' THEN ? ELSE result END,"
                    " client_execution = NULL WHERE key = ?",
                    (spent(path), key),
                )
            for table in (*RUN_TABLES, *THREAD_TABLES, "ledger_scopes"):
                if table not in {"recorded_runs", "recordings"}:
                    query(f"DELETE FROM {table} WHERE thread_id = ?", (thread,))
            for run_id in set(latest) | set(ledger) | {row[0] for row in records}:
                seq, at, ended = latest.get(run_id, (None, None, None))
                query(
                    "INSERT INTO retention_stubs"
                    " (thread_id, run_id, tenant_id, ledger_keys, cost_usd, ended_at, last_seq)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (
                        thread,
                        run_id,
                        tenant_id,
                        json.dumps(sorted(ledger.get(run_id, []))),
                        ended.cost_usd if isinstance(ended, EndedRun) else None,
                        at or 0,
                        seq,
                    ),
                )
            _add(query, tenant_id, operation, "run_records", len(records))
            _add(query, tenant_id, operation, "recordings", len(recordings))
            _add(query, tenant_id, operation, "sessions", 1)
            query(
                "DELETE FROM erasure_pending WHERE tenant_id = ? AND operation = ? AND thread_id = ?",
                (tenant_id, operation, thread),
            )

    def count(self, tenant_id: str, operation: str, store: str) -> int:
        with self.read() as query:
            row = query(
                "SELECT count FROM erasure_counts WHERE tenant_id = ? AND operation = ? AND store = ?",
                (tenant_id, operation, store),
            ).fetchone()
        return 0 if row is None else int(row[0])

    def erase_memory(self, tenant_id: str, code: str) -> int:
        operation = erasure_key(tenant_id, code)
        with self.transaction() as query:
            removed = query(
                f"DELETE FROM {self.memory_table} WHERE (tenant_id = ?"
                " OR (tenant_id IS NULL AND EXISTS (SELECT 1 FROM memory_scope_owners"
                " WHERE prefix = substr(path, 1, 65) AND tenant_id = ?)))"
                " AND replace(content, ?, '') <> content RETURNING path",
                (tenant_id, tenant_id, code),
            ).fetchall()
            _add(query, tenant_id, operation, "memory", len(removed))
        return self.count(tenant_id, operation, "memory")

    def real_data_run(self, thread_id: str, run_id: str) -> bool:
        with self.read() as query:
            row = query(
                "SELECT real_data FROM recorded_runs WHERE thread_id = ? AND run_id = ?",
                (thread_id, run_id),
            ).fetchone()
        return row is not None and bool(row[0])

    def save_eval(self, tenant_id: str, case_id: str, payload: str) -> None:
        with self.transaction() as query:
            query(
                "INSERT INTO saved_eval_cases (tenant_id, case_id, payload) VALUES (?, ?, ?)"
                " ON CONFLICT (tenant_id, case_id) DO NOTHING",
                (tenant_id, case_id, payload),
            )

    def eval_case(self, tenant_id: str, case_id: str) -> str | None:
        with self.read() as query:
            row = query(
                "SELECT payload FROM saved_eval_cases WHERE tenant_id = ? AND case_id = ?",
                (tenant_id, case_id),
            ).fetchone()
        return None if row is None else str(row[0])

    def erase_evals(self, tenant_id: str, code: str) -> int:
        operation = erasure_key(tenant_id, code)
        with self.transaction() as query:
            removed = query(
                "DELETE FROM saved_eval_cases WHERE tenant_id = ?"
                " AND replace(payload, ?, '') <> payload RETURNING case_id",
                (tenant_id, code),
            ).fetchall()
            _add(query, tenant_id, operation, "eval_cases", len(removed))
        return self.count(tenant_id, operation, "eval_cases")


def _outbox_bounds(thread: str) -> tuple[str, str]:
    lower = thread_prefix(thread)
    return lower, prefix_end(lower)


def _add(query: Query, tenant_id: str, operation: str, store: str, count: int) -> None:
    query(
        "INSERT INTO erasure_counts (tenant_id, operation, store, count) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (tenant_id, operation, store) DO UPDATE"
        " SET count = erasure_counts.count + excluded.count",
        (tenant_id, operation, store, count),
    )
