"""Ticket #6: sub-agents and the registry (K4): join, replay, budget, side effects."""

import asyncio

import pytest

from contract.agent import (
    AgentStep,
)
from contract.ledger import LedgerEntry, LedgerExtension, LedgerRecord
from contract.sqlite import SQLiteAttemptStore, SQLiteLedgerStore
from contract.version import started
from kernel.agent import (
    DelegationError,
    FailClosed,
    Registry,
    build_registry,
    make_agent,
)
from kernel.batch import EffectIdMismatch, run_batch
from kernel.brain import Pins
from kernel.effects import (
    CallLLM,
    EffectResult,
    ModelFailure,
    RunAgent,
    SideEffect,
    ToolFailure,
)
from kernel.ids import RunScope, child_path, idempotency_key
from kernel.pipeline import Stage
from kernel.ports import ModelRequest, ModelResult
from kernel.steps import (
    ToolStep,
)
from kernel.subagents import Delegation, shares
from ports.jsonschema import JsonSchemaValidator
from tests.harness import host
from tests.support import (
    ScriptBrain,
    ScriptedModel,
    Tools,
    call,
    response,
    run_scope,
    spec,
)


def delegate(effect_id, agent, task="task"):
    return RunAgent(effect_id=effect_id, agent=agent, task=task)


def ledger(tmp_path):
    return LedgerExtension(SQLiteLedgerStore(tmp_path / "harness.sqlite"))


# Registry ----------------------------------------------------------------------


class ListlessLedger:
    """Provides "ledger" but can't list what ran under a path."""

    stage = Stage.LEDGER
    provides = frozenset({"ledger"})

    def wrap_tools(self, tools):
        return tools


@pytest.mark.parametrize(
    "graph",
    [
        {"a": ["a"]},  # self-loop
        {"a": ["b"], "b": ["a"]},
        {"a": ["b"], "b": ["c"], "c": ["a"]},
        {"root": ["a"], "a": ["b"], "b": ["c"], "c": ["b"]},  # cycle below the root
    ],
)
def test_registry_rejects_every_delegation_cycle(graph):
    agents = [
        make_agent(
            ScriptBrain(
                name=name, delegates={f"d{i}": t for i, t in enumerate(targets)}
            )
        )
        for name, targets in graph.items()
    ]
    with pytest.raises(DelegationError, match="cycle"):
        build_registry(agents)


def test_registry_rejects_an_unregistered_target_and_duplicate_names():
    with pytest.raises(DelegationError, match="not registered"):
        build_registry([make_agent(ScriptBrain(name="a", delegates={"d": "ghost"}))])
    with pytest.raises(DelegationError, match="twice"):
        build_registry(
            [make_agent(ScriptBrain(name="a")), make_agent(ScriptBrain(name="a"))]
        )


def test_registry_rejects_a_budget_that_allows_no_step():
    with pytest.raises(ValueError, match="run_step_budget"):
        build_registry([make_agent(ScriptBrain(name="a"))], run_step_budget=0)


def test_registry_rejects_a_writing_delegate_whose_ledger_cannot_list(tmp_path):
    parent = make_agent(ScriptBrain(name="parent", delegates={"d": "child"}))
    blind = make_agent(
        ScriptBrain(name="child", tools=[spec(risk="write")]),
        extensions=[ListlessLedger()],
    )
    with pytest.raises(DelegationError, match="side effects"):
        build_registry([parent, blind])
    listed = make_agent(
        ScriptBrain(name="child", tools=[spec(risk="write")]),
        extensions=[ledger(tmp_path)],
    )
    assert set(build_registry([parent, listed]).agents) == {"parent", "child"}
    # As the root, nobody needs its side-effect list: it is not a delegate.
    assert build_registry([blind]).agents["child"] is blind


def test_registry_accepts_a_diamond_and_keeps_the_budget():
    graph = {"a": ["b", "c"], "b": ["d"], "c": ["d"], "d": []}
    agents = [
        make_agent(ScriptBrain(name=name, delegates={t: t for t in targets}))
        for name, targets in graph.items()
    ]
    registry = build_registry(agents, run_step_budget=7)
    assert list(registry.agents) == ["a", "b", "c", "d"]
    assert registry.run_step_budget == 7


# Budget allocation ---------------------------------------------------------------


def test_shares_split_evenly_with_the_remainder_to_the_earliest():
    assert shares(["a", "b", "c"], 10) == {"a": 4, "b": 3, "c": 3}
    assert shares(["a", "b", "c"], 2) == {"a": 1, "b": 1, "c": 0}
    assert shares(["a"], -3) == {"a": 0}
    assert shares([], 9) == {}
    for remaining in range(0, 40):
        for k in range(1, 7):
            split = shares([str(i) for i in range(k)], remaining)
            assert sum(split.values()) == remaining
            assert max(split.values()) - min(split.values()) <= 1
            assert list(split.values()) == sorted(split.values(), reverse=True)


class DelayedTools(Tools):
    """Read tools where the `slow` sub-agent's calls wait for the other's first call."""

    def __init__(self, slow):
        super().__init__()
        self.slow, self.finished = slow, []
        self.other_called = asyncio.Event()

    async def run(self, call, ctx):
        child = ctx.scope.path[0]
        if child == self.slow:
            await self.other_called.wait()
        self.finished.append(child)
        if child != self.slow:
            self.other_called.set()
        return await super().run(call, ctx)


async def budget_run(tmp_path, slow, budget):
    tmp_path.mkdir()
    workers = [
        ScriptBrain(
            [[call(effect_id=f"tool:{i}.0")] for i in range(30)],
            name=name,
            tools=[spec()],
        )
        for name in ("w1", "w2")
    ]
    root = ScriptBrain(
        [[delegate("agent:0.0", "w1"), delegate("agent:0.1", "w2")]],
        name="root",
        delegates={"a": "w1", "b": "w2"},
    )
    tools = DelayedTools(slow)
    finished = await host(
        tmp_path,
        [root, *workers],
        tools=tools,
        budget=budget,
        validator=JsonSchemaValidator(),
    ).start("t", "root", "task")
    return finished.result, root.folded[0], tools.finished


@pytest.mark.parametrize("budget", [11, 12, 4, 2])
async def test_budget_split_does_not_depend_on_which_sibling_finishes_first(
    tmp_path, budget
):
    # With a budget of 3 or less one child gets no share, so nothing to wait for.
    gate = budget > 3
    fast_first = await budget_run(tmp_path / "1", "agent:0.0" if gate else None, budget)
    slow_first = await budget_run(tmp_path / "2", "agent:0.1" if gate else None, budget)
    (r1, folded1, order1), (r2, folded2, order2) = fast_first, slow_first
    if gate:
        assert order1[0] == "agent:0.1" and order2[0] == "agent:0.0"
    assert folded1 == folded2 and r1 == r2
    expected = shares(["agent:0.0", "agent:0.1"], budget - 1)
    assert [r.value["steps"] for r in folded1] == list(expected.values())
    assert all(r.value["status"] == "stopped" for r in folded1)
    assert r1.status == "stopped" and r1.steps == budget  # never more than the budget


async def test_unused_share_returns_to_the_parent_after_the_join(tmp_path):
    root = ScriptBrain(
        [[delegate("agent:0.0", "quick")]] + [[] for _ in range(30)],
        name="root",
        delegates={"q": "quick"},
    )
    quick = ScriptBrain([[]], name="quick")  # one step, then done
    result = await host(tmp_path, [root, quick], budget=20).start("t", "root", "x")
    assert root.folded[0][0].value["steps"] == 1
    assert result.result.status == "stopped" and result.result.steps == 20
    assert len(root.folded) == 19  # 20 - the child's one step


async def test_a_child_with_no_share_never_starts(tmp_path):
    root = ScriptBrain(
        [[delegate("agent:0.0", "a"), delegate("agent:0.1", "b")]],
        name="root",
        delegates={"a": "a", "b": "b"},
    )
    a, b = ScriptBrain([[]], name="a"), ScriptBrain([[]], name="b")
    await host(tmp_path, [root, a, b], budget=2).start("t", "root", "x")
    assert a.started and not b.started
    stopped = root.folded[0][1]
    assert stopped.error_kind == "permanent"
    assert stopped.value["status"] == "stopped" and stopped.value["steps"] == 0


async def test_a_failed_batch_still_charges_its_finished_children(tmp_path):
    root = ScriptBrain(
        [[delegate("agent:0.0", "worker"), CallLLM(effect_id="llm:0", messages=[])]],
        name="root",
        delegates={"w": "worker"},
    )
    worker = ScriptBrain([[], [], []], name="worker")
    model = ScriptedModel({("llm:0",): ModelFailure("permanent", "down")})
    result = await host(tmp_path, [root, worker], model=model).start("t", "root", "x")
    assert result.result.status == "failed"
    assert result.result.steps == 1 + 3


# Join order and screening ------------------------------------------------------


class ReverseTools(Tools):
    """The first-listed child's tool waits until the second child's tool returned."""

    def __init__(self):
        super().__init__()
        self.second_done, self.finished = asyncio.Event(), []

    async def run(self, call, ctx):
        if ctx.scope.path[0] == "agent:0.0":
            await self.second_done.wait()
        self.finished.append(ctx.scope.path[0])
        if ctx.scope.path[0] == "agent:0.1":
            self.second_done.set()
        return ctx.scope.path[0]


def pair():
    parent = ScriptBrain(
        [
            [
                delegate("agent:0.0", "first", "one"),
                delegate("agent:0.1", "second", "two"),
            ]
        ],
        name="parent",
        delegates={"f": "first", "s": "second"},
    )
    first = ScriptBrain([[call()]], name="first", tools=[spec()], finish="first-answer")
    second = ScriptBrain(
        [[call()]], name="second", tools=[spec()], finish="second-answer"
    )
    return parent, first, second


async def test_parallel_children_finishing_in_reverse_order_join_in_listed_order(
    tmp_path,
):
    tools = ReverseTools()
    parent, first, second = pair()
    await host(
        tmp_path, [parent, first, second], tools=tools, validator=JsonSchemaValidator()
    ).start("t", "parent", "x")
    assert tools.finished == ["agent:0.1", "agent:0.0"]
    joined = parent.folded[0]
    assert [r.effect_id for r in joined] == ["agent:0.0", "agent:0.1"]
    assert [r.value["answer"] for r in joined] == ["first-answer", "second-answer"]
    assert all(r.status == "ok" and r.value["status"] == "done" for r in joined)
    assert first.started[0][0] == "one" and second.started[0][0] == "two"


async def test_a_delegation_the_brain_did_not_declare_is_invalid_args(tmp_path):
    parent = ScriptBrain(
        [[delegate("agent:0.0", "other"), delegate("agent:0.1", "parent")]],
        name="parent",
    )
    other = ScriptBrain(name="other")
    await host(tmp_path, [parent, other]).start("t", "parent", "x")
    assert [r.error_kind for r in parent.folded[0]] == ["invalid_args"] * 2
    assert not other.started and len(parent.started) == 1


async def test_a_run_agent_that_bypassed_the_gate_never_runs(tmp_path):
    child = ScriptBrain(name="child")
    registry = Registry({"child": make_agent(child)}, 10)
    step = AgentStep(
        registry,
        runtime=lambda agent, scope, context: None,
        pin=lambda s, a, c: Pins(),
        version=unsaved_version,
    )
    scope = RunScope(thread_id="t", run_id="r", path=("agent:0.0",))
    with pytest.raises(FailClosed, match="gate"):
        await step.run(delegate("agent:0.0", "child"), scope, 1)
    assert not child.started


class Swapping:
    """A runtime that answers each RunAgent with a sibling's result."""

    def __init__(self, ids):
        self.ids = ids

    def agent(self, effect):
        async def result():
            return EffectResult(effect_id=self.ids[effect.effect_id], value="x")

        return result()


@pytest.mark.parametrize(
    "ids",
    [
        {"agent:0.0": "agent:0.1", "agent:0.1": "agent:0.0"},  # swapped
        {"agent:0.0": "agent:0.0", "agent:0.1": "agent:9.9"},  # unknown id
    ],
)
async def test_batch_rejects_a_result_for_another_effect(ids):
    effects = [delegate("agent:0.0", "a"), delegate("agent:0.1", "b")]
    with pytest.raises(
        EffectIdMismatch, match=r"answered agent:0\.\d with the result of"
    ):
        await run_batch(effects, Swapping(ids))


class Answering:
    def __init__(self, ids):
        self.ids = ids

    async def ask(self, effects):
        return [EffectResult(effect_id=i, value=None) for i in self.ids]


@pytest.mark.parametrize("ids", [["h:0", "h:0"], ["h:0"], ["h:0", "h:9"]])
async def test_batch_rejects_human_answers_that_miss_or_repeat_an_id(ids):
    from kernel.effects import ApprovalRequest, AskHuman

    request = ApprovalRequest(
        approval_id="a",
        scope=run_scope(),
        target_call_id="c",
        tool="echo",
        args={},
        args_hash="h",
    )
    effects = [AskHuman(effect_id=i, request=request) for i in ("h:0", "h:1")]
    with pytest.raises(EffectIdMismatch):
        await run_batch(effects, Answering(ids))


# Side effects from the ledger --------------------------------------------------


def outcome_tools():
    def run(call, ctx):
        if call.name == "send":
            raise ToolFailure("unknown_outcome", "sent, no receipt")
        return "committed"

    return Tools(run)


def family(final):
    parent = ScriptBrain(
        [[delegate("agent:0.0", "child", "do it")]],
        name="parent",
        delegates={"c": "child"},
    )
    child = ScriptBrain(
        [
            [delegate("agent:0.0", "grandchild")],
            [call("send", effect_id="tool:1.0")],
            final,
        ],
        name="child",
        tools=[spec("send", risk="write")],
        delegates={"g": "grandchild"},
    )
    grandchild = ScriptBrain(
        [[call("commit", effect_id="tool:0.0")]],
        name="grandchild",
        tools=[spec("commit", risk="irreversible")],
    )
    return parent, child, grandchild


@pytest.mark.parametrize("status", ["stopped", "failed"])
async def test_side_effects_of_a_stopped_or_failed_child_include_its_grandchild(
    tmp_path, status
):
    final = (
        [call("send", effect_id="tool:2.0")]
        if status == "stopped"
        else [CallLLM(effect_id="llm:2", messages=[])]
    )
    parent, child, grandchild = family(final)
    model = ScriptedModel(
        {("agent:0.0", "llm:2"): ModelFailure("permanent", "child model down")}
    )
    h = host(
        tmp_path,
        [parent, child, grandchild],
        tools=outcome_tools(),
        model=model,
        max_steps=2 if status == "stopped" else 5,
        extensions=[ledger(tmp_path)],
        validator=JsonSchemaValidator(),
    )
    for _ in range(2):  # a second run on the thread must not see the first's
        parent.folded.clear()
        await h.start("t", "parent", "x")
        result = parent.folded[0][0]
        assert result.error_kind == "permanent" and status in result.error
        assert result.value["status"] == status
        assert [SideEffect(**s) for s in result.value["side_effects"]] == [
            SideEffect(
                path=("agent:0.0", "agent:0.0", "tool:0.0"),
                tool="commit",
                status="done",
            ),
            SideEffect(
                path=("agent:0.0", "tool:1.0"), tool="send", status="unknown_outcome"
            ),
        ]
    # The grandchild finished: ok, listing its own commit as its record (ADR 0096).
    done = child.folded[0][0]
    assert done.status == "ok"
    assert [SideEffect(**s) for s in done.value["side_effects"]] == [
        SideEffect(
            path=("agent:0.0", "agent:0.0", "tool:0.0"), tool="commit", status="done"
        )
    ]


async def test_a_stopped_child_lists_only_its_own_subtree(tmp_path):
    parent = ScriptBrain(
        [[delegate("agent:0.1", "stopper"), delegate("agent:0.10", "writer")]],
        name="parent",
        delegates={"s": "stopper", "w": "writer"},
    )
    stopper = ScriptBrain(
        [[call("commit", effect_id=f"tool:{i}.0")] for i in range(5)],
        name="stopper",
        tools=[spec("commit", risk="write")],
    )
    writer = ScriptBrain(
        [[call("commit")]], name="writer", tools=[spec("commit", risk="write")]
    )
    await host(
        tmp_path,
        [parent, stopper, writer],
        tools=outcome_tools(),
        max_steps=1,
        extensions=[ledger(tmp_path)],
        validator=JsonSchemaValidator(),
    ).start("t", "parent", "x")
    stopped = parent.folded[0][0]
    assert [s["path"] for s in stopped.value["side_effects"]] == [
        ["agent:0.1", "tool:0.0"]
    ]


def test_ledger_lists_entries_under_a_path_by_exact_prefix(tmp_path):
    store = SQLiteLedgerStore(tmp_path / "h.sqlite")

    def claim(at, tool):
        store.record(idempotency_key(at), at, tool)
        store.record(idempotency_key(at), at, tool)  # recording twice is harmless
        store.start(idempotency_key(at))

    inside = run_scope("agent:0.1", "agent:0.0", "tool:0.0")
    claim(inside, "commit")
    for other in [
        run_scope("agent:0.10", "tool:0.0"),  # a string prefix, not a path prefix
        run_scope("agent:0.1", "tool:0.0", run="r2"),  # another run
    ]:
        claim(other, "commit")
    store.start("unindexed")  # claimed without a scope: never listed
    # Recorded, then the process died before the claim: nothing ran, nothing listed.
    lost = run_scope("agent:0.1", "tool:9.0")
    store.record(idempotency_key(lost), lost, "commit")
    cleared = run_scope("agent:0.1", "tool:8.0")  # retryable, nothing sent: cleared
    claim(cleared, "commit")
    store.clear(idempotency_key(cleared))
    done = run_scope("agent:0.1", "tool:1.0")
    claim(done, "send")
    result = EffectResult(effect_id="tool:1.0", value="ok")
    store.finish(idempotency_key(done), result)
    assert store.under(run_scope("agent:0.1")) == [
        LedgerRecord(
            path=inside.path, tool="commit", entry=LedgerEntry(status="started")
        ),
        LedgerRecord(
            path=done.path, tool="send", entry=LedgerEntry(status="done", result=result)
        ),
    ]
    assert len(store.under(run_scope())) == 3


async def test_ledger_extension_keeps_the_c1_key_and_classifies_side_effects(tmp_path):
    store = SQLiteLedgerStore(tmp_path / "h.sqlite")
    extension = LedgerExtension(store)

    def tool(outcome):
        class Port:
            async def run(self, call, ctx):
                if isinstance(outcome, ToolFailure):
                    raise outcome
                return outcome

        return ToolStep(Port(), [extension])

    cases = {
        "tool:0.0": "fine",
        "tool:1.0": ToolFailure("unknown_outcome", "lost"),
        "tool:2.0": ToolFailure("permanent", "rejected"),
        "tool:3.0": ToolFailure("invalid_args", "bad"),
    }
    for effect_id, outcome in cases.items():
        at = run_scope("agent:0.0", effect_id)
        await tool(outcome).run(call(effect_id=effect_id), at, spec(risk="write"), 1)
        assert store.get(idempotency_key(at)) is not None  # key encoding unchanged
    assert extension.side_effects(run_scope("agent:0.0")) == [
        SideEffect(path=("agent:0.0", "tool:0.0"), tool="echo", status="done"),
        SideEffect(
            path=("agent:0.0", "tool:1.0"), tool="echo", status="unknown_outcome"
        ),
        SideEffect(
            path=("agent:0.0", "tool:2.0"), tool="echo", status="unknown_outcome"
        ),
    ]


# Pins and attempts ---------------------------------------------------------------


class RecordingPinner:
    def __init__(self):
        self.scopes = []

    def pin(self, scope, skills):
        self.scopes.append(scope.path)
        return Pins()


async def test_each_agent_pins_at_its_own_path_and_counts_its_step(tmp_path):
    parent = ScriptBrain(
        [[delegate("agent:0.0", "child")]], name="parent", delegates={"c": "child"}
    )
    child = ScriptBrain(name="child")
    pinner = RecordingPinner()
    attempts = SQLiteAttemptStore(tmp_path / "harness.sqlite")
    finished = await host(
        tmp_path, [parent, child], pinner=pinner, attempts=attempts
    ).start("t", "parent", "x")
    assert pinner.scopes == [("pin",), ("agent:0.0", "pin")]
    child_step = RunScope(thread_id="t", run_id=finished.run_id, path=("agent:0.0",))
    assert attempts.increment(child_step) == 2


# Durable replay ------------------------------------------------------------------


class Kill(BaseException):
    """The process dies: every step not yet saved is lost (no handler may catch it)."""


async def no_pins(at, agent, context):
    return Pins()


async def unsaved_version(at, agent, task, pins, previous):
    return started(agent, task, pins, previous).state


class DurableHost:
    """A durable host's test double: each step's result is saved as JSON when it ends.

    `keyed="path"` saves by full effect path (one namespace per sub-agent, invariant
    5). `keyed="order"` matches a parent's sub-agent results by call order instead,
    the LangGraph pitfall the prototype hit.
    """

    def __init__(self, brains, saved, *, tools, keyed="path", budget=500):
        self.registry = build_registry(
            [make_agent(b) for b in brains], run_step_budget=budget
        )
        self.saved, self.tools, self.keyed = saved, tools, keyed
        self.replayed = []
        self.subagents = AgentStep(
            self.registry,
            runtime=lambda agent, at, context: DurableRuntime(self, agent, at),
            pin=no_pins,
            version=unsaved_version,
            validator=JsonSchemaValidator(),
        )

    async def start(self, agent):
        root = RunScope(thread_id="t", run_id="run", path=())
        return await self.subagents.start(
            self.registry.agents[agent], "task", root, self.registry.run_step_budget
        )


class DurableRuntime:
    def __init__(self, host, agent, at):
        self.host, self.scope = host, at
        self.specs = {tool.name: tool for tool in agent.brain.tools}
        self.steps = ToolStep(host.tools, agent.extensions)
        self.agent_calls = 0

    async def _step(self, key, effect_id, body, model):
        at = self.scope.model_copy(
            update={"path": child_path(self.scope.path, effect_id)}
        )
        if key in self.host.saved:
            self.host.replayed.append(at.path)
            return model.model_validate_json(self.host.saved[key])
        result = await body(at)
        if isinstance(self.host.saved.get(key), list):
            self.host.saved[key].append(result.model_dump_json())
        else:
            self.host.saved[key] = result.model_dump_json()
        return result

    def llm(self, effect):
        async def complete(at):
            return response("ok")

        key = child_path(self.scope.path, effect.effect_id)
        return self._step(key, effect.effect_id, complete, ModelResult)

    def tool(self, effect):
        spec_ = self.specs[effect.call.name]
        key = child_path(self.scope.path, effect.effect_id)
        return self._step(
            key,
            effect.effect_id,
            lambda at: self.steps.run(effect, at, spec_, 1),
            EffectResult,
        )

    def agent(self, effect):
        if self.host.keyed == "path":
            key = child_path(self.scope.path, effect.effect_id)
            return self._step(
                key,
                effect.effect_id,
                lambda at: self.host.subagents.run(effect, at, 1),
                EffectResult,
            )
        index, self.agent_calls = self.agent_calls, self.agent_calls + 1
        return self._by_order(effect, index)

    async def _by_order(self, effect, index):
        finished = self.host.saved.setdefault(("order", self.scope.path), [])
        if index < len(finished):
            return EffectResult.model_validate_json(finished[index])
        at = self.scope.model_copy(
            update={"path": child_path(self.scope.path, effect.effect_id)}
        )
        result = await self.host.subagents.run(effect, at, 1)
        finished.append(result.model_dump_json())  # in the order children finish
        return result

    def ask(self, effects):
        raise NotImplementedError

    def is_control_flow(self, exc):
        return isinstance(exc, Kill)


def second_started(saved):
    return any("agent:0.1" in str(key) for key in saved)


class KillingTools(Tools):
    """`first` waits until `ready(saved)`; with `kill`, `second` dies once `first` is saved."""

    def __init__(self, saved, *, kill, ready=second_started):
        super().__init__(lambda call, ctx: "/".join(ctx.scope.path))
        self.saved, self.kill, self.ready = saved, kill, ready

    async def run(self, call, ctx):
        if ctx.scope.path == ("agent:0.0", "tool:0.0"):
            while not self.ready(self.saved):
                await asyncio.sleep(0)  # the first child finishes last
        if self.kill and ctx.scope.path == ("agent:0.1", "tool:1.0"):
            while ("agent:0.0",) not in self.saved:
                await asyncio.sleep(0)
            raise Kill()
        return await super().run(call, ctx)


def replay_brains():
    parent = ScriptBrain(
        [
            [
                delegate("agent:0.0", "first", "one"),
                delegate("agent:0.1", "second", "two"),
            ]
        ],
        name="parent",
        delegates={"f": "first", "s": "second"},
    )
    first = ScriptBrain([[call()]], name="first", tools=[spec()], finish="first-answer")
    second = ScriptBrain(
        [[call()], [call(effect_id="tool:1.0")]],
        name="second",
        tools=[spec()],
        finish="second-answer",
    )
    return parent, first, second


async def test_replay_after_a_kill_reruns_only_unfinished_work_and_never_swaps():
    reference, clean_saved = replay_brains(), {}
    clean = DurableHost(
        reference, clean_saved, tools=KillingTools(clean_saved, kill=False)
    )
    expected = await clean.start("parent")

    saved = {}
    with pytest.raises(Kill):
        await DurableHost(
            replay_brains(), saved, tools=KillingTools(saved, kill=True)
        ).start("parent")
    assert ("agent:0.0",) in saved and ("agent:0.1",) not in saved

    parent, first, second = replay_brains()
    tools = KillingTools(saved, kill=False)
    replay = DurableHost([parent, first, second], saved, tools=tools)
    assert await replay.start("parent") == expected
    assert not first.started  # a finished child is reused, not re-run
    assert [ctx.scope.path for _, ctx in tools.calls] == [("agent:0.1", "tool:1.0")]
    assert ("agent:0.0",) in replay.replayed
    assert ("agent:0.1", "tool:0.0") in replay.replayed
    assert parent.folded[0] == reference[0].folded[0]
    assert [r.value["answer"] for r in parent.folded[0]] == [
        "first-answer",
        "second-answer",
    ]


async def test_results_matched_by_call_order_are_caught_not_swapped():
    saved = {}
    killer = ScriptBrain(
        [
            [
                delegate("agent:0.0", "first", "one"),
                delegate("agent:0.1", "second", "two"),
            ],
            [call("echo", effect_id="tool:1.0")],
        ],
        name="parent",
        delegates={"f": "first", "s": "second"},
        tools=[spec()],
    )
    _, first, second = replay_brains()

    class DieAfterTheJoin(KillingTools):
        async def run(self, call, ctx):
            if ctx.scope.path == ("tool:1.0",):
                raise Kill()
            return await super().run(call, ctx)

    with pytest.raises(Kill):
        await DurableHost(
            [killer, first, second],
            saved,
            tools=DieAfterTheJoin(
                saved, kill=False, ready=lambda saved: saved.get(("order", ()))
            ),
            keyed="order",
        ).start("parent")
    finished = [EffectResult.model_validate_json(r) for r in saved[("order", ())]]
    assert [r.effect_id for r in finished] == ["agent:0.1", "agent:0.0"]

    _, first, second = replay_brains()
    killer.folded.clear()
    with pytest.raises(EffectIdMismatch):
        await DurableHost(
            [killer, first, second], saved, tools=Tools(), keyed="order"
        ).start("parent")
    assert killer.folded == []  # the parent never folds a swapped result


async def test_replayed_budget_shares_are_identical(tmp_path):
    """The share a re-run child gets is rebuilt from the saved siblings, not timing."""
    saved = {}

    def brains():
        root = ScriptBrain(
            [[delegate("agent:0.0", "first"), delegate("agent:0.1", "second")]],
            name="parent",
            delegates={"f": "first", "s": "second"},
        )
        workers = [
            ScriptBrain(
                [[call(effect_id=f"tool:{i}.0")] for i in range(9)],
                name=name,
                tools=[spec()],
            )
            for name in ("first", "second")
        ]
        return [root, *workers]

    clean = await DurableHost(brains(), {}, tools=Tools(), budget=9).start("parent")

    class DieInSecond(Tools):
        async def run(self, call, ctx):
            if ctx.scope.path == ("agent:0.1", "tool:2.0"):
                while ("agent:0.0",) not in saved:
                    await asyncio.sleep(0)
                raise Kill()
            return await super().run(call, ctx)

    with pytest.raises(Kill):
        await DurableHost(brains(), saved, tools=DieInSecond(), budget=9).start(
            "parent"
        )
    replayed = await DurableHost(brains(), saved, tools=Tools(), budget=9).start(
        "parent"
    )
    assert replayed == clean
    assert clean.steps == 9 and clean.status == "stopped"


def test_delegation_carries_its_share_through_json():
    d = Delegation(effect_id="agent:0.0", agent="a", task="t", budget=4)
    assert Delegation.model_validate_json(d.model_dump_json()) == d
    assert isinstance(d, RunAgent) and d.kind == "agent"


async def test_model_requests_inside_a_child_carry_its_path(tmp_path):
    parent = ScriptBrain(
        [[delegate("agent:0.2", "child")]], name="parent", delegates={"c": "child"}
    )
    child = ScriptBrain([[CallLLM(effect_id="llm:0", messages=[])]], name="child")
    model = ScriptedModel({("agent:0.2", "llm:0"): response("hi")})
    await host(tmp_path, [parent, child], model=model).start("t", "parent", "x")
    assert [r.path for r in model.requests] == [("agent:0.2", "llm:0")]
    assert isinstance(model.requests[0], ModelRequest)


class PartialBrain(ScriptBrain):
    def partial_answer(self, state):
        return {"turns": state.turn}


@pytest.mark.parametrize("status", ["stopped", "failed"])
async def test_a_stopped_or_failed_child_carries_its_partial_answer(tmp_path, status):
    parent = ScriptBrain(
        [[delegate("agent:0.0", "child")]], name="parent", delegates={"c": "child"}
    )
    final = [CallLLM(effect_id="llm:1", messages=[])]
    child = PartialBrain([[call()], final, final], name="child", tools=[spec()])
    model = ScriptedModel({("agent:0.0", "llm:1"): ModelFailure("permanent", "down")})
    await host(
        tmp_path,
        [parent, child],
        model=model,
        max_steps=1 if status == "stopped" else 5,
        validator=JsonSchemaValidator(),
    ).start("t", "parent", "x")
    result = parent.folded[0][0]
    assert result.value["status"] == status
    assert result.value["answer"] == {"turns": 1}


async def test_a_partial_answer_that_is_not_json_is_a_brain_bug(tmp_path):
    from kernel.batch import BrainError

    class Bad(ScriptBrain):
        def partial_answer(self, state):
            return object()

    with pytest.raises(BrainError):
        await host(
            tmp_path,
            [Bad([[call()]], tools=[spec()])],
            max_steps=1,
            validator=JsonSchemaValidator(),
        ).start("t", "test", "x")


class KeyOnlyStore:
    """A ledger store with only get/start/finish/clear, like test_U17's double."""

    def __init__(self, inner):
        self.inner = inner

    def get(self, key):
        return self.inner.get(key)

    def start(self, key):
        return self.inner.start(key)

    def finish(self, key, result):
        return self.inner.finish(key, result)

    def clear(self, key):
        return self.inner.clear(key)


async def test_a_store_without_an_index_still_guards_calls_but_cannot_list(tmp_path):
    store = SQLiteLedgerStore(tmp_path / "h.sqlite")
    extension = LedgerExtension(KeyOnlyStore(store))
    at = run_scope("agent:0.0", "tool:0.0")
    tools = Tools("sent")
    step = ToolStep(tools, [extension])
    for _ in range(2):  # the replay returns the stored result
        result = await step.run(call(), at, spec(risk="write"), 1)
        assert result.value == "sent"
    assert len(tools.calls) == 1
    assert store.get(idempotency_key(at)).status == "done"
    assert store.under(run_scope()) == []  # nothing was recorded for it
    with pytest.raises(FailClosed):  # never an empty list that reads "nothing ran"
        extension.side_effects(run_scope("agent:0.0"))
