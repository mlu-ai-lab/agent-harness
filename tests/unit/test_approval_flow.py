"""Ticket #5 (C2): kernel-issued approvals, one pause, stale and expired answers.

`PausingHost` is a minimal durable host built only from public seams: every step
result survives a pause, and each resume replays the kernel from the top, as a
LangGraph entrypoint does. It shows what #8 has to wire: stamp and emit open
requests as one pause, settle answers through `ApprovalDesk` before resuming.
"""

import asyncio
import time

import pytest

from contract.approvals import ApprovalDesk, ApprovalsExtension, args_hash
from contract.ledger import LedgerExtension
from contract.permissions import PermissionsExtension
from contract.sqlite import SQLiteApprovalStore, SQLiteLedgerStore
from kernel.agent import FailClosed, Registry, make_agent, run_agent
from kernel.batch import BrainError, run_batch
from kernel.brain import Pins
from kernel.effects import (
    ApprovalRequest,
    AskHuman,
    Decision,
    EffectResult,
    RunAgent,
)
from kernel.ids import RunScope, child_path
from kernel.pipeline import Allow, NeedsApproval, Stage
from kernel.ports import Finished, Paused
from kernel.steps import ToolStep
from ports.jsonschema import JsonSchemaValidator
from runtimes.plain import PlainHost
from tests.support import AutoHuman, ScriptBrain, ScriptedModel, Tools, call, spec

RUN = RunScope(thread_id="t", run_id="r", path=())


def approve(request, **changes):
    values = {"approved": True, "args_hash": request.args_hash, "approver": "Mi"}
    return Decision(**(values | changes))


class Pause(BaseException):
    """The test host's control flow, like LangGraph's GraphInterrupt."""


class PausingHost:
    def __init__(self, tmp_path, brain, *, tools=None, extensions=(), run_id="r"):
        self.store = SQLiteApprovalStore(tmp_path / "harness.sqlite")
        self.agent = make_agent(
            brain, extensions=[ApprovalsExtension(self.store), *extensions]
        )
        self.desk = ApprovalDesk.of(self.agent.extensions, brain.tools)
        self.specs = {tool.name: tool for tool in brain.tools}
        self.scope = RUN.model_copy(update={"run_id": run_id})
        self.tools = tools or Tools()
        self.step = ToolStep(self.tools, self.agent.extensions)
        self.saved: dict[tuple[str, ...], EffectResult] = {}  # durable step results
        self.emitted: dict[str, AskHuman] = {}  # approval id -> request as emitted
        self.open: list[AskHuman] = []
        self.segment = 0

    async def start(self):
        return await self._run()

    async def resume(self, answers):
        now = time.time()
        for approval_id, answer in answers.items():
            effect = self.emitted[approval_id]
            # Recorded before resuming: the answer completes the ask step durably.
            result = self.desk.settle(effect, answer, now)
            if result is not None:
                self.saved[self._path(effect.effect_id)] = result
        self.segment += 1
        return await self._run()

    async def _run(self):
        self.open = []
        try:
            result = await run_agent(
                self.agent,
                "task",
                Pins(),
                self,
                budget=50,
                validator=JsonSchemaValidator(),
                scope=self.scope,
            )
        except Pause:
            requests = [effect.request for effect in self.open]
            return Paused(
                run_id=self.scope.run_id, segment=self.segment, requests=requests
            )
        return Finished(run_id=self.scope.run_id, result=result)

    def _path(self, effect_id):
        return child_path(self.scope.path, effect_id)

    async def tool(self, effect):
        path = self._path(effect.effect_id)
        if path not in self.saved:
            scope = self.scope.model_copy(update={"path": path})
            spec = self.specs[effect.call.name]
            self.saved[path] = await self.step.run(effect, scope, spec, 1)
        return self.saved[path]

    async def ask(self, effects):
        now = time.time()
        for effect in effects:
            path = self._path(effect.effect_id)
            if path in self.saved:
                continue
            approval_id = effect.request.approval_id
            emitted = self.emitted.get(approval_id) or self.desk.stamp(effect, now)
            result = self.desk.settle(emitted, None, now)
            if result is None:  # emitted once; re-emitted with the same stamp
                self.emitted[approval_id] = emitted
                self.open.append(emitted)
            else:
                self.saved[path] = result
        if self.open:
            raise Pause()
        return [self.saved[self._path(effect.effect_id)] for effect in effects]

    def is_control_flow(self, exc):
        return isinstance(exc, Pause)


def gated_brain(n=1, **options):
    return ScriptBrain(
        [[call(effect_id=f"tool:0.{i}", call_id=f"c{i}") for i in range(n)]],
        tools=[spec(requires_approval=True, **options)],
    )


# The kernel issues the question (K7, ADR 0002).


async def test_kernel_issues_the_ask_with_positional_id_and_run_scope(tmp_path):
    brain = ScriptBrain(
        [[call(args={"value": "x"}, call_id="call_7")]],
        tools=[spec(requires_approval=True)],
    )
    paused = await PausingHost(tmp_path, brain, run_id="run-1").start()
    assert isinstance(paused, Paused)
    [request] = paused.requests
    assert request.approval_id == "tool:0.0/ask:0"
    assert request.scope == RunScope(thread_id="t", run_id="run-1", path=("tool:0.0",))
    assert request.target_call_id == "call_7"
    assert (request.tool, request.args) == ("echo", {"value": "x"})
    assert request.args_hash == args_hash("echo", {"value": "x"})
    assert request.reason == "echo requires approval"
    assert brain.folded == []


async def test_non_canonical_arguments_are_invalid_before_any_question(tmp_path):
    class Permissive:
        def validate(self, schema, args):
            return []

    tools, human = Tools(), AutoHuman()
    brain = ScriptBrain(
        [[call(args={"value": float("nan")})]], tools=[spec(requires_approval=True)]
    )
    store = SQLiteApprovalStore(tmp_path / "harness.sqlite")
    host = PlainHost(
        Registry(
            {"test": make_agent(brain, extensions=[ApprovalsExtension(store)])}, 50
        ),
        model=ScriptedModel({}),
        tools=tools,
        human=human,
        validator=Permissive(),
    )
    await host.start("t", "test", "task")
    assert human.requests == tools.calls == []
    assert brain.folded[0][0].error_kind == "invalid_args"


async def test_needs_approval_without_an_approvals_extension_fails_closed(tmp_path):
    class Guard:
        stage = Stage.GUARDRAILS
        provides = frozenset()

        def check(self, call, ctx):
            return NeedsApproval(reason="big spend")

    tools = Tools()
    brain = ScriptBrain([[call()]], tools=[spec()])
    host = PlainHost(
        Registry({"test": make_agent(brain, extensions=[Guard()])}, 50),
        model=ScriptedModel({}),
        tools=tools,
        human=AutoHuman(),
        validator=JsonSchemaValidator(),
    )
    with pytest.raises(FailClosed, match="approvals"):
        await host.start("t", "test", "task")
    assert tools.calls == []


async def test_a_guardrail_can_gate_a_tool_and_its_reason_reaches_the_human(tmp_path):
    class Guard:
        stage = Stage.GUARDRAILS
        provides = frozenset()

        def check(self, call, ctx):
            return NeedsApproval(reason="big spend") if call.call.args else Allow()

    tools, human = Tools(), AutoHuman()
    brain = ScriptBrain(
        [[call(), call(effect_id="tool:0.1", args={"value": "1e6"})]], tools=[spec()]
    )
    store = SQLiteApprovalStore(tmp_path / "harness.sqlite")
    host = PlainHost(
        Registry(
            {
                "test": make_agent(
                    brain, extensions=[Guard(), ApprovalsExtension(store)]
                )
            },
            50,
        ),
        model=ScriptedModel({}),
        tools=tools,
        human=human,
        validator=JsonSchemaValidator(),
    )
    await host.start("t", "test", "task")
    assert [(r.approval_id, r.reason) for r in human.requests] == [
        ("tool:0.1/ask:0", "big spend")
    ]
    assert len(tools.calls) == 2


async def test_brain_questions_get_the_kernels_run_scope(tmp_path):
    forged = ApprovalRequest(
        approval_id="q",
        scope=RunScope(thread_id="other", run_id="other", path=("tool:9.0",)),
        target_call_id="q",
        tool="question",
        args={},
        args_hash="h",
    )
    human = AutoHuman()
    brain = ScriptBrain([[AskHuman(effect_id="ask:0", request=forged)]])
    host = PlainHost(
        Registry({"test": make_agent(brain)}, 50),
        model=ScriptedModel({}),
        tools=Tools(),
        human=human,
    )
    finished = await host.start("t", "test", "task")
    assert human.requests[0].scope == RunScope(
        thread_id="t", run_id=finished.run_id, path=("ask:0",)
    )


async def test_call_limits_count_gated_calls_when_they_pass_the_checks(tmp_path):
    gated = spec(requires_approval=True)
    tools, human = Tools(), AutoHuman()
    brain = ScriptBrain(
        [[call(), call(effect_id="tool:0.1", call_id="c1")]], tools=[gated]
    )
    store = SQLiteApprovalStore(tmp_path / "harness.sqlite")
    extensions = [
        PermissionsExtension([gated], limits={"echo": 1}),
        ApprovalsExtension(store),
    ]
    host = PlainHost(
        Registry({"test": make_agent(brain, extensions=extensions)}, 50),
        model=ScriptedModel({}),
        tools=tools,
        human=human,
        validator=JsonSchemaValidator(),
    )
    await host.start("t", "test", "task")
    assert [r.approval_id for r in human.requests] == ["tool:0.0/ask:0"]
    assert [r.error_kind for r in brain.folded[0]] == [None, "invalid_args"]
    assert len(tools.calls) == 1


# PlainHost answers inline and never pauses (R2).


def plain(tmp_path, brain, human, *, tools=None, extensions=()):
    store = SQLiteApprovalStore(tmp_path / "harness.sqlite")
    agent = make_agent(brain, extensions=[ApprovalsExtension(store), *extensions])
    host = PlainHost(
        Registry({brain.name: agent}, 50),
        model=ScriptedModel({}),
        tools=tools or Tools(),
        human=human,
        validator=JsonSchemaValidator(),
    )
    return host, store


async def test_plain_records_each_decision_and_reports_a_denial_as_permanent(tmp_path):
    class Split(AutoHuman):
        async def ask(self, requests):
            answers = await super().ask(requests)
            first = requests[0].approval_id
            answers[first] = answers[first].model_copy(
                update={"approved": False, "message": "not this one"}
            )
            return answers

    tools, human = Tools(), Split()
    brain = gated_brain(2)
    host, store = plain(tmp_path, brain, human, tools=tools)
    finished = await host.start("t", "test", "task")
    assert finished.result.status == "done"
    denied, approved = brain.folded[0]
    assert denied.error_kind == "permanent"
    assert denied.error == "Denied by test-human: not this one"
    assert approved.error_kind is None and approved.value == "ok"
    assert [call.id for call, _ in tools.calls] == ["c1"]
    assert len(human.requests) == 2  # both in one question round
    for request in human.requests:
        assert request.scope.run_id == finished.run_id
        assert store.get(request.scope).args_hash == request.args_hash
    assert store.get(human.requests[0].scope).approved is False


async def test_plain_stamps_expiry_from_the_tool_ttl(tmp_path, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 1000.0)
    human = AutoHuman()
    host, _ = plain(tmp_path, gated_brain(approval_ttl_s=60), human)
    await host.start("t", "test", "task")
    assert human.requests[0].expires_at == 1060.0


async def test_plain_asks_again_for_unanswered_and_stale_answers(tmp_path):
    rounds = []

    class Partial:
        async def ask(self, requests):
            rounds.append([r.approval_id for r in requests])
            if len(rounds) == 1:  # answer only the first, for the wrong arguments
                return {requests[0].approval_id: approve(requests[0], args_hash="x")}
            return {r.approval_id: approve(r) for r in requests}

    tools = Tools()
    host, _ = plain(tmp_path, gated_brain(2), Partial(), tools=tools)
    await host.start("t", "test", "task")
    # Unanswered keeps its id; the stale one is asked again under a new id.
    assert rounds == [
        ["tool:0.0/ask:0", "tool:0.1/ask:0"],
        ["tool:0.1/ask:0"],
        ["tool:0.0/ask:1"],
    ]
    assert len(tools.calls) == 2


async def test_plain_fails_closed_when_the_human_port_answers_nothing(tmp_path):
    class Silent:
        async def ask(self, requests):
            return {}

    tools = Tools()
    host, _ = plain(tmp_path, gated_brain(), Silent(), tools=tools)
    with pytest.raises(FailClosed, match="unanswered"):
        await host.start("t", "test", "task")
    assert tools.calls == []


# A durable host: one pause, partial answers, stale and expired answers.


async def test_one_pause_carries_every_question_and_siblings_finish_first(tmp_path):
    tools = Tools()
    brain = ScriptBrain(
        [
            [
                call("free"),
                call(effect_id="tool:0.1", call_id="c1"),
                call(effect_id="tool:0.2", call_id="c2"),
            ]
        ],
        tools=[spec(requires_approval=True), spec("free")],
    )
    host = PausingHost(tmp_path, brain, tools=tools)
    paused = await host.start()
    assert [r.approval_id for r in paused.requests] == [
        "tool:0.1/ask:0",
        "tool:0.2/ask:0",
    ]
    assert [call.name for call, _ in tools.calls] == ["free"]  # sibling ran first
    first, second = paused.requests

    again = await host.resume({first.approval_id: approve(first)})
    assert isinstance(again, Paused)
    assert again.requests == [second]  # same id and same expiry
    assert host.store.get(first.scope) == approve(first)  # recorded before resuming
    # An approved call waits until every question of its batch is settled.
    assert [call.name for call, _ in tools.calls] == ["free"]

    done = await host.resume({second.approval_id: approve(second)})
    assert isinstance(done, Finished) and done.result.status == "done"
    assert [call.id for call, _ in tools.calls] == ["call_0", "c1", "c2"]
    assert [r.error_kind for r in brain.folded[0]] == [None, None, None]


async def test_stale_hash_is_asked_again_under_a_new_id_and_never_runs(tmp_path):
    tools = Tools()
    host = PausingHost(tmp_path, gated_brain(), tools=tools)
    original = (await host.start()).requests[0]
    again = await host.resume(
        {original.approval_id: approve(original, args_hash="wrong")}
    )
    fresh = again.requests[0]
    assert fresh.approval_id == "tool:0.0/ask:1"
    assert fresh.args_hash == original.args_hash
    assert tools.calls == [] and host.store.get(original.scope) is None
    # Replaying again re-derives the same numbering from the saved answers.
    assert (await host.resume({})).requests == [fresh]
    done = await host.resume({fresh.approval_id: approve(fresh)})
    assert isinstance(done, Finished) and len(tools.calls) == 1


async def test_invalid_answer_is_rejected_and_the_same_question_stays_open(tmp_path):
    host = PausingHost(tmp_path, gated_brain())
    request = (await host.start()).requests[0]
    typed = approve(request).model_dump()
    for bad in ({"approved": "nonsense"}, {**typed, "approved": "yes"}, "yes"):
        again = await host.resume({request.approval_id: bad})
        assert again.requests == [request]
    assert host.store.get(request.scope) is None


async def test_expired_answer_is_stale_but_a_recorded_decision_still_runs(
    tmp_path, monkeypatch
):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    tools = Tools()
    host = PausingHost(tmp_path, gated_brain(approval_ttl_s=10), tools=tools)
    request = (await host.start()).requests[0]
    assert request.expires_at == 1010.0

    clock[0] = 1011.0
    again = await host.resume({request.approval_id: approve(request)})
    fresh = again.requests[0]
    assert fresh.approval_id == "tool:0.0/ask:1" and fresh.expires_at == 1021.0
    assert host.store.get(request.scope) is None  # an expired answer is never recorded
    assert tools.calls == []

    clock[0] = 1015.0  # answered in time, recorded; then the run waits past expiry
    host.desk.settle(host.emitted[fresh.approval_id], approve(fresh), clock[0])
    clock[0] = 5000.0
    done = await host.resume({})
    assert isinstance(done, Finished) and len(tools.calls) == 1


async def test_an_open_question_that_expires_is_reissued(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    host = PausingHost(tmp_path, gated_brain(approval_ttl_s=10))
    request = (await host.start()).requests[0]
    clock[0] = 1005.0
    assert (await host.resume({})).requests == [request]
    clock[0] = 1020.0
    [fresh] = (await host.resume({})).requests
    assert fresh.approval_id == "tool:0.0/ask:1" and fresh.expires_at == 1030.0


async def test_a_crash_after_recording_is_answered_from_the_store(tmp_path):
    tools = Tools()
    host = PausingHost(tmp_path, gated_brain(), tools=tools)
    request = (await host.start()).requests[0]
    host.desk.settle(host.emitted[request.approval_id], approve(request), time.time())
    # The process dies before the ask step is saved: a new host, same store.
    replay = PausingHost(tmp_path, gated_brain(), tools=tools)
    done = await replay.start()
    assert isinstance(done, Finished) and len(tools.calls) == 1
    assert replay.emitted == {}  # never asked the human


async def test_a_denial_is_recorded_and_replayed_from_the_store(tmp_path):
    brain = gated_brain()
    host = PausingHost(tmp_path, brain)
    request = (await host.start()).requests[0]
    denial = approve(request, approved=False, message="too risky")
    done = await host.resume({request.approval_id: denial})
    assert isinstance(done, Finished) and done.result.status == "done"
    assert brain.folded[0][0].error_kind == "permanent"
    assert "too risky" in brain.folded[0][0].error
    replayed = PausingHost(tmp_path, gated_brain())
    assert isinstance(await replayed.start(), Finished)


@pytest.mark.parametrize(
    "scope,digest",
    [
        (RunScope(thread_id="t", run_id="other", path=("tool:0.0",)), None),
        (RunScope(thread_id="other", run_id="r", path=("tool:0.0",)), None),
        (RunScope(thread_id="t", run_id="r", path=("tool:1.0",)), None),
        (RunScope(thread_id="t", run_id="r", path=("agent:0.0", "tool:0.0")), None),
        (RunScope(thread_id="t", run_id="r", path=("tool:0.0",)), "other-args"),
    ],
)
async def test_a_decision_for_another_run_path_or_arguments_never_authorises(
    tmp_path, scope, digest
):
    tools = Tools()
    host = PausingHost(tmp_path, gated_brain(), tools=tools)
    digest = digest or args_hash("echo", {})
    host.store.put(scope, Decision(approved=True, args_hash=digest, approver="Mi"))
    paused = await host.start()
    assert isinstance(paused, Paused) and tools.calls == []


async def test_repeated_provider_call_ids_never_share_a_decision(tmp_path):
    tools = Tools()
    brain = ScriptBrain(
        [[call(effect_id=f"tool:{i}.0", args={"value": "same"})] for i in range(2)],
        tools=[spec(risk="write", requires_approval=True)],
    )
    ledger = LedgerExtension(SQLiteLedgerStore(tmp_path / "harness.sqlite"))
    host = PausingHost(tmp_path, brain, tools=tools, extensions=[ledger])
    first = (await host.start()).requests[0]
    second = (await host.resume({first.approval_id: approve(first)})).requests[0]
    assert second.approval_id == "tool:1.0/ask:0"
    assert second.args_hash == first.args_hash and second.target_call_id == "call_0"
    assert isinstance(
        await host.resume({second.approval_id: approve(second)}), Finished
    )
    assert len({ctx.idempotency_key for _, ctx in tools.calls}) == 2


# K3: a sibling's pause still lets the batch's questions join the same pause.


async def test_batch_asks_its_questions_even_when_a_sibling_paused():
    asked = []

    class Runtime:
        async def agent(self, effect):
            await asyncio.sleep(0)
            raise Pause("child")

        async def ask(self, effects):
            asked.extend(effect.effect_id for effect in effects)
            raise Pause("ask")

        def is_control_flow(self, exc):
            return isinstance(exc, Pause)

    request = ApprovalRequest(
        approval_id="tool:0.1/ask:0",
        scope=RUN,
        target_call_id="c",
        tool="echo",
        args={},
        args_hash="h",
    )
    child = RunAgent(effect_id="agent:0.0", agent="child", task="small")
    human = AskHuman(effect_id="tool:0.1/ask:0", request=request)
    with pytest.raises(Pause) as paused:
        await run_batch([child, human], Runtime())
    assert asked == ["tool:0.1/ask:0"]
    # The child's pause is recorded by its own step; the batch's own ask pause
    # is the one that propagates, so the host sees this batch's questions.
    assert paused.value.args == ("ask",)


async def test_batch_raises_a_real_failure_without_asking():
    class Runtime:
        async def agent(self, effect):
            raise RuntimeError("boom")

        async def ask(self, effects):
            pytest.fail("a failed batch must not ask")

        def is_control_flow(self, exc):
            return False

    request = ApprovalRequest(
        approval_id="a",
        scope=RUN,
        target_call_id="c",
        tool="echo",
        args={},
        args_hash="h",
    )
    with pytest.raises(RuntimeError, match="boom"):
        await run_batch(
            [
                RunAgent(effect_id="agent:0.0", agent="child", task="small"),
                AskHuman(effect_id="ask:0", request=request),
            ],
            Runtime(),
        )


# Interrupt ids are unique in the run: the full effect path, not the bare effect id.


async def test_a_sub_agents_question_carries_its_full_effect_path(tmp_path):
    host = PausingHost(tmp_path, gated_brain())
    host.scope = host.scope.model_copy(update={"path": ("agent:0.1",)})
    [request] = (await host.start()).requests
    assert request.approval_id == "agent:0.1/tool:0.0/ask:0"
    assert request.scope.path == ("agent:0.1", "tool:0.0")


async def test_a_stale_sub_agent_question_is_reissued_under_its_path(tmp_path):
    host = PausingHost(tmp_path, gated_brain())
    host.scope = host.scope.model_copy(update={"path": ("agent:0.1",)})
    [request] = (await host.start()).requests
    stale = approve(request, args_hash="other")
    [again] = (await host.resume({request.approval_id: stale})).requests
    assert again.approval_id == "agent:0.1/tool:0.0/ask:1"


async def test_a_brain_question_reusing_a_kernel_interrupt_id_is_a_brain_bug(tmp_path):
    forged = ApprovalRequest(
        approval_id="tool:0.0/ask:0",
        scope=RUN,
        target_call_id="q",
        tool="question",
        args={},
        args_hash="h",
    )
    human = AutoHuman()
    brain = ScriptBrain(
        [[call(), AskHuman(effect_id="ask:0", request=forged)]],
        tools=[spec(requires_approval=True)],
    )
    store = SQLiteApprovalStore(tmp_path / "harness.sqlite")
    host = PlainHost(
        Registry(
            {"test": make_agent(brain, extensions=[ApprovalsExtension(store)])}, 50
        ),
        model=ScriptedModel({}),
        tools=Tools(),
        human=human,
        validator=JsonSchemaValidator(),
    )
    with pytest.raises(BrainError, match="interrupt"):
        await host.start("t", "test", "task")
    assert human.requests == []


# Arguments with no canonical JSON are invalid for every tool, before any check.


@pytest.mark.parametrize("gate", ["none", "block", "needs-approval"])
async def test_non_canonical_arguments_are_invalid_before_guardrails(tmp_path, gate):
    class Permissive:
        def validate(self, schema, args):
            return []

    class Guard:
        stage = Stage.GUARDRAILS
        provides = frozenset()

        def check(self, call, ctx):
            if gate == "block":
                from kernel.pipeline import Block

                return Block(reason="blocked")
            return NeedsApproval(reason="gated") if gate != "none" else Allow()

    tools, human = Tools(), AutoHuman()
    brain = ScriptBrain([[call(args={"value": float("inf")})]], tools=[spec()])
    host = PlainHost(
        Registry({"test": make_agent(brain, extensions=[Guard()])}, 50),
        model=ScriptedModel({}),
        tools=tools,
        human=human,
        validator=Permissive(),
    )
    await host.start("t", "test", "task")
    assert human.requests == tools.calls == []
    assert brain.folded[0][0].error_kind == "invalid_args"
