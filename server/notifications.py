"""Optional F2.5 delivery from the durable run outbox (ADRs 0235 and 0241)."""

import asyncio
import json
import logging
import time
from collections.abc import Generator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from fcntl import LOCK_EX, LOCK_UN, flock
from pathlib import Path
from typing import Annotated, Literal, LiteralString, Protocol, cast
from uuid import uuid4

from pydantic import BaseModel, StringConstraints

from contract.extras import extra_imports
from contract.inbox import Query
from contract.sqlite import connect
from kernel.ports import RunContext
from server.auth import Caller

with extra_imports("server"):
    from fastapi import Depends, FastAPI, Response

logger = logging.getLogger(__name__)
Platform = Literal["ios", "macos"]
KINDS = ("approval", "answer", "finished", "failed")
_BATCH = 512

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS notification_cursor (id INTEGER PRIMARY KEY, seq BIGINT NOT NULL)",
    "INSERT INTO notification_cursor"
    " SELECT 1, COALESCE(MAX(seq), 0) FROM outbox WHERE TRUE"
    " ON CONFLICT (id) DO NOTHING",
    "CREATE TABLE IF NOT EXISTS notification_devices ("
    " token TEXT PRIMARY KEY, platform TEXT NOT NULL, tenant_id TEXT NOT NULL,"
    " user_id TEXT NOT NULL, after_seq BIGINT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS notification_recipient"
    " ON notification_devices (tenant_id, user_id)",
    "CREATE TABLE IF NOT EXISTS notification_sends ("
    " id TEXT PRIMARY KEY, seq BIGINT NOT NULL, thread_id TEXT NOT NULL,"
    " run_id TEXT NOT NULL, kind TEXT NOT NULL, token TEXT NOT NULL,"
    " sent INTEGER NOT NULL DEFAULT 0, retry_at DOUBLE PRECISION NOT NULL DEFAULT 0,"
    " UNIQUE (seq, kind, token))",
    "CREATE INDEX IF NOT EXISTS notification_pending"
    " ON notification_sends (seq) WHERE sent = 0",
)


@dataclass(frozen=True)
class Notification:
    id: str
    run_id: str
    kind: str
    device_token: str
    thread_id: str = ""
    platform: Platform = "ios"


class DeviceUnregistered(Exception):
    """The sender confirmed the token is inactive for its app."""


class NotificationSender(Protocol):
    def send(self, notification: Notification) -> None:
        """Accept a notification. Retries keep the same notification ID."""


class DeviceRegistration(BaseModel):
    device_token: Annotated[
        str,
        StringConstraints(
            min_length=2, max_length=512, pattern=r"^(?:[0-9a-fA-F]{2})+$"
        ),
    ]
    platform: Platform = "ios"


def _kinds(event: dict) -> tuple[str, ...]:
    if event["type"] != "RUN_FINISHED":
        return ()
    outcome = event.get("outcome") or {}
    if outcome.get("type") == "interrupt":
        reasons = {interrupt.get("reason") for interrupt in outcome["interrupts"]}
        return tuple(
            kind
            for reason, kind in (("tool_approval", "approval"), ("question", "answer"))
            if reason in reasons
        )
    status = (event.get("result") or {}).get("status")
    if status == "done":
        return ("finished",)
    if status == "failed":
        return ("failed",)
    return ()


class NotificationDelivery:
    def __init__(
        self,
        database: str | Path,
        *,
        sender: NotificationSender,
        enabled: Mapping[str, bool],
    ) -> None:
        self.database = database
        self.sender = sender
        self.enabled = tuple(kind for kind in KINDS if enabled.get(kind, False))
        with self._locked() as query, self._transaction(query):
            for statement in _SCHEMA:
                query(statement, ())

    @contextmanager
    def _locked(self) -> Generator[Query]:
        """Serialize queue updates and sends across processes without holding a DB write transaction
        during a provider request. The OS or database releases the lock on a crash.
        """
        if isinstance(self.database, str) and self.database.startswith("postgresql://"):
            from contract.migrations import advisory_key
            from ports.postgres import _connection, _unlock

            with _connection(self.database, None) as db:
                schema = db.execute("SELECT current_schema()").fetchone()
                lock = advisory_key(schema, "notifications", "delivery")
                db.execute("SELECT pg_advisory_lock(%s)", (lock,))
                try:
                    yield lambda sql, params: db.execute(
                        cast(LiteralString, sql.replace("?", "%s")), params
                    )
                finally:
                    _unlock(db, lock)
        else:
            path = Path(self.database).resolve()
            lock_path = path.with_name(f"{path.name}.notifications.lock")
            with closing(connect(path)) as db, lock_path.open("a") as lock:
                flock(lock, LOCK_EX)
                try:
                    yield db.execute
                finally:
                    flock(lock, LOCK_UN)

    @contextmanager
    def _transaction(self, query: Query) -> Generator[None]:
        # SQLite must reserve the write lock before reading its outbox snapshot.
        postgres = isinstance(self.database, str) and self.database.startswith(
            "postgresql://"
        )
        query("BEGIN" if postgres else "BEGIN IMMEDIATE", ())
        try:
            yield
        except BaseException:
            query("ROLLBACK", ())
            raise
        else:
            query("COMMIT", ())

    def register(self, who: Caller, device: DeviceRegistration) -> None:
        token = device.device_token.lower()
        identity = (device.platform, who.tenant_id, who.user_id)
        with self._locked() as query, self._transaction(query):
            previous = query(
                "SELECT platform, tenant_id, user_id FROM notification_devices WHERE token = ?",
                (token,),
            ).fetchone()
            if previous == identity:
                return
            # Reassignment must not deliver the previous account's queued alerts.
            query(
                "DELETE FROM notification_sends WHERE token = ? AND sent = 0", (token,)
            )
            query(
                "INSERT INTO notification_devices"
                " (token, platform, tenant_id, user_id, after_seq)"
                " VALUES (?, ?, ?, ?, COALESCE((SELECT MAX(seq) FROM outbox), 0))"
                " ON CONFLICT (token) DO UPDATE SET platform = excluded.platform,"
                " tenant_id = excluded.tenant_id, user_id = excluded.user_id,"
                " after_seq = excluded.after_seq",
                (token, *identity),
            )

    def _queue_events(self, query: Query) -> None:
        cursor = query(
            "SELECT seq FROM notification_cursor WHERE id = 1", ()
        ).fetchone()[0]
        events = query(
            "SELECT seq, key, event, tenant_id FROM outbox WHERE seq > ? ORDER BY seq LIMIT ?",
            (cursor, _BATCH),
        ).fetchall()
        for seq, key, event, tenant in events:
            kinds = set(_kinds(json.loads(event))).intersection(self.enabled)
            if not kinds or tenant is None:
                continue
            thread, run, _ = json.loads(key)
            record = query(
                "SELECT context FROM recorded_runs"
                " WHERE run_id = ? AND thread_id = ? AND tenant_id = ?",
                (run, thread, tenant),
            ).fetchone()
            if record is None or record[0] is None:
                continue
            owner = RunContext.model_validate_json(record[0])
            if owner.tenant_id != tenant or not owner.user_id:
                continue
            devices = query(
                "SELECT token FROM notification_devices"
                " WHERE tenant_id = ? AND user_id = ? AND after_seq < ?",
                (tenant, owner.user_id, seq),
            ).fetchall()
            for kind in sorted(kinds):
                for (token,) in devices:
                    query(
                        "INSERT INTO notification_sends (id, seq, thread_id, run_id, kind, token)"
                        " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (seq, kind, token) DO NOTHING",
                        (str(uuid4()), seq, thread, run, kind, token),
                    )
        if events:
            query(
                "UPDATE notification_cursor SET seq = ? WHERE id = 1", (events[-1][0],)
            )

    def deliver_pending(self) -> None:
        """Queue durable run events and attempt each eligible send in this batch."""
        with self._locked() as query:
            with self._transaction(query):
                self._queue_events(query)
            pending = query(
                "SELECT id, kind FROM notification_sends WHERE sent = 0 AND retry_at <= ?"
                " ORDER BY seq, id",
                (time.time(),),
            ).fetchall()
        for send_id, kind in pending:
            if kind in self.enabled:
                self._send(send_id)

    def _send(self, send_id: str) -> None:
        with self._locked() as query:
            row = query(
                "SELECT s.id, s.run_id, s.kind, s.token, s.thread_id, d.platform"
                " FROM notification_sends s JOIN notification_devices d ON d.token = s.token"
                " WHERE s.id = ? AND s.sent = 0 AND s.retry_at <= ?",
                (send_id, time.time()),
            ).fetchone()
            if row is None:
                return
            notice = Notification(*row)
            try:
                self.sender.send(notice)
            except DeviceUnregistered:
                with self._transaction(query):
                    query(
                        "DELETE FROM notification_devices WHERE token = ?",
                        (notice.device_token,),
                    )
                    query(
                        "DELETE FROM notification_sends WHERE token = ? AND sent = 0",
                        (notice.device_token,),
                    )
            except Exception as error:
                # Transport errors can include the device token or provider request.
                logger.warning(
                    "Notification %s failed (%s)", send_id, type(error).__name__
                )
                query(
                    "UPDATE notification_sends SET retry_at = ? WHERE id = ?",
                    (time.time() + 60, send_id),
                )
            else:
                query("UPDATE notification_sends SET sent = 1 WHERE id = ?", (send_id,))

    async def watch(self, stop: asyncio.Event) -> None:
        """Drain on startup and keep following committed events until shutdown."""
        while not stop.is_set():
            try:
                await asyncio.to_thread(self.deliver_pending)
            except Exception as error:
                logger.error("Notification worker failed (%s)", type(error).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except TimeoutError:
                continue


def install_notification_routes(
    app: FastAPI, *, delivery: NotificationDelivery
) -> None:
    """Install device registration with the same authentication as run routes."""
    from server.app import caller

    @app.post("/notifications/devices", status_code=204)
    def register(
        device: DeviceRegistration, who: Annotated[Caller, Depends(caller)]
    ) -> Response:
        delivery.register(who, device)
        return Response(status_code=204)
