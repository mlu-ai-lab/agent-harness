"""Ticket #48 (E2): the recording store, the Recorder and the replay ports."""

from hashlib import sha256

import pytest

from contract.observer import RunInfo
from contract.recording import (
    RecordedDecision,
    RecordedRun,
    Recording,
    RunRecords,
    model_request_hash,
    tool_request_hash,
)
from contract.sqlite import SQLiteRecordingStore
from kernel.context import CredentialsHandle, RunContext
from kernel.effects import (
    ApprovalRequest,
    AskHuman,
    CallLLM,
    CallTool,
    Decision,
    EffectResult,
    ModelFailure,
    RunAgent,
    ToolCall,
    ToolFailure,
    Usage,
)
from kernel.ids import RunScope
from kernel.observer import EffectContext
from kernel.ports import ModelRequest, ToolContext
from ports.replay import (
    Diverged,
    MeteredModel,
    RecordedDesk,
    Recorder,
    ReplayModel,
    ReplayTools,
    live_calls,
)
from tests.support import ScriptedModel, approve, backends, response, spec

MESSAGES = [{"role": "user", "parts": [{"type": "text", "text": "Hi"}]}]


def recording(path=("llm:0",), attempt=1, *, run="r", result="x", kind="tool"):
    return Recording(
        thread_id="t",
        run_id=run,
        path=path,
        attempt=attempt,
        kind=kind,
        request_hash="h",
        result=result,
    )


def ctx(path, attempt=1, run="r"):
    return EffectContext(thread_id="t", run_id=run, path=path, attempt=attempt)


def tool_ctx(path=("tool:0.0",)):
    scope = RunScope(thread_id="t2", run_id="r2", path=path)
    return ToolContext(scope=scope, idempotency_key="k", attempt=1, spec=spec("echo"))


def llm(messages=MESSAGES, settings=None):
    return CallLLM(effect_id="llm:0", messages=messages, settings=settings or {})


def request(effect, path=("llm:0",)):
    return ModelRequest(
        path=path,
        messages=effect.messages,
        tools=effect.tools,
        settings=effect.settings,
    )


def echo(value="a", effect_id="tool:0.0"):
    return CallTool(
        effect_id=effect_id,
        call=ToolCall(id="c", name="echo", args={"value": value}),
    )


# The store -------------------------------------------------------------------


def test_put_keeps_the_first_recording_per_attempt_and_run_lists_one_run(tmp_path):
    store = SQLiteRecordingStore(tmp_path / "h.sqlite")
    store.put(recording(result="first"))
    store.put(recording(result="second"))  # same key: ignored
    store.put(recording(attempt=2, result="retry"))
    store.put(recording(run="other"))
    assert [(r.attempt, r.result) for r in store.run("r")] == [
        (1, "first"),
        (2, "retry"),
    ]
    assert store.run("missing") == []


def test_run_records_keep_the_first_start_and_decision(tmp_path):
    store = SQLiteRecordingStore(tmp_path / "h.sqlite")
    assert isinstance(store, RunRecords)
    store.begin(RecordedRun(thread_id="t", run_id="r", agent="lead", task="one"))
    store.begin(RecordedRun(thread_id="t", run_id="r", agent="lead", task="two"))
    assert store.started("r") == RecordedRun(
        thread_id="t", run_id="r", agent="lead", task="one"
    )
    assert store.started("missing") is None
    yes = Decision(approved=True, args_hash="a", approver="mi")
    no = Decision(approved=False, args_hash="a", approver="mi", message="no")

    def decided(approval_id, decision):
        return RecordedDecision(
            thread_id="t",
            run_id="r",
            path=("tool:1.0",),
            approval_id=approval_id,
            args_hash="a",
            decision=decision,
        )

    for answer in (decided("tool:1.0/ask:0", None), decided("tool:1.0/ask:0", no)):
        store.decide(answer)  # the second is ignored: one answer per ask
    store.decide(decided("tool:1.0/ask:1", yes))
    assert store.decisions("r") == [
        decided("tool:1.0/ask:0", None),
        decided("tool:1.0/ask:1", yes),
    ]


# Request hashes --------------------------------------------------------------


def test_request_hashes_ignore_key_order_and_change_with_what_was_asked():
    base = model_request_hash(MESSAGES, [], {"model": "a", "temperature": 0})
    assert base == model_request_hash(MESSAGES, [], {"temperature": 0, "model": "a"})
    assert base != model_request_hash(MESSAGES, [], {"model": "b", "temperature": 0})
    assert base != model_request_hash(
        MESSAGES, [spec()], {"model": "a", "temperature": 0}
    )
    other = [{"role": "user", "parts": [{"type": "text", "text": "Hello"}]}]
    assert base != model_request_hash(other, [], {"model": "a", "temperature": 0})
    assert tool_request_hash("echo", {"a": 1, "b": 2}) == tool_request_hash(
        "echo", {"b": 2, "a": 1}
    )
    assert tool_request_hash("echo", {"a": 1}) != tool_request_hash("echo", {"a": 2})
    assert tool_request_hash("echo", {}) != tool_request_hash("other", {})


def test_the_hash_encoding_is_pinned():
    """Stored hashes must mean the same in every process: compact, sorted UTF-8 JSON."""
    encoded = '["tool","echo",{"a":1,"value":"é"}]'.encode()
    assert (
        tool_request_hash("echo", {"value": "é", "a": 1}) == sha256(encoded).hexdigest()
    )


# The Recorder ----------------------------------------------------------------


def test_the_recorder_writes_model_and_tool_results_with_their_request_hash(tmp_path):
    store = SQLiteRecordingStore(tmp_path / "h.sqlite")
    recorder = Recorder(store)
    effect = llm(settings={"model": "a"})
    answer = response("hi")
    recorder.effect_finished(
        ctx(("llm:0",)),
        effect,
        EffectResult(effect_id="llm:0", value=answer.model_dump(mode="json")),
        answer.usage,
    )
    failed = EffectResult(effect_id="tool:0.0", error_kind="permanent", error="boom")
    recorder.effect_finished(ctx(("tool:0.0",)), echo(), failed, Usage())
    model, tool = sorted(store.run("r"), key=lambda r: r.path)
    assert model.kind == "model"
    assert model.request_hash == model_request_hash(MESSAGES, [], {"model": "a"})
    assert isinstance(model.result, dict)
    assert model.result["value"] == answer.model_dump(mode="json")
    assert "redacted_request" not in model.result
    assert tool.kind == "tool"
    assert tool.request_hash == tool_request_hash("echo", {"value": "a"})
    assert isinstance(tool.result, dict)
    assert EffectResult.model_validate(tool.result) == failed
    assert "redacted_request" not in tool.result


def question(number, args_hash="a"):
    """The kernel's question for the gated call at `tool:1.0`, asked `number`th."""
    request = ApprovalRequest(
        approval_id=f"tool:1.0/ask:{number}",
        scope=RunScope(thread_id="t", run_id="r", path=("tool:1.0",)),
        target_call_id="c",
        tool="echo",
        args={},
        args_hash=args_hash,
    )
    return AskHuman(effect_id=request.approval_id, request=request)


def settle(recorder, ask, result):
    """The ask step settles `ask` as a host does: the decision, then the result."""
    watch = ctx((ask.effect_id,))
    if result.error_kind is None:
        decision = Decision.model_validate(result.value)
        recorder.human_resolved(watch, ask.request, decision)
    recorder.effect_finished(watch, ask, result, Usage())


def test_the_recorder_skips_sub_agents_and_keeps_how_each_ask_settled(tmp_path):
    store = SQLiteRecordingStore(tmp_path / "h.sqlite")
    recorder = Recorder(store)
    agent = RunAgent(effect_id="agent:0.0", agent="helper", task="t")
    done = EffectResult(effect_id="agent:0.0", value="ok")
    recorder.effect_finished(ctx(("agent:0.0",)), agent, done, Usage())
    stale, again = question(0), question(1)
    expired = EffectResult(
        effect_id=stale.effect_id, error_kind="retryable", error="Stale: expired"
    )
    settle(recorder, stale, expired)
    decision = approve(again.request, approved=False, message="not now")
    answered = EffectResult(
        effect_id=again.effect_id, value=decision.model_dump(mode="json")
    )
    settle(recorder, again, answered)
    assert store.run("r") == []
    assert [
        (d.path, d.approval_id, d.decision, d.stale) for d in store.decisions("r")
    ] == [
        (("tool:1.0",), "tool:1.0/ask:0", None, "Stale: expired"),
        (("tool:1.0",), "tool:1.0/ask:1", decision, None),
    ]


@pytest.mark.parametrize("legacy_shown_hash", [False, True])
def test_the_recorded_desk_settles_each_ask_as_the_recorded_run_did(
    tmp_path, legacy_shown_hash
):
    """A stale ask goes stale again with the same error, so the kernel asks a
    gated call again under the next id and a brain sees what it saw (#105)."""
    store = SQLiteRecordingStore(tmp_path / "h.sqlite")
    recorder = Recorder(store)
    stale, again = question(0), question(1)
    expired = EffectResult(
        effect_id=stale.effect_id, error_kind="retryable", error="Stale: expired"
    )
    settle(recorder, stale, expired)
    decision = approve(again.request)
    answered = EffectResult(
        effect_id=again.effect_id, value=decision.model_dump(mode="json")
    )
    settle(recorder, again, answered)
    decisions = store.decisions("r")
    if legacy_shown_hash:
        decisions = [d.model_copy(update={"args_hash": "shown"}) for d in decisions]
    desk = RecordedDesk(decisions)
    assert desk.settle(stale, None, now=0) == expired
    assert desk.settle(again, None, now=0) == answered
    for unknown in (
        question(2),
        question(0, args_hash="b"),
        question(1, args_hash="shown"),
    ):
        with pytest.raises(Diverged) as diverged:
            desk.settle(unknown, None, now=0)
        assert diverged.value.path == ("tool:1.0",)


def test_the_recorder_keeps_each_runs_input_from_its_host(tmp_path):
    store = SQLiteRecordingStore(tmp_path / "h.sqlite")
    recorder = Recorder(store)
    run = RunInfo(thread_id="t", run_id="r1", agent="lead")
    recorder.run_started(run)
    assert store.started("r1") is None
    recorder.run_input(run, "Why?", 0.5)
    recorder.run_input(run, "Why again?", None)  # a later segment: the first is kept
    assert store.started("r1") == RecordedRun(
        thread_id="t", run_id="r1", agent="lead", task="Why?", max_cost_usd=0.5
    )


def test_the_recorder_keeps_who_a_run_acted_for_and_its_own_cap(tmp_path):
    """The whole run context, handle and budget included (#109); the replay
    applies the tighter of the cap and the budget again, as the run did."""
    store = SQLiteRecordingStore(tmp_path / "h.sqlite")
    context = RunContext(
        user_id="u42",
        tenant_id="acme",
        budget_usd=0.2,
        credentials=CredentialsHandle(ref="user:42"),
    )
    run = RunInfo(thread_id="t", run_id="r1", agent="lead", context=context)
    Recorder(store).run_input(run, "Why?", 0.5)
    assert store.started("r1") == RecordedRun(
        thread_id="t",
        run_id="r1",
        agent="lead",
        task="Why?",
        max_cost_usd=0.5,
        context=context,
    )
    assert store.started("r1").context == context


# The replay ports -------------------------------------------------------------


async def test_replay_model_serves_the_last_attempt_and_replays_a_failure(tmp_path):
    store = SQLiteRecordingStore(tmp_path / "h.sqlite")
    recorder = Recorder(store)
    effect = llm()
    for attempt, text in ((1, "first"), (2, "second")):
        answer = response(text)
        recorder.effect_finished(
            ctx(("llm:0",), attempt),
            effect,
            EffectResult(effect_id="llm:0", value=answer.model_dump(mode="json")),
            answer.usage,
        )
    failed = EffectResult(effect_id="llm:1", error_kind="retryable", error="busy")
    recorder.effect_finished(ctx(("llm:1",)), effect, failed, Usage())
    model = ReplayModel(store, "r")
    assert await model.complete(request(effect)) == response("second")
    with pytest.raises(ModelFailure) as failure:
        await model.complete(request(effect, ("llm:1",)))
    assert (failure.value.kind, str(failure.value)) == ("retryable", "busy")


async def test_replay_ports_report_a_changed_or_unrecorded_request(tmp_path):
    store = SQLiteRecordingStore(tmp_path / "h.sqlite")
    recorder = Recorder(store)
    answer = response("hi")
    recorder.effect_finished(
        ctx(("llm:0",)),
        llm(),
        EffectResult(effect_id="llm:0", value=answer.model_dump(mode="json")),
        answer.usage,
    )
    ok = EffectResult(effect_id="tool:0.0", value="a")
    recorder.effect_finished(ctx(("tool:0.0",)), echo(), ok, Usage())
    model, tools = ReplayModel(store, "r"), ReplayTools(store, "r")
    changed = llm(settings={"model": "b"})
    for pending, path in (
        (model.complete(request(changed)), ("llm:0",)),
        (model.complete(request(llm(), ("llm:9",))), ("llm:9",)),
        (model.complete(request(llm(), ("tool:0.0",))), ("tool:0.0",)),  # a tool's
        (tools.run(echo("b").call, tool_ctx()), ("tool:0.0",)),
        (tools.run(echo().call, tool_ctx(("tool:0.1",))), ("tool:0.1",)),
    ):
        with pytest.raises(Diverged) as diverged:
            await pending
        assert diverged.value.path == path
    # Control flow, not an error: no `except Exception` on the way may swallow it.
    assert not issubclass(Diverged, Exception)


async def test_replay_tools_replay_a_recorded_error_as_the_same_error(tmp_path):
    store = SQLiteRecordingStore(tmp_path / "h.sqlite")
    recorder = Recorder(store)
    for kind in ("invalid_args", "retryable", "permanent", "unknown_outcome"):
        path = (f"tool:{kind}",)
        failed = EffectResult(effect_id=path[0], error_kind=kind, error=f"{kind}!")
        recorder.effect_finished(ctx(path), echo(effect_id=path[0]), failed, Usage())
    tools = ReplayTools(store, "r")
    for kind in ("invalid_args", "retryable", "permanent", "unknown_outcome"):
        with pytest.raises(ToolFailure) as failure:
            await tools.run(echo().call, tool_ctx((f"tool:{kind}",)))
        assert (failure.value.kind, str(failure.value)) == (kind, f"{kind}!")
        # A recorded retryable was one the ledger let through: nothing was sent.
        assert failure.value.nothing_sent == (kind == "retryable")


# live_calls -------------------------------------------------------------------


async def test_live_calls_count_calls_reaching_a_live_port_inside_the_replay():
    model = MeteredModel(ScriptedModel({("llm:0",): response("hi")}))
    call = request(llm())
    await model.complete(call)  # an ordinary run: counted nowhere
    with live_calls() as count:
        await model.complete(call)
        await model.complete(call)
    with live_calls() as other:
        pass
    assert (count(), other()) == (2, 0)


async def test_recorded_cache_policy_participates_in_the_model_request_hash(tmp_path):
    answer = response("hello")
    result = EffectResult(effect_id="llm:0", value=answer.model_dump(mode="json"))
    effect = llm()
    hashes = []
    for enabled in (True, False):
        store = SQLiteRecordingStore(tmp_path / f"cache-{enabled}.sqlite")
        recorder = Recorder(
            store, model_cache=lambda settings, enabled=enabled: [["model-a", enabled]]
        )
        recorder.effect_finished(ctx(("llm:0",)), effect, result, answer.usage)
        [recording] = store.run("r")
        hashes.append(recording.request_hash)

        replay = ReplayModel(store, "r")
        assert await replay.complete(request(effect)) == answer
        with pytest.raises(Diverged):
            await replay.complete(request(llm(settings={"cache": not enabled})))

    assert hashes[0] != hashes[1]


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
@pytest.mark.parametrize("recorded_hash", ["original", "shown"])
def test_approval_recording_preserves_both_hash_fields(tmp_stores, recorded_hash):
    store = tmp_stores.recordings
    recorded = RecordedDecision(
        thread_id="t",
        run_id="r",
        path=("tool:1.0",),
        approval_id="tool:1.0/ask:1",
        args_hash=recorded_hash,
        decision=Decision(approved=True, args_hash="shown", approver="Mi"),
    )
    store.decide(recorded)
    store.decide(recorded.model_copy(update={"args_hash": "replacement"}))

    assert store.decisions("r") == [recorded]
