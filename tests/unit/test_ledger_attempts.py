"""Ticket #4: idempotency ledger and attempts, through stores, ports and the plain host."""

import asyncio
import hashlib
import multiprocessing
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from contract.ledger import LedgerEntry, LedgerExtension
from contract.sqlite import SQLiteAttemptStore, SQLiteLedgerStore
from kernel.effects import CallLLM, EffectResult, ToolFailure
from kernel.ids import RunScope, idempotency_key
from kernel.ports import ToolContext
from kernel.steps import ToolStep
from ports.jsonschema import JsonSchemaValidator
from tests.harness import host
from tests.support import (
    FakeService,
    ScriptBrain,
    ScriptedModel,
    Tools,
    call,
    response,
    spec,
)

SCOPE = RunScope(thread_id="thréad", run_id="run", path=("agent:0.0", "tool:0.0"))


def run(tmp_path, tool_spec, tools, **options):
    """One brain, one call to `tool_spec`, through the ledger and the plain host."""
    brain = ScriptBrain([[call()]], tools=[tool_spec])
    h = host(
        tmp_path,
        [brain],
        tools=tools,
        extensions=[LedgerExtension(SQLiteLedgerStore(tmp_path / "harness.sqlite"))],
        validator=JsonSchemaValidator(),
        **options,
    )
    return brain, h


def context(key="scope-key", **options):
    return ToolContext(
        scope=SCOPE, idempotency_key=key, attempt=1, spec=spec(risk="write", **options)
    )


# Key ---------------------------------------------------------------------------


def test_idempotency_key_is_sha256_of_compact_utf8_json():
    payload = '["thréad","run",["agent:0.0","tool:0.0"]]'.encode()
    assert idempotency_key(SCOPE) == hashlib.sha256(payload).hexdigest()
    other_run = SCOPE.model_copy(update={"run_id": "run2"})
    assert idempotency_key(SCOPE) != idempotency_key(other_run)


# Stores ------------------------------------------------------------------------


def test_stores_share_one_wal_file(tmp_path):
    db = tmp_path / "fresh.sqlite"
    SQLiteLedgerStore(db)
    SQLiteAttemptStore(db)
    with sqlite3.connect(db) as conn:
        assert conn.execute("pragma journal_mode").fetchone()[0] == "wal"
        tables = {row[0] for row in conn.execute("select name from sqlite_master")}
    assert {"ledger", "attempts"} <= tables


def test_ledger_store_round_trips_and_guards_entries(tmp_path):
    store = SQLiteLedgerStore(tmp_path / "h.sqlite")
    assert store.get("k") is None
    store.start("k")
    assert store.get("k") == LedgerEntry(status="started")
    with pytest.raises(KeyError):
        store.start("k")
    result = EffectResult(effect_id="tool:0.0", error_kind="permanent", error="no")
    store.finish("k", result)
    store.clear("k")  # a done entry is never cleared
    other = EffectResult(effect_id="tool:0.0", value="later")
    store.finish("k", other)  # nor overwritten
    again = SQLiteLedgerStore(tmp_path / "h.sqlite").get("k")
    assert again == LedgerEntry(status="done", result=result)


def test_only_one_connection_can_claim_a_new_key(tmp_path):
    store = SQLiteLedgerStore(tmp_path / "h.sqlite")

    def claim(_):
        try:
            store.start("same key")
        except KeyError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as workers:
        assert sum(workers.map(claim, range(8))) == 1


def test_attempts_count_per_scope_across_connections_and_threads(tmp_path):
    db = tmp_path / "h.sqlite"
    first = SQLiteAttemptStore(db)
    assert first.increment(SCOPE) == 1
    assert SQLiteAttemptStore(db).increment(SCOPE) == 2
    sibling = SCOPE.model_copy(update={"path": ("agent:0.0", "tool:0.1")})
    assert first.increment(sibling) == 1
    llm = SCOPE.model_copy(update={"path": ("llm:0",)})
    seen = []

    def bump():
        store = SQLiteAttemptStore(db)
        seen.extend(store.increment(llm) for _ in range(20))

    workers = [threading.Thread(target=bump) for _ in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert sorted(seen) == list(range(1, 81))


# Ledger port -------------------------------------------------------------------


async def test_started_idempotent_call_reruns_with_the_same_key(tmp_path):
    """A crash between send and record: the service dedupes on the key."""
    store = SQLiteLedgerStore(tmp_path / "h.sqlite")
    store.start("scope-key")
    tools = Tools({"receipt": 1})
    port = LedgerExtension(store).wrap_tools(tools)
    assert await port.run(call().call, context(idempotent=True)) == {"receipt": 1}
    assert [c.idempotency_key for _, c in tools.calls] == ["scope-key"]
    assert store.get("scope-key").status == "done"


async def test_nothing_sent_on_replay_cannot_clear_an_earlier_possible_send(tmp_path):
    store = SQLiteLedgerStore(tmp_path / "h.sqlite")
    store.start("scope-key")
    tools = Tools(ToolFailure("retryable", "connection refused", nothing_sent=True))
    with pytest.raises(ToolFailure) as failed:
        await (
            LedgerExtension(store)
            .wrap_tools(tools)
            .run(call().call, context(idempotent=True))
        )
    assert failed.value.kind == "unknown_outcome"
    assert store.get("scope-key").status == "started"


async def test_read_tools_pass_through_the_ledger(tmp_path):
    store = SQLiteLedgerStore(tmp_path / "h.sqlite")
    ctx = context().model_copy(update={"spec": spec(risk="read")})
    port = LedgerExtension(store).wrap_tools(Tools("fresh"))
    assert await port.run(call().call, ctx) == "fresh"
    assert store.get("scope-key") is None


# Tool step through the host ----------------------------------------------------


async def test_in_step_retries_share_one_attempt_and_one_key(tmp_path):
    attempts = SQLiteAttemptStore(tmp_path / "harness.sqlite")
    tools = Tools(ToolFailure("retryable", "429", nothing_sent=True))
    brain, h = run(
        tmp_path, spec(risk="write", max_attempts=3), tools, attempts=attempts
    )
    await h.start("thread", "test", "task")
    contexts = [ctx for _, ctx in tools.calls]
    assert [ctx.attempt for ctx in contexts] == [1, 1, 1]
    assert len({ctx.idempotency_key for ctx in contexts}) == 1
    # The counter is durable and keyed by run scope: the next step entry is attempt 2.
    assert attempts.increment(contexts[0].scope) == 2
    assert brain.folded[0][0].error_kind == "retryable"


async def test_every_step_counts_its_attempt_first(tmp_path):
    db = tmp_path / "harness.sqlite"
    store = SQLiteAttemptStore(db)
    trace = []

    class Attempts:
        def increment(self, scope):
            trace.append(("attempt", scope.path))
            return store.increment(scope)

    class Model(ScriptedModel):
        async def complete(self, request):
            trace.append(("llm", request.path))
            return await super().complete(request)

    def tool(call, ctx):
        trace.append(("tool", ctx.scope.path))
        return "ok"

    brain = ScriptBrain(
        [[CallLLM(effect_id="llm:0", messages=[])], [call()]], tools=[spec()]
    )
    status = await host(
        tmp_path,
        [brain],
        tools=Tools(tool),
        model=Model({("llm:0",): response("hi")}),
        attempts=Attempts(),
        validator=JsonSchemaValidator(),
    ).start("thread", "test", "task")
    assert trace == [
        ("attempt", ("llm:0",)),
        ("llm", ("llm:0",)),
        ("attempt", ("tool:0.0",)),
        ("tool", ("tool:0.0",)),
    ]
    llm = RunScope(thread_id="thread", run_id=status.run_id, path=("llm:0",))
    assert store.increment(llm) == 2


async def test_non_json_result_is_stored_done_and_never_rerun(tmp_path):
    tools = Tools(lambda call, ctx: object())
    brain, h = run(tmp_path, spec(risk="write", max_attempts=3), tools)
    await h.start("thread", "test", "task")
    result = brain.folded[0][0]
    assert (result.error_kind, result.error) == ("permanent", "non-JSON result")
    ctx = tools.calls[0][1]
    store = SQLiteLedgerStore(tmp_path / "harness.sqlite")
    assert store.get(ctx.idempotency_key).status == "done"
    with pytest.raises(ToolFailure) as error:
        await LedgerExtension(store).wrap_tools(tools).run(call().call, ctx)
    assert error.value.kind == "permanent" and len(tools.calls) == 1


@pytest.mark.parametrize(
    "risk,expected,calls",
    [
        ("write", "unknown_outcome", 1),
        ("irreversible", "unknown_outcome", 1),
        ("read", "retryable", 2),
    ],
)
async def test_timeout_s_is_enforced_at_the_port(tmp_path, risk, expected, calls):
    class Slow(Tools):
        async def run(self, call, ctx):
            self.calls.append((call, ctx))
            await asyncio.sleep(5)

    tools = Slow()
    brain, h = run(tmp_path, spec(risk=risk, timeout_s=0.01, max_attempts=2), tools)
    await h.start("thread", "test", "task")
    assert brain.folded[0][0].error_kind == expected
    assert len(tools.calls) == calls


@pytest.mark.parametrize(
    "risk,expected", [("write", "unknown_outcome"), ("read", "permanent")]
)
async def test_unexpected_tool_exception_is_classified(tmp_path, risk, expected):
    tools = Tools(OSError("connection interrupted"))
    brain, h = run(tmp_path, spec(risk=risk, max_attempts=3), tools)
    await h.start("thread", "test", "task")
    assert brain.folded[0][0].error_kind == expected
    assert len(tools.calls) == 1
    entry = SQLiteLedgerStore(tmp_path / "harness.sqlite").get(
        tools.calls[0][1].idempotency_key
    )
    assert (entry.status if entry else None) == ("started" if risk == "write" else None)


async def test_sent_retryable_on_idempotent_write_is_unknown(tmp_path):
    """A model retry would get a new key, so the service could not dedupe it."""
    tools = Tools(ToolFailure("retryable", "502 after sending"))
    brain, h = run(tmp_path, spec(risk="write", idempotent=True, max_attempts=3), tools)
    await h.start("thread", "test", "task")
    assert brain.folded[0][0].error_kind == "unknown_outcome"
    assert len(tools.calls) == 1


# A real crash between send and record ----------------------------------------


def _commit_then_exit(database, service_path, idempotent):
    class CrashTool:
        async def run(self, call, ctx):
            FakeService(service_path).commit(ctx.idempotency_key, "campaign")
            os._exit(9)

    step = ToolStep(CrashTool(), [LedgerExtension(SQLiteLedgerStore(database))])
    attempt = SQLiteAttemptStore(database).increment(SCOPE)
    tool_spec = spec(risk="write", idempotent=idempotent)
    asyncio.run(step.run(call(), SCOPE, tool_spec, attempt))


@pytest.mark.crash
@pytest.mark.parametrize("idempotent", [False, True])
async def test_crash_after_the_service_commits_never_repeats_it(tmp_path, idempotent):
    database = tmp_path / "harness.sqlite"
    service = FakeService(tmp_path / "service.sqlite")
    process = multiprocessing.get_context("spawn").Process(
        target=_commit_then_exit, args=(database, service.path, idempotent)
    )
    process.start()
    process.join(timeout=30)
    if process.is_alive():
        process.kill()
        process.join()
    assert process.exitcode == 9

    tools = Tools(lambda call, ctx: service.commit(ctx.idempotency_key, "campaign"))
    store = SQLiteLedgerStore(database)
    step = ToolStep(tools, [LedgerExtension(store)])
    resumed = SQLiteAttemptStore(database).increment(SCOPE)
    tool_spec = spec(risk="write", idempotent=idempotent)
    result = await step.run(call(), SCOPE, tool_spec, resumed)

    assert resumed == 2
    key = service.calls()[0]
    assert service.actions() == [(key, "campaign")]
    if idempotent:
        assert service.calls() == [key, key]  # same key, so the service deduped
        assert tools.calls[0][1].attempt == 2
        assert result.value == "paused campaign"
        assert store.get(key).status == "done"
    else:
        assert service.calls() == [key]
        assert tools.calls == []
        assert result.error_kind == "unknown_outcome"
        assert store.get(key).status == "started"


@pytest.mark.parametrize(
    "key", ["", idempotency_key(SCOPE.model_copy(update={"run_id": "other"}))]
)
async def test_irreversible_call_requires_its_own_ledger_key(tmp_path, key):
    store = SQLiteLedgerStore(tmp_path / "harness.sqlite")
    tools = Tools()
    ctx = ToolContext(
        scope=SCOPE, idempotency_key=key, attempt=1, spec=spec(risk="irreversible")
    )

    with pytest.raises(ToolFailure, match="idempotency key") as rejected:
        await LedgerExtension(store).wrap_tools(tools).run(call().call, ctx)

    assert rejected.value.kind == "invalid_args"
    assert rejected.value.nothing_sent
    assert tools.calls == []
    assert store.get(key) is None
