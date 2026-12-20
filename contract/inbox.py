"""The inbox (K10, ADR 0084): a run's steers and follow-ups until it reads them.

Any sender `put`s input for a thread's unfinished run. The run `take`s it at a
step boundary, inside a durable step, under the execution's fence (C6): `take`
marks what it returns as read in the same transaction, and gives the same
answer again for the same scope, so a re-run step never loses or repeats input
and a stale executor reads nothing. The read is recorded (E2), so a replay
serves the same input without reading the inbox. A cancel is saved here too, for
the run to see at its next step boundary.

The kernel carries each message as opaque JSON (invariant 15); the brain folds
it into its transcript.
"""

import json
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, Literal, Protocol

from pydantic import BaseModel, JsonValue

from contract.fence import StaleFence, in_force
from contract.rows import json_text, scope_key
from kernel.control import Boundary, InputKind, StopReason
from kernel.ids import RunScope
from kernel.ports import NoActiveRun


class InboxEntry(BaseModel):
    seq: int
    kind: Literal["steer", "follow_up"]
    message: JsonValue


class InboxStore(Protocol):
    def put(self, thread_id: str, run_id: str, kind: str, message: JsonValue) -> int:
        """Save `message` for the run; returns its sequence number. Any sender."""
        raise NotImplementedError

    def take(self, scope: RunScope, kinds: frozenset[str]) -> list[InboxEntry]:
        """The run's unread entries of `kinds`, oldest first, marked read by
        `scope` (the step that reads them); the same answer again for the same
        scope. Fenced: under a stale fence it raises StaleFence and marks nothing."""
        raise NotImplementedError

    def cancel(self, thread_id: str, run_id: str) -> None:
        """Save a cancel for the run; idempotent."""
        raise NotImplementedError

    def cancelled(self, thread_id: str, run_id: str) -> bool:
        raise NotImplementedError


# Shared SQL for the inbox's transactions. Both backends support this subset.
# PostgreSQL locks the run row; SQLite's BEGIN IMMEDIATE serializes its writers.

type Query = Callable[[str, tuple[Any, ...]], Any]

RUNS = """CREATE TABLE IF NOT EXISTS inbox_runs (
    thread_id TEXT NOT NULL, run_id TEXT NOT NULL, tenant_id TEXT,
    phase TEXT NOT NULL DEFAULT 'running', reason TEXT, deadline DOUBLE PRECISION,
    accepts_input INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (thread_id, run_id)
)"""
ENTRIES = """CREATE TABLE IF NOT EXISTS inbox_entries (
    seq {identity}, thread_id TEXT NOT NULL, run_id TEXT NOT NULL, tenant_id TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('steer', 'follow_up')),
    message TEXT NOT NULL, taken INTEGER NOT NULL DEFAULT 0
)"""
UNREAD = """CREATE INDEX IF NOT EXISTS inbox_unread
    ON inbox_entries (thread_id, run_id, seq) WHERE taken = 0"""
READS = """CREATE TABLE IF NOT EXISTS recorded_boundaries (
    thread_id TEXT NOT NULL, run_id TEXT NOT NULL, path TEXT NOT NULL, tenant_id TEXT,
    result TEXT NOT NULL, PRIMARY KEY (thread_id, run_id, path)
)"""
_TENANT = "(SELECT tenant_id FROM threads WHERE thread_id = ?)"
_RUN = " WHERE thread_id = ? AND run_id = ?"


def _check_reader(thread_id: str) -> None:
    fence = in_force()
    if fence is not None and fence.thread_id != thread_id:
        raise StaleFence(
            f"Fence for {fence.thread_id!r} cannot read inbox {thread_id!r}"
        )


class InboxTransactions(InboxStore):
    """A read's result, including an empty read, commits with its read marks."""

    lock_row = ""

    def _inbox_db(self, *, write: bool) -> AbstractContextManager[Query]:
        raise NotImplementedError

    @staticmethod
    def _begin(
        db: Query,
        key: tuple[str, str],
        deadline: float | None,
        phase: str = "running",
        accepts_input: bool = True,
        *,
        configure: bool = False,
    ) -> None:
        db(
            "INSERT INTO inbox_runs (thread_id, run_id, deadline, phase, accepts_input, tenant_id)"
            " VALUES (?, ?, ?, ?, ?, " + _TENANT + ")"
            " ON CONFLICT (thread_id, run_id) DO UPDATE SET"
            " deadline = coalesce(inbox_runs.deadline, excluded.deadline),"
            " accepts_input = excluded.accepts_input"
            " WHERE inbox_runs.phase <> 'closed' AND ? = 1",
            (*key, deadline, phase, int(accepts_input), key[0], int(configure)),
        )

    def begin(
        self,
        thread_id: str,
        run_id: str,
        deadline: float | None,
        *,
        paused: bool = False,
        accepts_input: bool = True,
        configure: bool = True,
    ) -> None:
        with self._inbox_db(write=True) as db:
            self._begin(
                db,
                (thread_id, run_id),
                deadline,
                "paused" if paused else "running",
                accepts_input,
                configure=configure,
            )

    def _lock(self, db: Query, key: tuple[str, str]):
        return db(
            "SELECT phase, reason, deadline, accepts_input FROM inbox_runs"
            + _RUN
            + self.lock_row,
            key,
        ).fetchone()

    def put(self, thread_id: str, run_id: str, kind: str, message: JsonValue) -> int:
        return self._put(thread_id, run_id, kind, message, require_active=False)

    def send(
        self, thread_id: str, run_id: str, kind: InputKind, message: JsonValue
    ) -> int:
        return self._put(thread_id, run_id, kind, message, require_active=True)

    def _put(
        self,
        thread_id: str,
        run_id: str,
        kind: str,
        message: JsonValue,
        *,
        require_active: bool,
    ) -> int:
        key = (thread_id, run_id)
        with self._inbox_db(write=True) as db:
            if not require_active:
                self._begin(db, key, None)
            state = self._lock(db, key)
            if state is None or state[0] == "closed" or state[1] is not None:
                raise NoActiveRun(f"Thread {thread_id!r} has no run accepting input")
            if not state[3]:
                raise ValueError("This run's root brain has no fold_input hook")
            (seq,) = db(
                "INSERT INTO inbox_entries (thread_id, run_id, kind, message, tenant_id)"
                " VALUES (?, ?, ?, ?, " + _TENANT + ") RETURNING seq",
                (*key, kind, json_text(message), thread_id),
            ).fetchone()
            return seq

    def _entries(
        self, db: Query, key: tuple[str, str], kinds: frozenset[str]
    ) -> list[InboxEntry]:
        if not kinds:
            return []
        # The run row serializes senders as well as takers, so a send is wholly
        # before or after this boundary, including one that finishes the run.
        marks = ", ".join("?" for _ in kinds)
        rows = db(
            "UPDATE inbox_entries SET taken = 1"
            + _RUN
            + f" AND taken = 0 AND kind IN ({marks}) RETURNING seq, kind, message",
            (*key, *sorted(kinds)),
        ).fetchall()
        return [
            InboxEntry(seq=seq, kind=kind, message=json.loads(value))
            for seq, kind, value in sorted(rows)
        ]

    def _read(self, db: Query, scope: RunScope):
        key = scope_key(scope)
        return db(
            "SELECT result FROM recorded_boundaries" + _RUN + " AND path = ?", key
        ).fetchone()

    def take(self, scope: RunScope, kinds: frozenset[str]) -> list[InboxEntry]:
        _check_reader(scope.thread_id)
        key = (scope.thread_id, scope.run_id)
        # The public store allows one read of each selector under the same scope.
        read = scope.model_copy(update={"path": (*scope.path, "take", *sorted(kinds))})
        with self._inbox_db(write=True) as db:
            self._begin(db, key, None)
            self._lock(db, key)
            if saved := self._read(db, read):
                return [
                    InboxEntry.model_validate(entry) for entry in json.loads(saved[0])
                ]
            entries = self._entries(db, key, kinds)
            record_boundary(
                db, read, json_text([e.model_dump(mode="json") for e in entries])
            )
            return entries

    def activated(self, scope: RunScope) -> bool:
        _check_reader(scope.thread_id)
        with self._inbox_db(write=False) as db:
            return self._read(db, _activation(scope)) is not None

    def activate(self, scope: RunScope) -> None:
        """A pre-K10 agent reached its first uncached effect."""
        _check_reader(scope.thread_id)
        marker = _activation(scope)
        with self._inbox_db(write=True) as db:
            self._lock(db, (scope.thread_id, scope.run_id))
            if self._read(db, marker) is None:
                record_boundary(db, marker, Boundary().model_dump_json())

    def boundary(
        self,
        scope: RunScope,
        kinds: frozenset[str],
        *,
        finish: bool,
        now: float,
        freeze_empty: bool = False,
    ) -> Boundary:
        _check_reader(scope.thread_id)
        key = (scope.thread_id, scope.run_id)
        with self._inbox_db(write=True) as db:
            phase, reason, deadline, _ = self._lock(db, key)
            if saved := self._read(db, scope):
                return Boundary.model_validate_json(saved[0])
            if freeze_empty:
                # This prefix already decided its effects before the inbox
                # existed. Freeze it before entering the next uncached effect.
                empty = Boundary()
                record_boundary(db, scope, empty.model_dump_json())
                return empty
            if (
                reason is None
                and deadline is not None
                and deadline <= now
                and phase != "closed"
            ):
                reason = "timeout"
                db("UPDATE inbox_runs SET reason = ?" + _RUN, (reason, *key))
            entries = self._entries(db, key, kinds) if reason is None else []
            result = Boundary(
                messages=[entry.message for entry in entries], stop=reason
            )
            record_boundary(db, scope, result.model_dump_json())
            if finish and not entries:
                db("UPDATE inbox_runs SET phase = 'closed'" + _RUN, key)
            return result

    def state(self, thread_id: str, run_id: str):
        with self._inbox_db(write=False) as db:
            return db(
                "SELECT phase, reason, deadline FROM inbox_runs" + _RUN,
                (thread_id, run_id),
            ).fetchone()

    def due_clients(self, now: float) -> list[tuple[str, str, str]]:
        with self._inbox_db(write=False) as db:
            return db(
                "SELECT thread_id, run_id, tenant_id FROM inbox_runs"
                " WHERE phase = 'paused' AND client_deadline <= ? AND tenant_id IS NOT NULL",
                (now,),
            ).fetchall()

    def pause(
        self, thread_id: str, run_id: str, *, client_deadline: float | None = None
    ) -> StopReason | None:
        key = (thread_id, run_id)
        with self._inbox_db(write=True) as db:
            _, reason, _, _ = self._lock(db, key)
            if reason is None:
                db(
                    "UPDATE inbox_runs SET phase = 'paused', client_deadline = ?"
                    + _RUN,
                    (client_deadline, *key),
                )
            return reason

    def phase(self, thread_id: str, run_id: str, phase: str) -> None:
        with self._inbox_db(write=True) as db:
            db(
                "UPDATE inbox_runs SET phase = ?" + _RUN + " AND phase <> 'closed'",
                (phase, thread_id, run_id),
            )

    def cancel(self, thread_id: str, run_id: str) -> None:
        self.stop(thread_id, run_id, "cancelled", create=True)

    def stop(
        self, thread_id: str, run_id: str, reason: StopReason, *, create: bool = False
    ) -> tuple[str, StopReason] | None:
        key = (thread_id, run_id)
        with self._inbox_db(write=True) as db:
            if create:
                self._begin(db, key, None)
            state = self._lock(db, key)
            if state is None or state[0] == "closed":
                return None
            phase, saved, _, _ = state
            if saved is None:
                db("UPDATE inbox_runs SET reason = ?" + _RUN, (reason, *key))
            return phase, saved or reason

    def cancelled(self, thread_id: str, run_id: str) -> bool:
        state = self.state(thread_id, run_id)
        return state is not None and state[1] == "cancelled"


def record_boundary(db: Query, scope: RunScope, result: str) -> None:
    db(
        "INSERT INTO recorded_boundaries (thread_id, run_id, path, result, tenant_id)"
        " VALUES (?, ?, ?, ?, " + _TENANT + ") ON CONFLICT DO NOTHING",
        (*scope_key(scope), result, scope.thread_id),
    )


def read_boundaries(
    db: Query, thread_id: str, run_id: str
) -> dict[tuple[str, ...], Boundary]:
    rows = db(
        "SELECT path, result FROM recorded_boundaries" + _RUN, (thread_id, run_id)
    )
    result = {}
    for path, saved in rows.fetchall():
        parsed = tuple(json.loads(path))
        if not isinstance(json.loads(saved), list):  # direct InboxStore.take entries
            result[parsed] = Boundary.model_validate_json(saved)
    return result


def _activation(scope: RunScope) -> RunScope:
    return scope.model_copy(update={"path": (*scope.path, "k10-activated")})
