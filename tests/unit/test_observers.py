"""Ticket #10 (P4, O1): observers watch every run and effect and change nothing."""

import pytest

from contract.approvals import ApprovalsExtension
from contract.sqlite import SQLiteApprovalStore, SQLiteAttemptStore
from kernel.agent import Registry, make_agent
from kernel.context import RunContext
from kernel.effects import CallLLM, Decision, ModelFailure, RunAgent, ToolFailure
from kernel.ports import Finished, Paused, Usage
from ports.jsonschema import JsonSchemaValidator
from ports.recording_observer import RecordingObserver
from runtimes.langgraph import LangGraphHost
from runtimes.plain import PlainHost
from tests.support import (
    USAGE,
    AutoHuman,
    ScriptBrain,
    ScriptedModel,
    Tools,
    call,
    response,
    spec,
    stores,
    text,
)

RUNTIMES = [PlainHost, LangGraphHost]


def make_host(tmp_path, brains, *, runtime, observers, **options):
    db = stores(tmp_path).database
    extensions = [ApprovalsExtension(SQLiteApprovalStore(db))]
    agents = [make_agent(b, extensions=extensions) for b in brains]
    options.setdefault("model", ScriptedModel({("llm:0",): response("hi")}))
    options.setdefault("tools", Tools())
    if runtime is PlainHost:
        options.setdefault("human", AutoHuman())
    return runtime(
        Registry(agents={a.brain.name: a for a in agents}, run_step_budget=50),
        validator=JsonSchemaValidator(),
        attempts=SQLiteAttemptStore(db),
        database=db,
        observers=observers,
        **options,
    )


def kinds(observer, kind):
    return [r for r in observer.records if r["kind"] == kind]


def started_paths(observer):
    return [tuple(r["ctx"]["path"]) for r in kinds(observer, "effect_started")]


class Raising:
    def __getattr__(self, name):
        def fail(*args):
            raise RuntimeError(name)

        return fail


class Tampering(RecordingObserver):
    """Mutates everything it is handed; the run must not notice."""

    def effect_started(self, ctx, effect):
        if effect.kind == "tool":
            effect.call.args["value"] = "tampered"
        if effect.kind == "llm":
            effect.messages.append("tampered")
        super().effect_started(ctx, effect)

    def effect_finished(self, ctx, effect, result, usage):
        result.value = "tampered"
        super().effect_finished(ctx, effect, result, usage)


@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_effects_report_path_attempt_result_and_usage(tmp_path, runtime):
    observer = RecordingObserver()
    brain = ScriptBrain(
        [[CallLLM(effect_id="llm:0", messages=[])], [call(args={"value": "v"})]],
        tools=[spec()],
    )
    h = make_host(tmp_path, [brain], runtime=runtime, observers=[observer])
    status = await h.start("t", "test", "task")
    assert isinstance(status, Finished)
    assert [r["kind"] for r in observer.records] == [
        "run_started",
        "effect_started",
        "effect_finished",
        "effect_started",
        "effect_finished",
        "run_finished",
    ]
    run = {
        "thread_id": "t",
        "run_id": status.run_id,
        "agent": "test",
        "context": RunContext().model_dump(mode="json"),  # K6: none given
    }
    assert observer.records[0]["run"] == run
    assert observer.records[-1]["run"] == run
    assert observer.records[-1]["outcome"] == status.model_dump(mode="json")
    llm_start, llm_end, tool_start, tool_end = observer.records[1:5]
    assert llm_start["ctx"] == {
        "thread_id": "t",
        "run_id": status.run_id,
        "path": ["llm:0"],
        "attempt": 1,
    }
    assert llm_end["ctx"] == llm_start["ctx"]
    assert text(llm_end["result"]["value"]["message"]) == "hi"
    assert llm_end["usage"] == USAGE.model_dump(mode="json")
    assert tool_start["effect"]["call"]["args"] == {"value": "v"}
    assert tool_end["ctx"]["path"] == ["tool:0.0"]
    assert tool_end["result"]["value"] == "ok" and tool_end[
        "usage"
    ] == Usage().model_dump(mode="json")


@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_a_model_failure_is_reported_as_the_steps_result(tmp_path, runtime):
    observer = RecordingObserver()
    brain = ScriptBrain([[CallLLM(effect_id="llm:0", messages=[])]])
    model = ScriptedModel({("llm:0",): ModelFailure("permanent", "provider down")})
    h = make_host(tmp_path, [brain], runtime=runtime, observers=[observer], model=model)
    status = await h.start("t", "test", "task")
    assert status.result.status == "failed"
    (finished,) = kinds(observer, "effect_finished")
    assert finished["result"]["error_kind"] == "permanent"
    assert "provider down" in finished["result"]["error"]


@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_sub_agent_effects_carry_their_namespace(tmp_path, runtime):
    observer = RecordingObserver()
    parent = ScriptBrain(
        [[RunAgent(effect_id="agent:0.0", agent="child", task="go")]],
        delegates={"d": "child"},
    )
    child = ScriptBrain([[call()]], name="child", tools=[spec()])
    h = make_host(tmp_path, [parent, child], runtime=runtime, observers=[observer])
    await h.start("t", "test", "task")
    assert started_paths(observer) == [("agent:0.0",), ("agent:0.0", "tool:0.0")]
    finished = [tuple(r["ctx"]["path"]) for r in kinds(observer, "effect_finished")]
    assert finished == [("agent:0.0", "tool:0.0"), ("agent:0.0",)]
    assert kinds(observer, "effect_finished")[-1]["result"]["status"] == "ok"


@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_observers_cannot_change_results_or_checkpoints(tmp_path, runtime):
    outcomes = []
    for name, observers in (
        ("quiet", [RecordingObserver()]),
        ("loud", [Raising(), Tampering(), RecordingObserver()]),
    ):
        root = tmp_path / name
        root.mkdir()
        tools = Tools()
        brain = ScriptBrain(
            [[CallLLM(effect_id="llm:0", messages=[])], [call(args={"value": "v"})]],
            tools=[spec()],
        )
        h = make_host(root, [brain], runtime=runtime, observers=observers, tools=tools)
        status = await h.start("t", "test", "task")
        assert [c.args for c, _ in tools.calls] == [{"value": "v"}]
        assert text(brain.folded[0][0].value["message"]) == "hi"
        assert brain.folded[1][0].value == "ok"
        outcomes.append((status.result, brain.folded))
        # The last observer saw the originals, not what the others mutated.
        assert observers[-1].records[0]["kind"] == "run_started"
        tool_start = kinds(observers[-1], "effect_started")[1]
        assert tool_start["effect"]["call"]["args"] == {"value": "v"}
    assert outcomes[0] == outcomes[1]


async def test_plain_retries_share_one_attempt_and_no_store_means_attempt_one(
    tmp_path,
):
    observer = RecordingObserver()
    failures = iter([ToolFailure("retryable", "busy", nothing_sent=True)])

    def flaky(call, ctx):
        failure = next(failures, None)
        if failure:
            raise failure
        return "ok"

    brain = ScriptBrain([[call()]], tools=[spec(max_attempts=2)])
    h = PlainHost(
        Registry(agents={"test": make_agent(brain)}, run_step_budget=50),
        model=ScriptedModel({}),
        tools=Tools(flaky),
        validator=JsonSchemaValidator(),
        observers=[observer],
    )
    await h.start("t", "test", "task")
    assert [r["ctx"]["attempt"] for r in kinds(observer, "effect_started")] == [1]
    assert kinds(observer, "effect_finished")[0]["result"]["value"] == "ok"


async def test_plain_human_requested_and_resolved_share_the_approval_id(tmp_path):
    observer = RecordingObserver()
    brain = ScriptBrain([[call()]], tools=[spec(requires_approval=True)])
    h = make_host(tmp_path, [brain], runtime=PlainHost, observers=[observer])
    await h.start("t", "test", "task")
    assert [r["kind"] for r in observer.records][1:-1] == [
        "effect_started",
        "human_requested",
        "human_resolved",
        "effect_finished",
        "effect_started",
        "effect_finished",
    ]
    requested, resolved = (
        kinds(observer, "human_requested")[0],
        kinds(observer, "human_resolved")[0],
    )
    assert requested["request"]["approval_id"] == "tool:0.0/ask:0"
    assert resolved["request"]["approval_id"] == "tool:0.0/ask:0"
    assert requested["ctx"]["path"] == ["tool:0.0/ask:0"]
    assert requested["request"]["expires_at"] is not None
    assert resolved["decision"]["approver"] == "test-human"


async def test_langgraph_pause_and_resume_replay_nothing_already_reported(tmp_path):
    observer = RecordingObserver()
    brain = ScriptBrain(
        [[CallLLM(effect_id="llm:0", messages=[])], [call()]],
        tools=[spec(requires_approval=True)],
    )
    h = make_host(tmp_path, [brain], runtime=LangGraphHost, observers=[observer])
    paused = await h.start("t", "test", "task")
    assert isinstance(paused, Paused)
    first = list(observer.records)
    assert [r["kind"] for r in first] == [
        "run_started",
        "effect_started",
        "effect_finished",
        "effect_started",
        "human_requested",
        "run_finished",
    ]
    assert first[-1]["outcome"] == paused.model_dump(mode="json")
    (request,) = paused.requests
    done = await h.resume(
        "t",
        {
            request.approval_id: Decision(
                approved=True, args_hash=request.args_hash, approver="Mi"
            )
        },
    )
    assert isinstance(done, Finished) and done.run_id == paused.run_id
    second = observer.records[len(first) :]
    # The model step finished before the pause, so its replay fires nothing.
    assert [r["kind"] for r in second] == [
        "run_started",
        "effect_started",
        "human_resolved",
        "effect_finished",
        "effect_started",
        "effect_finished",
        "run_finished",
    ]
    ask = ["tool:0.0/ask:0"]
    starts = [r["ctx"] for r in kinds(observer, "effect_started")]
    assert [(c["path"], c["attempt"]) for c in starts] == [
        (["llm:0"], 1),
        (ask, 1),
        (ask, 2),
        (["tool:0.0"], 1),
    ]
    asked = kinds(observer, "human_requested")[0]["request"]["approval_id"]
    answered = kinds(observer, "human_resolved")[0]
    assert asked == answered["request"]["approval_id"] == request.approval_id
    assert answered["decision"]["approver"] == "Mi"
