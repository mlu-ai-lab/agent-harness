import pytest

from contract.ledger import LedgerExtension
from contract.sqlite import SQLiteLedgerStore
from kernel.effects import ToolFailure
from kernel.ids import RunScope
from kernel.ports import ToolContext
from ports.jsonschema import JsonSchemaValidator
from tests.support import Tools, call, spec


def context(**options):
    return ToolContext(
        scope=RunScope(thread_id="thread", run_id="run", path=("tool:0.0",)),
        idempotency_key="scope-key",
        attempt=1,
        spec=spec(risk="write", **options),
    )


@pytest.mark.xfail(strict=True, reason="#4", raises=NotImplementedError)
@pytest.mark.parametrize("failure", [None, "invalid_args", "permanent"])
async def test_U7_done_and_terminal_errors_are_replayed(tmp_stores, failure):
    store = SQLiteLedgerStore(tmp_stores.database)
    tools = Tools(ToolFailure(failure, "terminal") if failure else {"receipt": "one"})
    wrapped = LedgerExtension(store).wrap_tools(tools)

    async def outcome(port):
        try:
            return await port.run(call().call, context())
        except ToolFailure as error:
            return (error.kind, str(error))

    first = await outcome(wrapped)
    replay = await outcome(
        LedgerExtension(SQLiteLedgerStore(tmp_stores.database)).wrap_tools(tools)
    )
    assert replay == first
    assert len(tools.calls) == 1
    assert store.get("scope-key").status == "done"
    if failure:
        assert first == (failure, "terminal")


@pytest.mark.xfail(strict=True, reason="#4", raises=NotImplementedError)
async def test_U8_unfinished_non_idempotent_call_is_unknown(tmp_stores):
    store = SQLiteLedgerStore(tmp_stores.database)
    store.start("scope-key")
    tools = Tools()
    with pytest.raises(ToolFailure) as error:
        await LedgerExtension(store).wrap_tools(tools).run(call().call, context())
    assert error.value.kind == "unknown_outcome"
    assert tools.calls == []
    assert store.get("scope-key").status == "started"


@pytest.mark.xfail(strict=True, reason="#4", raises=NotImplementedError)
@pytest.mark.parametrize(
    "risk,expected",
    [
        ("write", "unknown_outcome"),
        ("irreversible", "unknown_outcome"),
        ("read", "retryable"),
    ],
)
async def test_U8_timeout_after_send(tmp_stores, risk, expected):
    from tests.harness import host
    from tests.support import ScriptBrain

    tools = Tools(TimeoutError("sent, then timeout"))
    brain = ScriptBrain([[call()]], tools=[spec(risk=risk)])
    await host(
        tmp_stores.database.parent,
        [brain],
        tools=tools,
        extensions=[LedgerExtension(SQLiteLedgerStore(tmp_stores.database))],
        validator=JsonSchemaValidator(),
    ).start("t", "test", "task")
    assert brain.folded[0][0].error_kind == expected
    assert len(tools.calls) == 1


@pytest.mark.xfail(strict=True, reason="#4", raises=NotImplementedError)
@pytest.mark.parametrize(
    "kind,status",
    [
        ("invalid_args", "error"),
        ("retryable", "error"),
        ("permanent", "error"),
        ("unknown_outcome", "unknown"),
    ],
)
async def test_U9_error_mapping(tmp_stores, kind, status):
    from tests.harness import host
    from tests.support import ScriptBrain

    tools = Tools(ToolFailure(kind, "failure", nothing_sent=kind == "retryable"))
    brain = ScriptBrain([[call()]], tools=[spec(risk="write")])
    await host(
        tmp_stores.database.parent,
        [brain],
        tools=tools,
        extensions=[LedgerExtension(SQLiteLedgerStore(tmp_stores.database))],
        validator=JsonSchemaValidator(),
    ).start("t", "test", "task")
    result = brain.folded[0][0]
    assert (result.error_kind, result.status) == (kind, status)
    store = SQLiteLedgerStore(tmp_stores.database)
    assert (store.get(tools.calls[0][1].idempotency_key) is None) == (
        kind == "retryable"
    )


@pytest.mark.xfail(strict=True, reason="#4", raises=NotImplementedError)
@pytest.mark.parametrize(
    "nothing_sent,attempts,expected_calls", [(True, 3, 3), (True, 1, 1), (False, 3, 1)]
)
async def test_U9_retry_only_when_nothing_sent(
    tmp_stores, nothing_sent, attempts, expected_calls
):
    from tests.harness import host
    from tests.support import ScriptBrain

    tools = Tools(
        ToolFailure("retryable", "connection refused", nothing_sent=nothing_sent)
    )
    brain = ScriptBrain([[call()]], tools=[spec(risk="write", max_attempts=attempts)])
    await host(
        tmp_stores.database.parent,
        [brain],
        tools=tools,
        extensions=[LedgerExtension(SQLiteLedgerStore(tmp_stores.database))],
        validator=JsonSchemaValidator(),
    ).start("t", "test", "task")
    result = brain.folded[0][0]
    assert len(tools.calls) == expected_calls
    keys = {ctx.idempotency_key for _, ctx in tools.calls}
    assert len(keys) == 1
    assert result.error_kind == ("retryable" if nothing_sent else "unknown_outcome")
    store = SQLiteLedgerStore(tmp_stores.database)
    assert (store.get(next(iter(keys))) is None) == nothing_sent


@pytest.mark.xfail(strict=True, reason="#4", raises=NotImplementedError)
async def test_U9_third_invalid_argument_strike_is_permanent(tmp_path):
    from tests.harness import host
    from tests.support import ScriptBrain

    brain = ScriptBrain(
        [[call(effect_id=f"tool:{i}.0")] for i in range(3)], tools=[spec()]
    )
    await host(
        tmp_path,
        [brain],
        tools=Tools(ToolFailure("invalid_args", "bad")),
        validator=JsonSchemaValidator(),
    ).start("t", "test", "task")
    assert [r[0].error_kind for r in brain.folded] == [
        "invalid_args",
        "invalid_args",
        "permanent",
    ]


@pytest.mark.xfail(strict=True, reason="#4", raises=NotImplementedError)
async def test_U33_idempotency_key_is_scoped_stable_sha256(tmp_path):
    import hashlib
    import json

    from tests.harness import host
    from tests.support import ScriptBrain

    tools = Tools()
    brain = ScriptBrain([[call()]], tools=[spec(risk="write", idempotent=True)])
    h = host(
        tmp_path,
        [brain],
        tools=tools,
        extensions=[LedgerExtension(SQLiteLedgerStore(tmp_path / "harness.sqlite"))],
        validator=JsonSchemaValidator(),
    )
    first = await h.start("thread", "test", "task")
    second = await h.start("thread", "test", "task")
    assert first.run_id != second.run_id
    for _, ctx in tools.calls:
        payload = json.dumps(
            [ctx.scope.thread_id, ctx.scope.run_id, list(ctx.scope.path)],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        assert ctx.idempotency_key == hashlib.sha256(payload).hexdigest()
    assert len({ctx.idempotency_key for _, ctx in tools.calls}) == 2


@pytest.mark.xfail(strict=True, reason="#4", raises=NotImplementedError)
async def test_U33_retry_keeps_the_same_idempotency_key(tmp_path):
    from tests.harness import host
    from tests.support import ScriptBrain

    def retry_then_succeed(call, ctx):
        if len(tools.calls) == 1:
            raise ToolFailure("retryable", "nothing sent", nothing_sent=True)
        return "committed"

    tools = Tools(retry_then_succeed)
    brain = ScriptBrain(
        [[call()]], tools=[spec(risk="write", idempotent=True, max_attempts=2)]
    )
    result = await host(
        tmp_path,
        [brain],
        tools=tools,
        extensions=[LedgerExtension(SQLiteLedgerStore(tmp_path / "harness.sqlite"))],
        validator=JsonSchemaValidator(),
    ).start("thread", "test", "task")
    assert result.result.status == "done"
    assert len(tools.calls) == 2
    first, second = [ctx for _, ctx in tools.calls]
    assert first.idempotency_key == second.idempotency_key
    assert first.scope == second.scope
    assert brain.folded[0][0].value == "committed"
