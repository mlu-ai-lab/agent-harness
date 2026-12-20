"""K11's lost-call edges (ADR 0062's open edges, ADR 0078): a lost call is
charged at its request's ceiling, a bound, not at the basis (#125), so a kill
during a capped run's first model call doesn't stop it (#126); a run recorded
without an AttemptStore replays with its lost-call charge (#127); and a step
re-run after it kept its answer folds that answer rather than stop, when the
lost-call charge would stop it (#129).

The scripted model charges USAGE (PRICE, 0.01) per call.
"""

import sqlite3
from decimal import Decimal

import pytest
from pydantic_ai.models.function import FunctionModel

from contract.charges import (
    ChargedResult,
    ModelSettlement,
)
from contract.ledger import LedgerExtension
from contract.model_step import (
    ModelStep,
)
from contract.sqlite import SQLiteLedgerStore, SQLiteRecordingStore
from kernel.agent import Registry, make_agent
from kernel.effects import AgentResult, ToolSpec, Usage
from kernel.ids import RunScope
from kernel.ports import (
    MeteredCall,
    ModelRequest,
)
from ports.jsonschema import JsonSchemaValidator
from ports.model import PydanticAIModel
from ports.prices import price, window
from ports.replay import MeteredModel, ReplayModel, ReplayTools
from runtimes.plain import PlainHost
from tests.function_model import NAME, counter_model
from tests.support import (
    PRICE,
    ScriptBrain,
    ScriptedModel,
    response,
    run_module,
    spec,
    stores,
)
from tests.unit.lost_call_driver import TURNS, BoundedModel

SCOPE = RunScope(thread_id="t", run_id="r", path=("llm:2",))
SPENT = "cost budget spent"
DRIVER = "tests.unit.lost_call_driver"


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


def metered(left, basis=None):
    return MeteredCall(
        effect_id="llm:2",
        messages=[],
        left=Decimal(left),
        basis=None if basis is None else Decimal(basis),
    )


def bounded(bound):
    return BoundedModel({("llm:2",): response("x")}, None, Decimal(bound))


# #125, #126: a lost call is the same request again, so its ceiling bounds it.


async def test_a_lost_call_is_charged_at_its_requests_ceiling_not_the_basis():
    model = bounded("0.03")
    step = ModelStep(
        model,
        [],
        accounting=ModelSettlement(marks=Marks(earlier=2), ceiling=model.ceiling),
    )
    result = await step.run(metered("0.10", basis="0.01"), SCOPE, 3)
    assert isinstance(result, ChargedResult)
    assert result.lost == Usage(cost_usd=Decimal("0.06"))  # two lost, each 0.03
    assert len(model.requests) == 1


async def test_with_no_basis_a_lost_call_is_charged_its_ceiling_and_called_again():
    model = bounded("0.02")
    result = await ModelStep(
        model,
        [],
        accounting=ModelSettlement(marks=Marks(earlier=1), ceiling=model.ceiling),
    ).run(metered("0.05"), SCOPE, 2)
    assert isinstance(result, ChargedResult)
    assert result.lost == Usage(cost_usd=Decimal("0.02"))
    assert len(model.requests) == 1


@pytest.mark.crash
def test_a_kill_during_the_first_call_charges_its_ceiling_and_goes_on(tmp_path):
    killed = run_module(
        DRIVER, tmp_path, "start", "0.05", "ceiling=0.02", crash="after_llm:/llm:0"
    )
    assert killed is None
    resumed = run_module(DRIVER, tmp_path, "resume", "0.05", "ceiling=0.02")
    result = AgentResult.model_validate(resumed["result"])
    # llm:0 has no basis yet, but its request's ceiling bounds the call the kill
    # lost: 0.02 is charged, the step calls again and the run goes on to the end.
    assert result.status == "done"
    assert result.usage.cost_usd == 5 * PRICE  # four calls, the lost one at 0.02
    log = (tmp_path / "executions.log").read_text().splitlines()
    assert log == [
        "llm /llm:0",
        "llm /llm:0",
        "tool record",
        "llm /llm:2",
        "tool record",
        "llm /llm:4",
        "tool record",
    ]


# The ceiling of a request through Pydantic AI: its size and max_tokens at P5 prices.


def request(text="hi", **settings):
    message = {"role": "user", "parts": [{"kind": "text", "text": text}]}
    tool = ToolSpec(name="lookup", description="Look it up", input_schema={})
    return ModelRequest(
        path=("llm:0",), messages=[message], tools=[tool], settings=settings
    )


def test_the_ceiling_prices_max_tokens_as_output():
    port = PydanticAIModel(counter_model("x")[0])
    small, large = (port.ceiling(request(max_tokens=n)) for n in (1000, 2000))
    assert small is not None and large is not None
    assert large - small == price(NAME, Usage(output=1000))


def test_the_ceiling_counts_at_least_a_token_per_byte_of_the_request():
    port = PydanticAIModel(counter_model("x")[0])
    text = "word " * 2000
    ceiling = port.ceiling(request(text, max_tokens=10))
    floor = price(NAME, Usage(input=len(text.encode()), output=10))
    assert ceiling is not None and floor is not None
    assert ceiling > floor


def test_with_no_max_tokens_the_default_is_smaller_than_the_context_window():
    port = PydanticAIModel(counter_model("x")[0])
    context = window(NAME)
    assert context
    default = port.ceiling(request())
    full_window = port.ceiling(request(max_tokens=context))
    assert default is not None and full_window is not None
    assert default < full_window


def test_a_model_with_no_price_has_no_ceiling():
    port = PydanticAIModel(FunctionModel(lambda m, i: None, model_name="no-such-model"))
    assert port.ceiling(request(max_tokens=10)) is None


def test_the_harness_meter_passes_the_ceiling_on():
    port = PydanticAIModel(counter_model("x")[0])
    asked = request(max_tokens=10)
    assert MeteredModel(port).ceiling(asked) == port.ceiling(asked)
    assert MeteredModel(ScriptedModel({})).ceiling(asked) is None


# #129: a step re-run after it kept its answer folds that answer.


@pytest.mark.crash
def test_a_step_rerun_after_its_answer_was_kept_folds_it_uncalled(tmp_path):
    killed = run_module(
        DRIVER, tmp_path, "start", "0.02", "sink", crash="after_emit:/llm:2"
    )
    assert killed is None
    resumed = run_module(DRIVER, tmp_path, "resume", "0.02", "sink")
    result = AgentResult.model_validate(resumed["result"])
    # llm:2's answer was kept, and the stream shows it, before the kill. Its
    # call, charged as lost, would spend the cap, so the step calls no more:
    # it folds that answer, uncharged, the run goes on to tool:3 and stops
    # before llm:4, its cap spent by two calls.
    assert (result.status, result.error) == ("stopped", SPENT)
    assert result.usage.cost_usd == 2 * PRICE
    log = (tmp_path / "executions.log").read_text().splitlines()
    assert log == ["llm /llm:0", "tool record", "llm /llm:2", "tool record"]


# #171: with budget left, a step that kept its answer folds it uncalled too.


@pytest.mark.crash
def test_with_budget_left_a_kept_answer_is_folded_without_a_call(tmp_path):
    killed = run_module(
        DRIVER, tmp_path, "start", "0.05", "sink", crash="after_emit:/llm:2"
    )
    assert killed is None
    resumed = run_module(DRIVER, tmp_path, "resume", "0.05", "sink")
    result = AgentResult.model_validate(resumed["result"])
    # llm:2 kept its answer before the kill: the step folds it without calling
    # the model again, and the one call it made is its answer's, not a lost one.
    assert result.status == "done"
    assert result.usage.cost_usd == 3 * PRICE
    log = (tmp_path / "executions.log").read_text().splitlines()
    assert log == [
        "llm /llm:0",
        "tool record",
        "llm /llm:2",
        "tool record",
        "llm /llm:4",
        "tool record",
    ]


@pytest.mark.crash
def test_a_kept_answer_keeps_the_charge_for_the_calls_lost_before_it(tmp_path):
    lost = run_module(
        DRIVER, tmp_path, "start", "0.05", "sink", crash="after_llm:/llm:2"
    )
    assert lost is None
    # The second run charges the call the first lost, calls, keeps its answer
    # with that charge, and is killed before the step is saved.
    kept = run_module(
        DRIVER, tmp_path, "resume", "0.05", "sink", crash="after_emit:/llm:2"
    )
    assert kept is None
    resumed = run_module(DRIVER, tmp_path, "resume", "0.05", "sink")
    result = AgentResult.model_validate(resumed["result"])
    assert result.status == "done"
    assert result.usage.cost_usd == 4 * PRICE  # three answers and one lost call
    log = (tmp_path / "executions.log").read_text().splitlines()
    assert log.count("llm /llm:2") == 2


async def test_a_step_that_kept_its_answer_does_not_call_the_model():
    answer = response("kept")

    async def saved(scope, first):
        return answer.model_dump(mode="json")

    model = bounded("0.01")
    step = ModelStep(model, [], accounting=ModelSettlement(save=saved, marks=Marks(1)))
    result = await step.run(metered("0.10", basis="0.01"), SCOPE, 2)
    assert model.requests == []
    assert result == answer  # its earlier lost calls were saved with it


# #127: a run recorded without an AttemptStore replays with its charge.


@pytest.mark.crash
def test_a_sinkless_run_reuses_its_kept_answer_and_lost_charge(tmp_path):
    assert (
        run_module(
            DRIVER, tmp_path, "start", "0.05", "record", crash="after_llm:/llm:2"
        )
        is None
    )
    assert (
        run_module(
            DRIVER, tmp_path, "resume", "0.05", "record", crash="after_finished:/llm:2"
        )
        is None
    )
    resumed = run_module(DRIVER, tmp_path, "resume", "0.05", "record")
    result = AgentResult.model_validate(resumed["result"])
    assert result.status == "done"
    assert result.usage.cost_usd == 4 * PRICE
    log = (tmp_path / "executions.log").read_text().splitlines()
    assert log.count("llm /llm:2") == 2


@pytest.mark.crash
def test_a_sinkless_run_reuses_its_kept_failure_and_lost_charge(tmp_path):
    assert (
        run_module(
            DRIVER, tmp_path, "start", "0.05", "record", crash="after_llm:/llm:2"
        )
        is None
    )
    assert (
        run_module(
            DRIVER,
            tmp_path,
            "resume",
            "0.05",
            "record",
            "fail",
            crash="after_finished:/llm:2",
        )
        is None
    )
    # Give the new process a healthy provider. The saved failure still settles
    # the run, with the same charge for the call lost before it.
    resumed = run_module(DRIVER, tmp_path, "resume", "0.05", "record")
    result = AgentResult.model_validate(resumed["result"])
    assert (result.status, result.error) == ("failed", "provider failed")
    assert result.usage.cost_usd == 2 * PRICE
    log = (tmp_path / "executions.log").read_text().splitlines()
    assert log.count("llm /llm:2") == 2


@pytest.mark.crash
@pytest.mark.parametrize("options, calls", [(["record"], 3), (["record", "legacy"], 4)])
async def test_a_step_rerun_without_attempts_replays_with_its_charge(
    tmp_path, options, calls
):
    run = tmp_path / "run"
    killed = run_module(
        DRIVER, run, "start", "0.05", *options, crash="after_finished:/llm:2"
    )
    assert killed is None
    resumed = run_module(DRIVER, run, "resume", "0.05", *options)
    paid = AgentResult.model_validate(resumed["result"])
    # In both layouts the kill loses the outer step's result. Only the marked
    # run has a saved inner outcome, so the legacy run must pay for a retry.
    assert (paid.status, paid.usage.cost_usd) == ("done", calls * PRICE)
    database = run / "harness.sqlite"
    with sqlite3.connect(database) as db:
        [(run_id,)] = db.execute("select distinct run_id from recordings").fetchall()
    store = SQLiteRecordingStore(database)
    brain = ScriptBrain(TURNS, tools=[spec("record", risk="write")])
    ledger = LedgerExtension(SQLiteLedgerStore(stores(tmp_path / "replay").database))
    replay = PlainHost(
        Registry(
            agents={"test": make_agent(brain, extensions=[ledger])},
            run_step_budget=50,
        ),
        model=ReplayModel(store, run_id),
        tools=ReplayTools(store, run_id),
        validator=JsonSchemaValidator(),
        database=stores(tmp_path / "replay").database,
    )
    replayed = (await replay.start("r", "test", "task", max_cost_usd=0.05)).result
    assert replayed.status == "done"
    assert replayed.usage.cost_usd == paid.usage.cost_usd


@pytest.mark.crash
def test_with_a_sink_a_lost_call_that_spends_the_cap_still_stops(tmp_path):
    # The charge now runs inside the kept outcome; a stop raised there is saved
    # as the step's outcome like any failure, and the agent stops.
    killed = run_module(
        DRIVER, tmp_path, "start", "0.02", "sink", crash="after_llm:/llm:2"
    )
    assert killed is None
    resumed = run_module(DRIVER, tmp_path, "resume", "0.02", "sink")
    result = AgentResult.model_validate(resumed["result"])
    assert (result.status, result.error) == ("stopped", SPENT)
    assert result.usage.cost_usd == 2 * PRICE  # llm:0, and llm:2's lost call
    log = (tmp_path / "executions.log").read_text().splitlines()
    assert log == ["llm /llm:0", "tool record", "llm /llm:2"]


async def test_kept_answer_reuse_does_not_record_another_physical_call():
    marks = Marks(earlier=1)
    answer = response("kept")

    async def saved(scope, first):
        return answer.model_dump(mode="json")

    scripted = bounded("0.01")
    step = ModelStep(scripted, [], accounting=ModelSettlement(save=saved, marks=marks))
    assert await step.run(metered("0.05"), SCOPE, 2) == answer
    assert not scripted.requests
    assert not marks.counts
