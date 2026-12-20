"""Shared SQLite and Postgres schema for F2.5 delivery records."""

from typing import LiteralString

NOTIFICATION_SCHEMA: tuple[LiteralString, ...] = (
    "CREATE INDEX IF NOT EXISTS outbox_tenant_seq ON outbox (tenant_id, seq)",
    "CREATE TABLE IF NOT EXISTS notification_cursor (tenant_id TEXT PRIMARY KEY NOT NULL, seq BIGINT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS notification_devices ("
    " token TEXT PRIMARY KEY, platform TEXT NOT NULL, tenant_id TEXT NOT NULL,"
    " user_id TEXT NOT NULL, after_seq BIGINT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS notification_recipient"
    " ON notification_devices (tenant_id, user_id)",
    "CREATE TABLE IF NOT EXISTS notification_sends ("
    " id TEXT PRIMARY KEY, seq BIGINT NOT NULL, tenant_id TEXT NOT NULL, thread_id TEXT NOT NULL,"
    " run_id TEXT NOT NULL, kind TEXT NOT NULL, token TEXT NOT NULL,"
    " sent INTEGER NOT NULL DEFAULT 0, retry_at DOUBLE PRECISION NOT NULL DEFAULT 0,"
    " UNIQUE (seq, kind, token))",
    "CREATE INDEX IF NOT EXISTS notification_run ON notification_sends (thread_id, run_id)",
    "CREATE INDEX IF NOT EXISTS notification_pending"
    " ON notification_sends (seq) WHERE sent = 0",
)
