"""F3 (#164): the built-in provider, Harness's memory stores on the stores'
database (ADR 0142). M1 covers the port's promises; these cover what is ours."""

import sqlite3

import pytest

import contract.sqlite as sqlite_stores
import ports.postgres as postgres_stores
from contract.memory import MAX_TEXT, ranked
from features.memory import MemoryExtension
from kernel.context import RunContext
from ports.harness import HarnessMemory
from tests.support import backends

ALICE = "tenant:acme/user:alice"
BOB = "tenant:acme/user:bob"


@pytest.fixture
def memory(tmp_stores):
    return HarnessMemory(tmp_stores.database)


BOTH = pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)


@BOTH
async def test_the_key_is_the_idempotency_keys_and_a_replay_returns_it(memory):
    first = await memory.remember(ALICE, "Alice likes tea", idempotency_key="k1")
    assert (
        await memory.remember(ALICE, "Alice likes tea", idempotency_key="k1") == first
    )
    assert await memory.remember(BOB, "Bob likes tea", idempotency_key="k1") != first
    assert [h.key for h in await memory.recall(ALICE, "tea")] == [first]


@BOTH
async def test_a_forgotten_memory_stays_forgotten_when_its_write_replays(memory):
    key = await memory.remember(ALICE, "Alice likes tea", idempotency_key="k1")
    await memory.forget(ALICE, key, idempotency_key="f1")
    # The remember step runs again after a kill: its receipt answers, nothing is written.
    assert await memory.remember(ALICE, "Alice likes tea", idempotency_key="k1") == key
    assert await memory.recall(ALICE, "tea") == []


@BOTH
async def test_forget_never_reaches_another_scope(memory):
    key = await memory.remember(ALICE, "Alice likes tea", idempotency_key="k1")
    await memory.forget(BOB, key, idempotency_key="f1")
    await memory.forget(ALICE, "not-a-key/../x", idempotency_key="f2")
    assert [h.key for h in await memory.recall(ALICE, "tea")] == [key]


@BOTH
async def test_an_empty_query_lists_the_scope_as_ranked_does(memory):
    texts = ["Alice likes tea", "Alice flies on Fridays", "Alice reads at night"]
    keys = [
        await memory.remember(ALICE, t, idempotency_key=f"k{n}")
        for n, t in enumerate(texts)
    ]
    listed = await memory.recall(ALICE, "", limit=10)
    assert {h.key for h in listed} == set(keys)
    snapshot = {h.key: h.text for h in listed}
    for query in ("alice", "tea fridays", "night", ""):
        assert await memory.recall(ALICE, query, limit=2) == ranked(
            snapshot, query, limit=2
        )


@BOTH
async def test_pin_selects_recent_writes_without_removing_older_memories(
    tmp_stores, monkeypatch
):
    monkeypatch.setattr("ports.harness.PIN_LIMIT", 3)
    monkeypatch.setattr("features.memory.PIN_LIMIT", 3)
    memory = HarnessMemory(tmp_stores.database)
    context = RunContext(tenant_id="acme", user_id="alice", memory_scope="user")
    extension = MemoryExtension(memory)
    keys = [
        await memory.remember(ALICE, f"Note {n}", idempotency_key=str(n))
        for n in range(4)
    ]
    await memory.remember(BOB, "Another scope", idempotency_key="bob")
    assert await memory.remember(ALICE, "Note 0", idempotency_key="0") == keys[0]
    snapshot = await extension.pin_memory(context, "keeper")
    assert set(snapshot.memories or {}) == set(keys[1:])

    await memory.forget(ALICE, keys[-1], idempotency_key="forget")
    next_snapshot = await extension.pin_memory(context, "keeper")
    assert set(next_snapshot.memories or {}) == set(keys[:-1])
    assert set(snapshot.memories or {}) == set(keys[1:])


@BOTH
async def test_a_text_too_long_or_empty_is_refused(memory):
    for text in ("", "x" * (MAX_TEXT + 1)):
        with pytest.raises(ValueError):
            await memory.remember(ALICE, text, idempotency_key="k")


def test_its_tables_come_from_the_migrations(tmp_path):
    """ADR 0102: a new table is a change in `migrations()`; the copies of
    Harness 0.82's SQLite statements match the library's."""
    from pydantic_ai_harness.memory import _sqlite as harness_sqlite

    changes = {m.sql for m in sqlite_stores.migrations()}
    for statement in (
        harness_sqlite._SQLITE_MEMORY_SCHEMA,
        harness_sqlite._SQLITE_OPERATIONS_SCHEMA,
        harness_sqlite._SQLITE_METADATA_SCHEMA,
    ):
        assert statement in changes
    database = tmp_path / "harness.sqlite"
    HarnessMemory(database)
    with sqlite3.connect(database) as db:
        [(version,)] = db.execute("SELECT max(v) FROM harness_migrations")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
    assert version == len(sqlite_stores.migrations())
    assert {"memory_files", "memory_operations", "memory_metadata"} <= tables
    pg = {m.sql for m in postgres_stores.migrations()}
    assert any("agent_memory_operations" in s for s in pg)
    assert any("SEQUENCE IF NOT EXISTS agent_memory_versions" in s for s in pg)


@BOTH
async def test_text_with_placeholders_and_percent_signs_round_trips(memory):
    """The library's statements reach psycopg with asyncpg's `$n` parameters;
    text that looks like SQL placeholders is only ever a value."""
    text = "Alice wants 50% off with the $1 coupon, %s or $2"
    key = await memory.remember(ALICE, text, idempotency_key="k1")
    assert [(h.key, h.text) for h in await memory.recall(ALICE, "coupon")] == [
        (key, text)
    ]


@BOTH
async def test_a_memory_and_its_receipt_carry_the_scopes_tenant(memory, tmp_stores):
    """U63: every row a run writes carries its tenant. The library writes the
    rows; the provider tags them with the tenant its scope names (ADR 0142)."""
    from tests.server import rows, tables

    await memory.remember(ALICE, "Alice likes tea", idempotency_key="k1")
    await memory.remember("tenant:globex", "Globex opens at nine", idempotency_key="k2")
    named = {t: c for t, c in tables(tmp_stores.database).items() if "memory" in t}
    for table, columns in named.items():
        assert "tenant_id" in [c for c, _ in columns], table
    files, receipts = _tables(tmp_stores.database)
    for table in (files, receipts):
        assert rows(tmp_stores.database, table, ["tenant_id"]) == [
            ("acme",),
            ("globex",),
        ]


def _tables(database) -> tuple[str, str]:
    if str(database).startswith("postgresql"):
        return "agent_memory", "agent_memory_operations"
    return "memory_files", "memory_operations"
