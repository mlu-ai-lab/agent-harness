import pytest
from pydantic import BaseModel

from contract.approvals import ApprovalsExtension
from contract.ledger import LedgerExtension
from contract.sqlite import SQLiteApprovalStore, SQLiteLedgerStore
from kernel.agent import DelegationError, FailClosed, build_registry, make_agent
from kernel.batch import StateNotSerialisable
from kernel.effects import CallLLM, ModelFailure, RunAgent
from ports.jsonschema import JsonSchemaValidator
from tests.harness import host
from tests.support import ScriptBrain, Tools, call, spec


@pytest.mark.xfail(strict=True, reason="#3", raises=NotImplementedError)
@pytest.mark.parametrize(
    "options",
    [{"risk": "write"}, {"risk": "irreversible"}, {"requires_approval": True}],
)
def test_U16_required_guarantees_fail_closed(options):
    with pytest.raises(FailClosed):
        make_agent(ScriptBrain(tools=[spec(**options)]))


@pytest.mark.xfail(strict=True, reason="#6", raises=NotImplementedError)
@pytest.mark.parametrize("status", ["stopped", "failed"])
@pytest.mark.parametrize("tool_outcome", ["done", "unknown_outcome"])
async def test_U18_child_isolation_paths_and_partial_outcome(
    tmp_path, status, tool_outcome
):
    from kernel.effects import ToolFailure
    from tests.support import ScriptedModel

    parent = ScriptBrain(
        [[RunAgent(effect_id="agent:0.0", agent="child", task="small task")]],
        delegates={"child": "child"},
        finish="parent-private-transcript",
    )
    if status == "stopped":
        child = ScriptBrain(
            [[call(effect_id=f"tool:{i}.0")] for i in range(10)],
            name="child",
            tools=[spec(risk="write")],
        )
        model = ScriptedModel({})
    else:
        child = ScriptBrain(
            [[call()], [CallLLM(effect_id="llm:1", messages=[])]],
            name="child",
            tools=[spec(risk="write")],
        )
        model = ScriptedModel(
            {("agent:0.0", "llm:1"): ModelFailure("permanent", "failed child")}
        )
    tools = Tools(
        "committed"
        if tool_outcome == "done"
        else ToolFailure("unknown_outcome", "sent, no receipt")
    )
    await host(
        tmp_path,
        [parent, child],
        tools=tools,
        model=model,
        max_steps=3,
        extensions=[LedgerExtension(SQLiteLedgerStore(tmp_path / "harness.sqlite"))],
        validator=JsonSchemaValidator(),
    ).start("t", "test", "parent-private-transcript")
    assert child.started[0][0] == "small task"
    result = parent.folded[0][0]
    assert result.error_kind == "permanent"
    assert result.value["status"] == status
    assert "answer" in result.value
    assert result.value["side_effects"]
    assert {side["status"] for side in result.value["side_effects"]} == {tool_outcome}
    assert all(ctx.scope.path[0] == "agent:0.0" for _, ctx in tools.calls)
    assert all(s["path"][0] == "agent:0.0" for s in result.value["side_effects"])


@pytest.mark.xfail(strict=True, reason="#6", raises=NotImplementedError)
async def test_U19_max_steps_and_run_wide_budget(tmp_path):
    brain = ScriptBrain(
        [[call(effect_id=f"tool:{i}.0")] for i in range(20)], tools=[spec()]
    )
    result = await host(
        tmp_path, [brain], max_steps=2, validator=JsonSchemaValidator()
    ).start("t", "test", "task")
    assert result.result.status == "stopped" and result.result.steps == 2
    chain = [
        ScriptBrain(
            [[RunAgent(effect_id="agent:0.0", agent=f"a{i + 1}", task="child")]],
            name=f"a{i}",
            delegates={"d": f"a{i + 1}"},
        )
        for i in range(8)
    ]
    chain.append(ScriptBrain(name="a8"))
    result = await host(tmp_path, chain, budget=3).start("tree", "a0", "task")
    assert result.result.status == "stopped"
    assert sum(len(b.folded) for b in chain) <= 3
    assert not chain[-1].started


@pytest.mark.xfail(strict=True, reason="#2", raises=NotImplementedError)
async def test_U20_json_state_and_sequential_upgrades(tmp_path):
    from tests.support import ScriptedModel, response

    upgrades, received = [], []

    class V3(BaseModel):
        v: int = 3
        turn: int = 0
        task: str = ""
        results: list = []
        transcript: dict = {"not_messages": [42]}

    class OldBrain(ScriptBrain):
        State = V3

        def start(self, task, pins):
            return V3.model_construct(
                v=1, turn=0, task=task, results=[], transcript={"not_messages": (42,)}
            )

        def decide(self, state):
            received.append(state)
            assert isinstance(state, V3) and state.v == 3
            assert state.transcript == {"not_messages": [42]}
            assert state.model_dump(mode="json")["transcript"] == {"not_messages": [42]}
            return super().decide(state)

        def fold(self, state, effects, results):
            received.append(state)
            assert state.transcript == {"not_messages": [42]}
            return super().fold(state, effects, results)

    def upgrade(v):
        def apply(state):
            upgrades.append(v)
            return state | {"v": v + 1}

        return apply

    brain = OldBrain([[CallLLM(effect_id="llm:0", messages=[])]])
    brain.upgrades = {1: upgrade(1), 2: upgrade(2)}
    model = ScriptedModel({("llm:0",): response("ok")})
    done = await host(tmp_path, [brain], model=model).start("t", "test", "task")
    assert done.result.status == "done" and upgrades == [1, 2]
    assert len(received) == 3  # decide, fold, decide
    assert all(state.transcript == {"not_messages": [42]} for state in received)


@pytest.mark.xfail(strict=True, reason="#2", raises=NotImplementedError)
async def test_U20_non_json_state_is_a_brain_bug(tmp_path):
    class BadBrain(ScriptBrain):
        def start(self, task, pins):
            return self.State.model_construct(
                v=1, turn=0, task=task, results=[], transcript=object()
            )

    with pytest.raises(StateNotSerialisable):
        await host(tmp_path, [BadBrain()]).start("t", "test", "task")


@pytest.mark.xfail(strict=True, reason="#6", raises=NotImplementedError)
@pytest.mark.parametrize("cycle", [False, True])
def test_U29_registry_rejects_missing_target_and_cycle(cycle):
    a = make_agent(ScriptBrain(name="a", delegates={"d": "b"}))
    agents = [a]
    if cycle:
        agents.append(make_agent(ScriptBrain(name="b", delegates={"d": "a"})))
    with pytest.raises(DelegationError):
        build_registry(agents)


@pytest.mark.xfail(strict=True, reason="#8", raises=NotImplementedError)
async def test_U30_start_refuses_paused_thread(tmp_path):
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
    paused = await h.start("t", "test", "one")
    from kernel.ports import Paused

    assert isinstance(paused, Paused)
    with pytest.raises(RuntimeError):
        await h.start("t", "test", "two")


@pytest.mark.xfail(strict=True, reason="#2", raises=NotImplementedError)
@pytest.mark.parametrize("kind", ["retryable", "permanent"])
async def test_U32_model_failure_has_no_kernel_retry(tmp_path, scripted_model, kind):
    brain = ScriptBrain([[CallLLM(effect_id="llm:0", messages=[])]])
    model = scripted_model(
        {("llm:0",): ModelFailure(kind, "provider exhausted retries")}
    )
    result = await host(tmp_path, [brain], model=model).start("t", "test", "task")
    assert result.result.status == "failed"
    assert "provider exhausted retries" in result.result.error
    assert len(model.requests) == 1


@pytest.mark.xfail(strict=True, reason="#6", raises=NotImplementedError)
def test_U29_valid_acyclic_registry():
    parent = make_agent(ScriptBrain(name="parent", delegates={"d": "child"}))
    child = make_agent(ScriptBrain(name="child"))
    registry = build_registry([parent, child])
    assert set(registry.agents) == {"parent", "child"}


@pytest.mark.xfail(strict=True, reason="#2", raises=NotImplementedError)
async def test_U1_effect_ids_are_positional_and_defaults_are_safe():
    from kernel.ids import agent_id, ask_id, child_path, llm_id, tool_id

    assert llm_id(2) == "llm:2"
    assert tool_id(2, 3) == "tool:2.3"
    assert agent_id(2, 3) == "agent:2.3"
    assert ask_id("tool:2.3", 1) == "tool:2.3/ask:1"
    assert child_path(("agent:0.0",), "llm:2") == ("agent:0.0", "llm:2")
    tool = spec()
    assert (
        tool.idempotent is False
        and tool.max_attempts == 1
        and tool.approval_ttl_s == 3600
    )


@pytest.mark.xfail(strict=True, reason="#2", raises=NotImplementedError)
@pytest.mark.parametrize(
    "kind,status",
    [
        (None, "ok"),
        ("invalid_args", "error"),
        ("retryable", "error"),
        ("permanent", "error"),
        ("unknown_outcome", "unknown"),
    ],
)
def test_U1_effect_result_status_is_derived(kind, status):
    from kernel.effects import EffectResult

    result = EffectResult(effect_id="tool:0.0", error_kind=kind)
    assert "status" not in EffectResult.model_fields
    assert result.status == status
    assert result.model_dump(mode="json")["status"] == status
