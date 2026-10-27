import time

import pytest

from contract.approvals import ApprovalsExtension, args_hash, review
from contract.ledger import LedgerExtension
from contract.sqlite import SQLiteApprovalStore, SQLiteLedgerStore
from kernel.effects import ApprovalRequest, Decision, ToolFailure
from kernel.ids import RunScope
from kernel.ports import Finished, Paused
from ports.jsonschema import JsonSchemaValidator
from tests.harness import host
from tests.support import AutoHuman, ScriptBrain, Tools, call, spec


def request(**changes):
    values = {
        "approval_id": "tool:0.0/ask:0",
        "scope": RunScope(thread_id="t", run_id="r", path=("tool:0.0",)),
        "target_call_id": "call_0",
        "tool": "echo",
        "args": {"value": "yes"},
        "args_hash": args_hash("echo", {"value": "yes"}),
        "expires_at": time.time() + 3600,
    }
    return ApprovalRequest(**(values | changes))


def decision(req, **changes):
    return Decision(
        **({"approved": True, "args_hash": req.args_hash, "approver": "Mi"} | changes)
    )


@pytest.mark.xfail(strict=True, reason="#5", raises=NotImplementedError)
@pytest.mark.parametrize(
    "approved,stale", [(True, False), (False, False), (True, True)]
)
def test_U6_approval_exact_arguments(approved, stale):
    req = request()
    answer = decision(
        req,
        approved=approved,
        args_hash="wrong" if stale else req.args_hash,
        message="declined",
    )
    result = review(req, answer)
    assert result == ("stale" if stale else "approved" if approved else "denied")


@pytest.mark.xfail(strict=True, reason="#5", raises=NotImplementedError)
def test_U6_canonical_hash_fixed_vector():
    assert (
        args_hash("echo", {"b": 2, "a": "é"})
        == "49e493fa5798123cc20245bef128231d1070ca759e23f2a745283802ea00f82b"
    )
    assert args_hash("echo", {"a": "é", "b": 2}) == args_hash(
        "echo", {"b": 2, "a": "é"}
    )


@pytest.mark.xfail(strict=True, reason="#5", raises=NotImplementedError)
@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_U6_non_finite_arguments(number):
    with pytest.raises(ToolFailure) as error:
        args_hash("echo", {"value": number})
    assert error.value.kind == "invalid_args"


@pytest.mark.xfail(strict=True, reason="#8", raises=NotImplementedError)
async def test_U24_invalid_resume_answer_is_asked_again(tmp_path):
    brain = ScriptBrain([[call()]], tools=[spec(requires_approval=True)])
    h = host(
        tmp_path,
        [brain],
        runtime="langgraph",
        extensions=[
            ApprovalsExtension(SQLiteApprovalStore(tmp_path / "harness.sqlite"))
        ],
        validator=JsonSchemaValidator(),
    )
    paused = await h.start("t", "test", "task")
    assert isinstance(paused, Paused)
    again = await h.resume(
        "t", {paused.requests[0].approval_id: {"approved": "nonsense"}}
    )
    assert isinstance(again, Paused)
    assert again.requests and again.run_id == paused.run_id


@pytest.mark.xfail(strict=True, reason="#5", raises=NotImplementedError)
async def test_U24_non_json_side_effect_is_never_repeated(tmp_path):
    tools = Tools(object())
    brain = ScriptBrain([[call()]], tools=[spec(risk="write")])
    h = host(
        tmp_path,
        [brain],
        tools=tools,
        extensions=[LedgerExtension(SQLiteLedgerStore(tmp_path / "harness.sqlite"))],
        validator=JsonSchemaValidator(),
    )
    await h.start("t", "test", "task")
    result = brain.folded[0][0]
    assert result.error_kind == "permanent" and "non-JSON" in result.error
    ctx = tools.calls[0][1]

    replay = LedgerExtension(SQLiteLedgerStore(tmp_path / "harness.sqlite")).wrap_tools(
        tools
    )
    with pytest.raises(ToolFailure) as error:
        await replay.run(call().call, ctx)
    assert error.value.kind == "permanent"
    assert len(tools.calls) == 1


@pytest.mark.xfail(strict=True, reason="#5", raises=NotImplementedError)
@pytest.mark.parametrize("name,gated", [("echo", True), ("secret", False)])
async def test_U25_custom_brain_cannot_bypass_pipeline(tmp_path, name, gated):
    tools = Tools()
    brain = ScriptBrain([[call(name)]], tools=[spec(requires_approval=True)])
    human = AutoHuman(approved=False)
    h = host(
        tmp_path,
        [brain],
        tools=tools,
        human=human,
        extensions=[
            ApprovalsExtension(SQLiteApprovalStore(tmp_path / "harness.sqlite"))
        ],
        validator=JsonSchemaValidator(),
    )
    result = await h.start("t", "test", "task")
    assert isinstance(result, Finished)
    assert tools.calls == []
    if gated:
        assert len(human.requests) == 1
        assert human.requests[0].target_call_id == "call_0"
        assert brain.folded[0][0].error_kind == "permanent"
        assert "test decision" in brain.folded[0][0].error
    else:
        assert human.requests == []
        assert brain.folded[0][0].error_kind == "invalid_args"


@pytest.mark.xfail(strict=True, reason="#5", raises=NotImplementedError)
async def test_U26_repeated_provider_call_id_is_not_effect_identity(tmp_path):
    tools, human = Tools(), AutoHuman()
    brain = ScriptBrain(
        [[call(effect_id=f"tool:{i}.0", args={"value": str(i)})] for i in range(2)],
        tools=[spec(risk="write", requires_approval=True)],
    )
    await host(
        tmp_path,
        [brain],
        tools=tools,
        human=human,
        extensions=[
            LedgerExtension(SQLiteLedgerStore(tmp_path / "harness.sqlite")),
            ApprovalsExtension(SQLiteApprovalStore(tmp_path / "harness.sqlite")),
        ],
        validator=JsonSchemaValidator(),
    ).start("t", "test", "task")
    assert len(tools.calls) == len(human.requests) == 2
    assert len({ctx.idempotency_key for _, ctx in tools.calls}) == 2
    assert len({r.scope.path for r in human.requests}) == 2
    assert {r.target_call_id for r in human.requests} == {"call_0"}


@pytest.mark.xfail(strict=True, reason="#5", raises=NotImplementedError)
@pytest.mark.parametrize("parallel_children", [False, True])
async def test_U27_one_pause_and_partial_answers(tmp_path, parallel_children):
    from kernel.effects import RunAgent

    gated = spec(requires_approval=True)
    if parallel_children:
        brain = ScriptBrain(
            [
                [
                    RunAgent(effect_id=f"agent:0.{i}", agent=f"child{i}", task="small")
                    for i in range(2)
                ]
            ],
            delegates={"d0": "child0", "d1": "child1"},
        )
        children = [
            ScriptBrain([[call()]], name=f"child{i}", tools=[gated]) for i in range(2)
        ]
    else:
        brain = ScriptBrain(
            [[call(effect_id=f"tool:0.{i}", call_id=f"c{i}") for i in range(2)]],
            tools=[gated],
        )
        children = []
    tools = Tools()
    h = host(
        tmp_path,
        [brain, *children],
        runtime="langgraph",
        tools=tools,
        extensions=[
            ApprovalsExtension(SQLiteApprovalStore(tmp_path / "harness.sqlite"))
        ],
        validator=JsonSchemaValidator(),
    )
    paused = await h.start("t", "test", "task")
    assert isinstance(paused, Paused) and len(paused.requests) == 2
    first, second = paused.requests
    again = await h.resume("t", {first.approval_id: decision(first)})
    assert isinstance(again, Paused)
    assert [r.approval_id for r in again.requests] == [second.approval_id]
    done = await h.resume("t", {second.approval_id: decision(second)})
    assert isinstance(done, Finished) and len(tools.calls) == 2


@pytest.mark.xfail(strict=True, reason="#5", raises=NotImplementedError)
async def test_U28_expired_answer_stale_but_recorded_decision_survives(
    tmp_path, monkeypatch
):
    brain = ScriptBrain(
        [[call()]], tools=[spec(requires_approval=True, approval_ttl_s=1)]
    )
    h = host(
        tmp_path,
        [brain],
        runtime="langgraph",
        extensions=[
            ApprovalsExtension(SQLiteApprovalStore(tmp_path / "harness.sqlite"))
        ],
        validator=JsonSchemaValidator(),
    )
    paused = await h.start("t", "test", "task")
    req = paused.requests[0]
    monkeypatch.setattr(time, "time", lambda: req.expires_at + 2)
    again = await h.resume("t", {req.approval_id: decision(req)})
    assert isinstance(again, Paused)
    assert again.requests[0].approval_id != req.approval_id
    fresh = again.requests[0]
    store = SQLiteApprovalStore(tmp_path / "harness.sqlite")
    store.put(fresh.scope, decision(fresh))
    monkeypatch.setattr(time, "time", lambda: fresh.expires_at + 10)
    done = await h.resume("t", {})
    assert isinstance(done, Finished)


@pytest.mark.xfail(strict=True, reason="#5", raises=NotImplementedError)
async def test_U24_non_json_effect_result_is_rejected():
    from kernel.batch import BrainError, run_batch
    from kernel.effects import EffectResult

    class BadRuntime:
        def tool(self, effect):
            async def result():
                return EffectResult.model_construct(
                    effect_id=effect.effect_id, value=object()
                )

            return result()

        def is_control_flow(self, exc):
            return False

    with pytest.raises(BrainError):
        await run_batch([call()], BadRuntime())
