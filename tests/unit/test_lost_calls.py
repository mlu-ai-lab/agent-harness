"""K11 (#83, ADR 0062): a model call lost to a kill is charged before its step
calls the model again.

The scripted model charges USAGE (PRICE, 0.01) per call.
"""

from decimal import Decimal

import pytest

from contract.charges import (
    ChargedResult,
    ModelSettlement,
    failure_data,
    model_failure,
    model_result,
)
from contract.model_step import (
    ModelStep,
)
from contract.observer import Observers
from contract.recording import Recording, model_request_hash
from contract.sqlite import SQLiteCallMarks, SQLiteRecordingStore
from kernel.agent import FailClosed
from kernel.effects import (
    AgentResult,
    CallLLM,
    EffectResult,
    ModelFailure,
    RunAgent,
    Usage,
)
from kernel.ids import RunScope
from kernel.ports import (
    ChargedFailure,
    MeteredCall,
    ModelResult,
)
from kernel.subagents import Delegation
from ports.recording_observer import RecordingObserver
from ports.replay import ReplayModel
from tests.harness import host
from tests.support import PRICE, USAGE, ScriptBrain, ScriptedModel, backends, response

SCOPE = RunScope(thread_id="t", run_id="r", path=("llm:2",))
SPENT = "cost budget spent"


class Marks:
    """A host's call marks: `earlier` calls were marked at every scope already."""

    def __init__(self, earlier=0):
        self.counts: dict[tuple[str, ...], int] = {}
        self.earlier = earlier

    def count(self, scope):
        return self.counts.get(scope.path, self.earlier)

    def mark(self, scope):
        self.counts[scope.path] = self.count(scope) + 1
        return self.counts[scope.path]


def metered(left="0.05", basis="0.01"):
    return MeteredCall(
        effect_id="llm:2",
        messages=[],
        left=Decimal(left),
        basis=None if basis is None else Decimal(basis),
    )


def model(outcome=None):
    return ScriptedModel({("llm:2",): outcome or response("x")})


def finished(observer):
    [record] = [r for r in observer.records if r["kind"] == "effect_finished"]
    return record


# The model step: marked before the call, charged for the calls lost before it.


async def test_a_first_call_is_marked_and_charged_nothing():
    marks, scripted = Marks(), model()
    result = await ModelStep(scripted, [], accounting=ModelSettlement(marks=marks)).run(
        metered(), SCOPE, 1
    )
    assert type(result) is ModelResult
    assert result.usage == USAGE
    assert marks.counts == {("llm:2",): 1}
    assert len(scripted.requests) == 1


async def test_lost_calls_are_charged_at_the_basis_and_the_step_calls_again():
    marks, scripted, observer = Marks(earlier=2), model(), RecordingObserver()
    step = ModelStep(
        scripted, [], Observers([observer]), accounting=ModelSettlement(marks=marks)
    )
    result = await step.run(metered(left="0.05"), SCOPE, 3)
    assert isinstance(result, ChargedResult)
    assert result.usage == USAGE  # the call that answered, as the provider reported it
    assert result.lost == Usage(cost_usd=2 * PRICE)
    assert len(scripted.requests) == 1
    # Observers see what the step cost: the answer and the calls it lost.
    record = finished(observer)
    assert Decimal(record["usage"]["cost_usd"]) == 3 * PRICE
    assert record["result"]["value"]["lost"]["cost_usd"] == "0.02"


async def test_lost_calls_that_spend_what_is_left_stop_the_step_before_it_calls():
    marks, scripted, observer = Marks(earlier=1), model(), RecordingObserver()
    step = ModelStep(
        scripted, [], Observers([observer]), accounting=ModelSettlement(marks=marks)
    )
    with pytest.raises(ChargedFailure) as raised:
        await step.run(metered(left="0.01"), SCOPE, 2)
    assert (raised.value.spent, str(raised.value)) == (True, SPENT)
    assert raised.value.lost == Usage(cost_usd=PRICE)
    assert scripted.requests == []
    record = finished(observer)
    assert record["result"]["error"] == SPENT
    assert Decimal(record["usage"]["cost_usd"]) == PRICE


async def test_with_no_basis_a_lost_call_is_charged_everything_left():
    marks, scripted = Marks(earlier=1), model()
    with pytest.raises(ChargedFailure) as raised:
        await ModelStep(scripted, [], accounting=ModelSettlement(marks=marks)).run(
            metered(left="0.03", basis=None), SCOPE, 2
        )
    assert raised.value.spent
    assert raised.value.lost == Usage(cost_usd=Decimal("0.03"))
    assert scripted.requests == []


async def test_a_model_failure_after_lost_calls_keeps_their_charge():
    marks = Marks(earlier=1)
    scripted = model(ModelFailure("permanent", "provider down"))
    with pytest.raises(ChargedFailure) as raised:
        await ModelStep(scripted, [], accounting=ModelSettlement(marks=marks)).run(
            metered(), SCOPE, 2
        )
    failure = raised.value
    assert (failure.kind, str(failure), failure.spent) == (
        "permanent",
        "provider down",
        False,
    )
    assert failure.lost == Usage(cost_usd=PRICE)


async def test_an_uncapped_call_is_never_marked():
    marks = Marks(earlier=3)
    effect = CallLLM(effect_id="llm:2", messages=[])
    result = await ModelStep(model(), [], accounting=ModelSettlement(marks=marks)).run(
        effect, SCOPE, 4
    )
    assert type(result) is ModelResult
    assert marks.counts == {}


async def test_a_step_without_marks_charges_nothing():
    result = await ModelStep(model(), []).run(metered(), SCOPE, 3)
    assert type(result) is ModelResult


async def test_a_capped_durable_step_without_accounting_cannot_send():
    scripted = model()
    step = ModelStep(scripted, [], accounting=ModelSettlement(durable=True))
    with pytest.raises(FailClosed, match="needs physical accounting"):
        await step.run(metered(), SCOPE, 1)
    assert not scripted.requests


# Charges survive the host's save and the recording.


def test_charged_outcomes_come_back_from_their_saved_json():
    charged = ChargedResult(
        **response("x").model_dump(), lost=Usage(cost_usd=Decimal("0.02"))
    )
    back = model_result(charged.model_dump(mode="json"))
    assert isinstance(back, ChargedResult) and back == charged
    assert type(model_result(response("x").model_dump(mode="json"))) is ModelResult
    failure = ChargedFailure("permanent", SPENT, Usage(cost_usd=PRICE), spent=True)
    again = model_failure("permanent", SPENT, failure_data(failure))
    assert isinstance(again, ChargedFailure)
    assert (again.lost, again.spent, str(again)) == (failure.lost, True, SPENT)
    plain = model_failure("retryable", "busy", None)
    assert type(plain) is ModelFailure and plain.kind == "retryable"


async def test_a_replay_serves_the_recorded_charge_without_calling(tmp_path):
    store = SQLiteRecordingStore(tmp_path / "harness.sqlite")
    charged = ChargedResult(**response("x").model_dump(), lost=Usage(cost_usd=PRICE))
    stopped = ChargedFailure("permanent", SPENT, Usage(cost_usd=PRICE), spent=True)
    results = {
        ("llm:0",): EffectResult(
            effect_id="llm:0", value=charged.model_dump(mode="json")
        ),
        ("llm:1",): EffectResult(
            effect_id="llm:1",
            value=failure_data(stopped),
            error_kind="permanent",
            error=SPENT,
        ),
    }
    for path, result in results.items():
        store.put(
            Recording(
                thread_id="t",
                run_id="r",
                path=path,
                attempt=1,
                kind="model",
                request_hash=model_request_hash([], [], {}),
                result=result.model_dump(mode="json", exclude={"status"}),
            )
        )
    replay = ReplayModel(store, "r")
    from kernel.ports import ModelRequest

    served = await replay.complete(ModelRequest(path=("llm:0",), messages=[]))
    assert isinstance(served, ChargedResult) and served.lost == charged.lost
    with pytest.raises(ChargedFailure) as raised:
        await replay.complete(ModelRequest(path=("llm:1",), messages=[]))
    assert raised.value.spent and raised.value.lost == stopped.lost


# The gate: what a capped call may draw on, and the basis it is charged at.


class Effects(RecordingObserver):
    def started(self, kind):
        return [
            r["effect"]
            for r in self.records
            if r["kind"] == "effect_started" and r["effect"]["kind"] == kind
        ]


def llm(n):
    return [CallLLM(effect_id=f"llm:{n}", messages=[])]


async def test_a_capped_call_carries_what_it_may_draw_on_and_its_basis(tmp_path):
    # 0.05 cap. llm:0 costs 0.02, so it is the basis from then on. The mixed
    # batch's two children share the 0.03 left; its own call draws on what the
    # shares leave (nothing), and each child's first call inherits the basis.
    children = [ScriptBrain([llm(0)], name=n) for n in ("a", "b")]
    mixed = [
        *llm(1),
        RunAgent(effect_id="agent:1.1", agent="a", task="t"),
        RunAgent(effect_id="agent:1.2", agent="b", task="t"),
    ]
    parent = ScriptBrain([llm(0), mixed], delegates={"a": "a", "b": "b"})
    script = {
        ("llm:0",): response("go", usage=Usage(cost_usd=2 * PRICE)),
        ("llm:1",): response("x"),
        ("agent:1.1", "llm:0"): response("x"),
        ("agent:1.2", "llm:0"): response("x"),
    }
    observer = Effects()
    h = host(
        tmp_path,
        [parent, *children],
        model=ScriptedModel(script),
        observers=[observer],
    )
    await h.start("t", "test", "task", max_cost_usd=0.05)
    first, own, *kids = observer.started("llm")
    assert (Decimal(first["left"]), first["basis"]) == (Decimal("0.05"), None)
    assert (Decimal(own["left"]), Decimal(own["basis"])) == (0, 2 * PRICE)
    for kid in kids:
        assert (Decimal(kid["left"]), Decimal(kid["basis"])) == (
            Decimal("0.015"),
            2 * PRICE,
        )
    delegations = [Delegation.model_validate(e) for e in observer.started("agent")]
    assert [d.basis for d in delegations] == [2 * PRICE, 2 * PRICE]


async def test_a_free_call_is_no_basis(tmp_path):
    # llm:0 costs nothing, so a later lost call has nothing to be charged at:
    # a basis of 0 would charge it nothing and let every kill call again.
    parent = ScriptBrain([llm(0), llm(1)])
    script = {
        ("llm:0",): response("go", usage=Usage(cost_usd=Decimal(0))),
        ("llm:1",): response("x"),
    }
    observer = Effects()
    h = host(tmp_path, [parent], model=ScriptedModel(script), observers=[observer])
    await h.start("t", "test", "task", max_cost_usd=0.05)
    assert [e["basis"] for e in observer.started("llm")] == [None, None]


async def test_an_uncapped_call_reaches_the_host_as_the_brain_made_it(tmp_path):
    observer = Effects()
    h = host(
        tmp_path,
        [ScriptBrain([llm(0)])],
        model=ScriptedModel({("llm:0",): response("x")}),
        observers=[observer],
    )
    await h.start("t", "test", "task")
    [effect] = observer.started("llm")
    assert "left" not in effect


async def test_a_charged_stop_ends_the_agent_stopped_with_the_charge_counted():
    # A runtime whose saved step at llm:1 is a lost call's charge that spent the cap.
    from contract.version import started
    from kernel.agent import make_agent, run_agent
    from kernel.brain import Pins

    class Saved:
        def __init__(self):
            self.seen = []

        async def llm(self, effect):
            self.seen.append(effect)
            if effect.effect_id == "llm:0":
                return response("go")
            raise ChargedFailure("permanent", SPENT, Usage(cost_usd=PRICE), spent=True)

        def is_control_flow(self, exc):
            return False

    agent = make_agent(ScriptBrain([llm(0), llm(1), llm(2)]))
    rt = Saved()
    result = await run_agent(
        agent,
        started(agent, "task", Pins()).state,
        rt,  # type: ignore[arg-type]
        budget=50,
        cost=Decimal("0.02"),
        scope=RunScope(thread_id="t", run_id="r", path=()),
    )
    assert isinstance(result, AgentResult)
    assert (result.status, result.error) == ("stopped", SPENT)
    assert result.usage.cost_usd == 2 * PRICE
    assert [e.effect_id for e in rt.seen] == ["llm:0", "llm:1"]
    assert (rt.seen[1].left, rt.seen[1].basis) == (PRICE, PRICE)


# The host's marks: one durable count per model step, on both backends.


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_call_marks_count_each_step_on_its_own(tmp_stores):
    if tmp_stores.backend == "postgres":
        from ports.postgres import PostgresCallMarks

        marks = PostgresCallMarks(tmp_stores.database)
    else:
        marks = SQLiteCallMarks(tmp_stores.database)
    a = SCOPE
    b = SCOPE.model_copy(update={"path": ("agent:1.0", "llm:2")})
    other_run = SCOPE.model_copy(update={"run_id": "r2"})
    assert [marks.mark(a), marks.mark(a), marks.mark(b), marks.mark(other_run)] == [
        1,
        2,
        1,
        1,
    ]
    assert marks.mark(a) == 3
