"""The compaction block (F4, #162): Harness trims, the extension and the tool-loop
brain's summaries, driven through their public interfaces."""

import pytest

from agents.agentfile import Compaction
from agents.toolloop import ToolLoopBrain
from contract.messages import Msg, TextPart, ToolCallPart, ToolResultPart
from features.compaction import CompactionExtension
from kernel.brain import Pins
from kernel.effects import CallLLM, CallTool, Done, EffectResult, ModelFailure
from kernel.ports import ModelRequest, ModelResult
from ports.harness import harness_trims
from tests.support import final, response, text

# ---- harness_trims


def user(words):
    return Msg(role="user", parts=[TextPart(text=words)])


def read(n, path, **paging):
    return Msg(
        role="assistant",
        parts=[
            ToolCallPart(
                id=f"call_{n}", name="read_file", args={"path": path, **paging}
            )
        ],
    )


def returned(n, words):
    return Msg(
        role="tool",
        parts=[ToolResultPart(call_id=f"call_{n}", parts=[TextPart(text=words)])],
    )


def results(messages):
    return {
        part.call_id: "".join(p.text for p in part.parts if isinstance(p, TextPart))
        for m in messages
        for part in m.parts
        if isinstance(part, ToolResultPart)
    }


def test_an_unknown_trim_is_refused():
    with pytest.raises(ValueError, match="trim_everything"):
        harness_trims(["trim_everything"])


def test_no_trims_give_the_same_messages():
    messages = [user("Fix it."), read(0, "a.py"), returned(0, "x = 1")]
    assert harness_trims([])(messages) == messages


def test_two_pages_of_one_file_are_not_a_superseded_read():
    messages = [
        user("Read a.py."),
        read(0, "a.py", offset=1, limit=100),
        returned(0, "lines 1-100"),
        read(1, "a.py", offset=101, limit=100),
        returned(1, "lines 101-200"),
        read(2, "a.py", offset=101, limit=100),
        returned(2, "lines 101-200 again"),
    ]
    view = results(harness_trims(["deduplicate_file_reads"])(messages))
    assert view["call_0"] == "lines 1-100"  # another page: kept
    assert view["call_1"] != "lines 101-200"  # the same page, read again: cleared
    assert view["call_2"] == "lines 101-200 again"


def test_the_clamp_shortens_a_runaway_reply_but_never_the_users_prompt():
    prompt = "Please keep this. " * 3000
    runaway = "spam " * 10000
    messages = [user(prompt), Msg(role="assistant", parts=[TextPart(text=runaway)])]
    view = harness_trims(["clamp_oversized_messages"])(messages)
    assert view[0] == messages[0]
    assert len(text(view[1])) < len(runaway)
    assert text(view[1]).startswith("spam spam")


def test_a_trim_leaves_no_harness_note_in_the_view():
    messages = [user("Fix it.")]
    for n in range(5):
        messages += [read(n, f"f{n}.py"), returned(n, f"file {n}")]
    view = harness_trims(["clear_tool_results"])(messages)
    assert len(view) == len(messages)  # Harness's "cleared" note isn't a message
    assert [m.role for m in view] == [m.role for m in messages]


# ---- CompactionExtension


def test_trims_need_the_harness_trim_function():
    with pytest.raises(ValueError, match="trim"):
        CompactionExtension(trims=["clear_tool_results"])


def test_the_extension_sends_the_trimmed_view():
    messages = [user("one"), user("two")]
    extension = CompactionExtension(
        trims=["clear_tool_results"], trim=lambda view: view[-1:]
    )
    dumped = [m.model_dump(mode="json") for m in messages]
    assert extension.model_view(dumped) == dumped[-1:]


class Failing:
    async def complete(self, request):
        raise ModelFailure("permanent", "summary model down")


def request(path):
    return ModelRequest(path=path, messages=[user("hi").model_dump(mode="json")])


async def test_a_failed_summary_call_answers_with_no_summary():
    model = CompactionExtension(threshold_tokens=100).wrap_model(Failing())
    result = await model.complete(request(("agent:0.0", "summary:3")))
    reply = Msg.model_validate(ModelResult.model_validate(result).message)
    assert text(reply) == ""
    assert result.usage.cost_usd == 0  # priced, so a cost-capped run goes on


async def test_a_failed_conversation_call_still_fails():
    model = CompactionExtension(threshold_tokens=100).wrap_model(Failing())
    with pytest.raises(ModelFailure):
        await model.complete(request(("llm:3",)))


# ---- ToolLoopBrain summaries

READ_SPEC_TOOLS = []  # the brain needs no specs to plan calls; the kernel checks them
SUMMARY = "SUMMARY: read the modules."


def drive(brain, task, turns, *, summary=SUMMARY, state=None):
    """Run `brain` to its end: the model's turns in order, each tool call
    answered with 4,000 characters, each summary call with `summary` (a
    ModelResult, or text). Returns (final state, every CallLLM, done)."""
    state = state or brain.start(task, Pins())
    turns, calls = iter(turns), []
    for _ in range(200):
        [*effects] = brain.decide(state)
        if isinstance(effects[0], Done):
            return state, calls, effects[0]
        answered = []
        for effect in effects:
            if isinstance(effect, CallLLM):
                calls.append(effect)
                if effect.effect_id.startswith("summary:"):
                    value = summary if isinstance(summary, ModelResult) else None
                    value = value or response(summary)
                else:
                    value = next(turns)
                answered.append(
                    EffectResult(
                        effect_id=effect.effect_id, value=value.model_dump(mode="json")
                    )
                )
            else:
                assert isinstance(effect, CallTool)
                body = f"{effect.call.name} {effect.call.args} " * 200
                answered.append(
                    EffectResult(effect_id=effect.effect_id, value=body[:4000])
                )
        state = brain.fold(state, effects, answered)
    raise AssertionError("the run never ended")


def call(k, name, **args):
    return response(f"Step {k}.", calls=[(f"call_{k}", name, args)])


def reads(paths, answer="done"):
    turns = [
        response(f"Step {k}.", calls=[(f"read_{k}", "read_file", {"path": p})])
        for k, p in enumerate(paths)
    ]
    return [*turns, final(answer)]


def brain(**compaction):
    return ToolLoopBrain(
        "coder", "You fix code.", READ_SPEC_TOOLS, compaction=Compaction(**compaction)
    )


def ids(calls):
    return [c.effect_id for c in calls]


def views(calls):
    return ["\n".join(text(m) for m in c.messages) for c in calls]


def test_threshold_summaries_count_from_zero_and_each_is_followed_by_a_turn():
    _, calls, done = drive(
        brain(threshold_tokens=3000, keep_tokens=1500),
        "Fix it.",
        reads([f"m{k}.py" for k in range(10)]),
    )
    assert done.answer == "done"
    summaries = [i for i in ids(calls) if i.startswith("summary:")]
    assert summaries == [f"summary:{n}" for n in range(len(summaries))]
    assert len(summaries) >= 2
    for before, after in zip(ids(calls), ids(calls)[1:], strict=False):
        assert not (before.startswith("summary:") and after.startswith("summary:"))


def test_a_summary_request_serialises_the_conversation_then_the_newest_message():
    _, calls, _ = drive(
        brain(threshold_tokens=3000, keep_tokens=1500),
        "Fix it.",
        reads([f"m{k}.py" for k in range(6)]),
    )
    first = ids(calls).index("summary:0")
    summary = calls[first]
    assert summary.tools == []
    system, conversation, newest = summary.messages
    assert "ONLY output the structured summary" in text(system)
    assert "<previous-summary>" not in text(system)
    assert text(conversation).startswith("<conversation>\n[User]: Fix it.")
    assert '[Assistant tool calls]: read_file(path="m0.py")' in text(conversation)
    assert "[Tool result]: " in text(conversation)
    after = views(calls)[first + 1]
    assert SUMMARY in after
    assert text(newest) in after  # the newest message, kept verbatim


def test_a_second_summary_builds_on_the_first():
    _, calls, _ = drive(
        brain(threshold_tokens=3000, keep_tokens=1500),
        "Fix it.",
        reads([f"m{k}.py" for k in range(10)]),
    )
    second = calls[ids(calls).index("summary:1")]
    system = text(second.messages[0])
    assert "NEW conversation messages" in system
    assert f"<previous-summary>\n{SUMMARY}" in system


def test_without_a_threshold_or_compact_tool_nothing_is_summarised():
    _, calls, _ = drive(
        brain(keep_tokens=1500), "Fix it.", reads([f"m{k}.py" for k in range(8)])
    )
    assert all(i.startswith("llm:") for i in ids(calls))
    assert all(c.tools for c in calls)


def test_every_user_message_stays_verbatim_and_files_are_tracked_cumulatively():
    coder = brain(threshold_tokens=3000, keep_tokens=1500)
    turns = [
        call(0, "read_file", path="m0.py"),
        call(1, "read_file", path="m1.py"),
        call(2, "edit_file", path="m1.py", old_text="a", new_text="b"),
        *reads([f"n{k}.py" for k in range(6)], answer="first"),
    ]
    previous, _, _ = drive(coder, "First task.", turns)
    assert previous.summary is not None
    state = coder.continue_thread(previous, "Second task.", Pins())
    _, more, done = drive(
        coder, "", reads([f"p{k}.py" for k in range(6)], "second"), state=state
    )
    assert done.answer == "second"
    last = views(more)[-1]
    assert "First task." in last and "Second task." in last
    summary_message = next(
        text(m) for m in more[-1].messages if SUMMARY in text(m) and m["role"] == "user"
    )
    assert "<modified-files>\nm1.py\n</modified-files>" in summary_message
    read_files = summary_message.split("<read-files>\n")[1].split("\n</read-files>")[0]
    assert "m0.py" in read_files.splitlines()  # from the first run's first summary
    assert "m1.py" not in read_files.splitlines()  # modified, so listed there


def test_continue_thread_carries_the_summary_and_restarts_its_count():
    coder = brain(threshold_tokens=3000, keep_tokens=1500)
    previous, _, _ = drive(coder, "First.", reads([f"m{k}.py" for k in range(6)]))
    state = coder.continue_thread(previous, "Second.", Pins())
    assert state.summary == previous.summary
    [effect] = coder.decide(state)
    assert SUMMARY in "\n".join(text(m) for m in effect.messages)
    _, calls, _ = drive(
        coder, "", reads([f"p{k}.py" for k in range(6)], "second"), state=state
    )
    assert "summary:0" in ids(calls)


def test_the_compact_tool_asks_for_a_summary_with_its_focus():
    coder = brain(compact_tool=True)
    turns = [
        response("Reading.", calls=[("call_0", "read_file", {"path": "a.py"})]),
        response(calls=[("call_1", "compact", {"focus": "the failing assert"})]),
        final("done"),
    ]
    _, calls, done = drive(coder, "Fix it.", turns)
    assert done.answer == "done"
    assert ids(calls) == ["llm:0", "llm:1", "summary:0", "llm:2"]
    assert [t.name for t in calls[0].tools if t.name == "compact"] == ["compact"]
    assert "the failing assert" in text(calls[2].messages[0])
    assert SUMMARY in views(calls)[3]


def test_the_compact_tool_keeps_the_last_keep_tokens_verbatim():
    coder = brain(compact_tool=True, keep_tokens=2500)
    turns = reads([f"m{k}.py" for k in range(6)])[:-1]
    turns += [response(calls=[("call_c", "compact", {})]), final("done")]
    _, calls, _ = drive(coder, "Fix it.", turns)
    first = ids(calls).index("summary:0")
    after = views(calls)[first + 1]
    seen = calls[first - 1].messages  # the view of the turn that called compact
    assert text(seen[-1]) in after  # m5.py's result, the newest before compact
    assert text(seen[3]) not in after  # m0.py's result


def test_a_tool_called_compact_clashes_with_the_compact_tool():
    from kernel.effects import ToolSpec

    spec = ToolSpec(name="compact", description="Mine.", input_schema={})
    with pytest.raises(ValueError, match="compact"):
        ToolLoopBrain("coder", "p", [spec], compaction=Compaction(compact_tool=True))


@pytest.mark.parametrize(
    "summary",
    [
        response(""),
        ModelResult(message=response(SUMMARY).message, finish_reason="length"),
    ],
    ids=["empty", "cut-off"],
)
def test_an_empty_or_cut_off_summary_falls_back_to_clearing_old_results(summary):
    _, calls, done = drive(
        brain(threshold_tokens=3000, keep_tokens=1500),
        "Fix it.",
        reads([f"m{k}.py" for k in range(8)]),
        summary=summary,
    )
    assert done.answer == "done"
    first = ids(calls).index("summary:0")
    oldest = text(calls[first - 1].messages[3])  # m0.py's result
    after = views(calls)[first + 1]
    assert oldest not in after and SUMMARY not in after
    assert "Fix it." in after


def test_a_summary_shows_nothing_in_the_ui():
    coder = brain(threshold_tokens=3000)
    shown = coder.show("summary:0", response(SUMMARY).message)
    assert shown.text == "" and shown.calls == []


# ---- Through the Harness


async def test_a_resume_after_the_summary_reuses_it(tmp_path, long_runs):
    """U52's resume case with `publish` in the agent file's tools: U52's own file
    lists only read_file and run_tests, so its publish call is an unknown tool
    and the run never pauses (reported to Mi in the #162 PR)."""
    from pathlib import Path

    from agents.harness import Harness
    from agents.tools import tool
    from kernel.ports import Finished, Paused
    from tests.blocks import requests_at, seen
    from tests.support import ScriptedModel

    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish the fix."""
        return "published"

    run = long_runs.coding
    summaries = {n: f"SUMMARY-{n}: modules read so far." for n in range(12)}
    script = {(f"llm:{k}",): turn for k, turn in enumerate(run.turns[:6])}
    script |= {
        ("llm:6",): response(calls=[("call_6", "publish", {"text": "fix"})]),
        ("llm:7",): final(run.answer),
    }
    script |= {(f"summary:{n}",): response(t) for n, t in summaries.items()}
    run.agent_file = run.agent_file.replace("run_tests]", "run_tests, publish]")
    folder = run.folder(
        tmp_path,
        frontmatter="compaction: {threshold_tokens: 6000, keep_tokens: 2500}\n",
    )

    def harness(model):
        return Harness.from_dir(
            folder,
            model=model,
            tools=[*run.tools, publish],
            home=Path(tmp_path) / "home",
            runtime="langgraph",
        )

    first = ScriptedModel(script)
    paused = await harness(first).run("coder", run.task, thread="t1")
    assert isinstance(paused, Paused)
    summarised = {
        tuple(r.path) for r in first.requests if r.path[0].startswith("summary:")
    }
    assert summarised
    second = ScriptedModel(script)
    [asked] = paused.requests
    done = await harness(second).resume(
        paused, {asked.approval_id: Harness.approve(asked, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.answer == run.answer
    assert not {tuple(r.path) for r in second.requests} & summarised
    last = seen(requests_at(second, ("llm:7",))[0])
    assert any(summary in last for summary in summaries.values())


def test_a_clamped_reply_loses_its_provider_item_id():
    """A provider that resolves an item id to its stored copy would ignore the
    clamped text (OpenAI Responses), so the clamp drops the id, and the view
    keeps it so; an untouched reply keeps its id."""
    from ports.harness import harness_trims

    def reply(text, item):
        raw = {"parts": [{"kind": "text", "id": item}]}
        return Msg(role="assistant", parts=[TextPart(text=text)], provider_raw=raw)

    messages = [
        Msg(role="user", parts=[TextPart(text="Go.")]),
        reply("x" * 50_000, "msg_big"),
        Msg(role="user", parts=[TextPart(text="Again.")]),
        reply("short", "msg_small"),
    ]
    big, small = harness_trims(["clamp_oversized_messages"])(messages)[1::2]
    assert len(text(big)) < 50_000
    assert big.provider_raw["parts"] == [{"kind": "text"}]
    assert small == messages[3]
