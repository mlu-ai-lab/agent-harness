"""U51 and U52 (building blocks, #162): compaction (F4, ADR 0072).

Runs use `long_runs`' coding run: twelve tool calls with 8,000-character results
and then an answer. Trims are a pure change to the model view; a summary is a
saved model step whose effect id is `summary:<n>`, counted from 0 per agent,
with no tools (ADR 0077), so a scripted model answers it at `("summary:<n>",)`.
"""

import hashlib
import json
from pathlib import Path

from agents.agentfile import Compaction
from agents.harness import Harness
from agents.toolloop import ToolLoopBrain, ToolLoopState
from agents.tools import tool
from contract.messages import Msg
from kernel.effects import ModelFailure
from kernel.ports import Finished, Paused
from tests.blocks import requests_at, seen
from tests.support import ScriptedModel, final, response, stub_xfail, text

GOLDEN = Path(__file__).with_name("golden") / "u51_views.json"
TRIMS = ["clear_tool_results", "deduplicate_file_reads", "clamp_oversized_messages"]
SUMMARIES = {
    n: f"SUMMARY-{n}: modules read so far, tests still failing." for n in range(12)
}


def coding(long_runs, root, frontmatter, model, **options):
    run = long_runs.coding
    return Harness.from_dir(
        run.folder(root, frontmatter=frontmatter),
        model=model,
        tools=options.pop("tools", run.tools),
        home=Path(root) / "home",
        **options,
    )


def views(model):
    return [request.messages for request in model.requests]


def pinned_views(model):
    """Each request's path, message count and the sha256 of its canonical JSON."""
    return [
        {
            "path": list(r.path),
            "messages": len(r.messages),
            "sha256": hashlib.sha256(
                json.dumps(r.messages, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
        }
        for r in model.requests
    ]


def oldest_result(long_runs):
    """The first tool result's text, as the tool returned it."""
    read_file = long_runs.coding.tools[0]
    return read_file("src/module_0.py")


@stub_xfail("#162")
async def test_U51_trims_change_the_model_view_not_the_transcript(tmp_path, long_runs):
    from ports.harness import harness_trims

    plain_model = ScriptedModel(long_runs.coding.script())
    plain = coding(long_runs, tmp_path / "plain", "", plain_model)
    await plain.run("coder", long_runs.coding.task, thread="t1")
    trimmed_model = ScriptedModel(long_runs.coding.script())
    frontmatter = f"compaction: {{trims: [{', '.join(TRIMS)}]}}\n"
    h = coding(long_runs, tmp_path / "trimmed", frontmatter, trimmed_model)
    status = await h.run("coder", long_runs.coding.task, thread="t1")
    assert (
        isinstance(status, Finished) and status.result.answer == long_runs.coding.answer
    )
    trim = harness_trims(TRIMS)
    # Each view is the trims applied to the untrimmed view of the same transcript.
    for untrimmed, sent in zip(views(plain_model), views(trimmed_model), strict=True):
        expected = trim([Msg.model_validate(m) for m in untrimmed])
        assert [m.model_dump(mode="json") for m in expected] == sent
    last = seen(trimmed_model.requests[-1])
    assert oldest_result(long_runs) not in last  # the oldest result was trimmed
    assert long_runs.coding.task in last
    newest = text(plain_model.requests[-1].messages[-1])
    assert newest in last  # the newest result is still verbatim
    report = await h.replay(status.run_id)
    assert report.first_divergence is None and report.live_calls == 0


async def test_U51_an_agent_without_compaction_sends_the_views_it_sent_before(
    tmp_path, long_runs
):
    """Pinned from the tool loop before compaction existed (T0, #155)."""
    model = ScriptedModel(long_runs.coding.script())
    h = coding(long_runs, tmp_path, "", model)
    await h.run("coder", long_runs.coding.task, thread="t1")
    assert pinned_views(model) == json.loads(GOLDEN.read_text())


def threshold(keep=2500):
    return f"compaction: {{threshold_tokens: 6000, keep_tokens: {keep}}}\n"


@stub_xfail("#162")
async def test_U52_a_threshold_summary_keeps_instructions_and_recent_turns(
    tmp_path, long_runs
):
    model = ScriptedModel(long_runs.coding.script(SUMMARIES))
    h = coding(long_runs, tmp_path, threshold(), model)
    status = await h.run("coder", long_runs.coding.task, thread="t1")
    assert (
        isinstance(status, Finished) and status.result.answer == long_runs.coding.answer
    )
    paths = [tuple(r.path) for r in model.requests]
    summaries = [p for p in paths if p[0].startswith("summary:")]
    assert summaries[:2] == [("summary:0",), ("summary:1",)]  # 96k chars pass 6k tokens
    assert all(not r.tools for r in model.requests if r.path[0].startswith("summary:"))
    first = paths.index(("summary:0",))
    after = seen(model.requests[first + 1])  # the next model view
    assert SUMMARIES[0] in after
    assert long_runs.coding.task in after  # every user instruction, verbatim
    kept = text(model.requests[first].messages[-1])
    assert kept in after  # the last keep_tokens, verbatim
    assert oldest_result(long_runs) not in after
    # The second summary is built on the first.
    assert SUMMARIES[0] in seen(requests_at(model, ("summary:1",))[0])
    report = await h.replay(status.run_id)  # summaries served from the recording
    assert report.first_divergence is None and report.live_calls == 0
    assert report.result.answer == long_runs.coding.answer


@stub_xfail("#162")
async def test_U52_the_compact_tool_asks_for_one_summary(tmp_path, long_runs):
    run = long_runs.coding
    script = {
        ("llm:0",): run.turns[0],
        ("llm:1",): response(calls=[("call_1", "compact", {})]),
        ("summary:0",): response(SUMMARIES[0]),
        ("llm:2",): final(run.answer),
    }
    model = ScriptedModel(script)
    h = coding(long_runs, tmp_path, "compaction: {compact_tool: true}\n", model)
    status = await h.run("coder", run.task, thread="t1")
    assert isinstance(status, Finished) and status.result.answer == run.answer
    assert [tuple(r.path) for r in model.requests] == [
        ("llm:0",),
        ("llm:1",),
        ("summary:0",),
        ("llm:2",),
    ]
    assert SUMMARIES[0] in seen(requests_at(model, ("llm:2",))[0])


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish the fix."""
    return "published"


@stub_xfail("#162")
async def test_U52_a_resume_after_the_summary_reuses_it(tmp_path, long_runs):
    run = long_runs.coding
    script = {(f"llm:{k}",): turn for k, turn in enumerate(run.turns[:6])}
    script |= {
        ("llm:6",): response(calls=[("call_6", "publish", {"text": "fix"})]),
        ("llm:7",): final(run.answer),
    }
    script |= {(f"summary:{n}",): response(text) for n, text in SUMMARIES.items()}
    frontmatter = threshold()
    tools = [*run.tools, publish]
    first_model = ScriptedModel(script)
    paused = await coding(
        long_runs, tmp_path, frontmatter, first_model, tools=tools, runtime="langgraph"
    ).run("coder", run.task, thread="t1")
    assert isinstance(paused, Paused)
    summarised = {
        tuple(r.path) for r in first_model.requests if r.path[0].startswith("summary:")
    }
    assert summarised
    second_model = ScriptedModel(script)
    resumed = coding(
        long_runs, tmp_path, frontmatter, second_model, tools=tools, runtime="langgraph"
    )
    [request] = paused.requests
    done = await resumed.resume(
        paused, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.answer == run.answer
    again = {tuple(r.path) for r in second_model.requests}
    assert not again & summarised  # the saved summaries were reused
    last = seen(requests_at(second_model, ("llm:7",))[0])
    assert any(summary in last for summary in SUMMARIES.values())


@stub_xfail("#162")
async def test_U52_a_failing_summary_falls_back_to_clearing_old_results(
    tmp_path, long_runs
):
    script = long_runs.coding.script()
    script |= {
        (f"summary:{n}",): ModelFailure("permanent", "summary model down")
        for n in range(12)
    }
    model = ScriptedModel(script)
    h = coding(long_runs, tmp_path, threshold(), model)
    status = await h.run("coder", long_runs.coding.task, thread="t1")
    assert isinstance(status, Finished)
    assert (status.result.status, status.result.answer) == (
        "done",
        long_runs.coding.answer,
    )
    assert requests_at(model, ("summary:0",))  # it tried
    last = seen(model.requests[-1])
    assert oldest_result(long_runs) not in last  # cleared instead
    assert "SUMMARY-" not in last


@stub_xfail("#162")
def test_U52_tool_loop_state_v2_upgrades_to_v3():
    brain = ToolLoopBrain(
        "coder", "Fix.", [], compaction=Compaction(threshold_tokens=6000)
    )
    assert brain.State is ToolLoopState and ToolLoopState().v == 3
    v2 = ToolLoopState(v=2, prompt="Fix.").model_dump(mode="json") | {"v": 2}
    v2.pop("summary", None)
    upgraded = brain.upgrades[2](v2)
    state = ToolLoopState.model_validate(upgraded)
    assert state.v == 3 and state.prompt == "Fix." and state.messages == []
