"""#159: examples/chat, the chat assistant reference agent (B3)."""

import json
import shutil

import pytest

from agents.cli import main
from agents.harness import Harness
from examples.chat.tools import calculate, lookup_note
from kernel.context import RunContext
from kernel.ports import Finished
from tests.blocks import reference_agent, reference_tools
from tests.support import ScriptedModel, final, response, text


@pytest.mark.parametrize(
    ("expression", "result"),
    [
        ("2 + 3 * 4", "14"),
        ("(12.5 + 7) * 2", "39"),
        ("7 / 2", "3.5"),
        ("-3 ** 2", "-9"),
        ("17 // 5 + 17 % 5", "5"),
    ],
)
def test_calculate_does_arithmetic(expression, result):
    assert calculate(expression) == result


@pytest.mark.parametrize(
    ("expression", "error"),
    [
        ("__import__('os').getcwd()", "not arithmetic"),
        ("1 / 0", "division by zero"),
        ("9 ** 9 ** 9", "too large"),
        ("2 +", "error"),
        ("'a' * 3", "not arithmetic"),
    ],
)
def test_calculate_refuses_anything_else(expression, error):
    got = calculate(expression)
    assert got.startswith("error: ") and error in got


def test_lookup_note_finds_notes_by_word():
    assert "Hobart on 3 March" in lookup_note("trip")
    assert "headlamp" in lookup_note("HIKING gift")
    assert lookup_note("piano") == "no note matches 'piano'"


def test_the_agent_file_names_only_its_tools():
    folder = reference_agent("chat")
    assert {t.name for t in reference_tools("chat")} == {"calculate", "lookup_note"}
    assert "tools: [calculate, lookup_note]" in (folder / "agents/chat.md").read_text()


async def test_three_turns_on_one_thread_each_finish(tmp_path):
    turns = [
        ("What is 12 * 7?", "calculate", {"expression": "12 * 7"}, "84."),
        ("When is my trip?", "lookup_note", {"query": "trip"}, "On 3 March."),
        ("Thanks!", None, None, "You're welcome."),
    ]
    answers = []
    for task, name, args, answer in turns:
        script = {("llm:0",): final(answer)}
        if name:
            script = {
                ("llm:0",): response(calls=[("c0", name, args)]),
                ("llm:1",): final(answer, "c1"),
            }
        harness = Harness.from_dir(
            reference_agent("chat") / "agents",
            model=ScriptedModel(script),
            tools=reference_tools("chat"),
            runtime="langgraph",
            home=tmp_path / "home",
        )
        status = await harness.run(
            "chat", task, thread="chat", context=RunContext(user_id="u", tenant_id="t")
        )
        assert isinstance(status, Finished), status
        assert status.result.status == "done", status.result
        answers.append(status.result.answer)
    assert answers == ["84.", "On 3 March.", "You're welcome."]


async def test_personal_data_in_a_note_is_redacted_through_the_agent_file(tmp_path):
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "lookup_note", {"query": "plumber"})]),
            ("llm:1",): final("Call Sam.", "c1"),
        }
    )
    harness = Harness.from_dir(
        reference_agent("chat") / "agents",
        model=model,
        tools=reference_tools("chat"),
        home=tmp_path / "home",
    )
    sam = RunContext(user_id="sam", tenant_id="t")  # memory: {scope: user} needs both
    status = await harness.run(
        "chat", "How do I reach the plumber?", thread="t", context=sam
    )
    assert isinstance(status, Finished)
    shown = text(model.requests[-1].messages[-1])
    assert shown.startswith("Plumber: Sam Lee, mobile ")
    assert "0412 345 678" not in shown and "sam.lee@example.com" not in shown


def test_the_chat_folder_keeps_G6():
    from tests.arch.test_examples import problems

    assert problems(reference_agent("chat")) == []


class Replies:
    """A scripted model that answers each call with its next reply, whatever the
    path: each turn's effect ids restart at llm:0 (ADR 0095)."""

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    async def complete(self, request):
        self.requests.append(request)
        return self.replies.pop(0)


def test_just_run_sends_three_turns_to_one_thread(tmp_path, monkeypatch, capsys):
    """Acceptance 1: the third turn's model view holds the first two turns."""
    shutil.copytree(reference_agent("chat") / "agents", tmp_path / "agents")
    monkeypatch.chdir(tmp_path)
    model = Replies(
        final("Got it: Priya lives in Hobart."),
        response(calls=[("c0", "calculate", {"expression": "3 * 24.50"})]),
        final("73.5 dollars.", "c1"),
        final("Hobart"),
    )
    turns = [
        "My sister Priya lives in Hobart.",
        "Three gifts at 24.50 each: what is the total?",
        "Which city should I ship her gifts to? One word.",
    ]
    outcomes = []
    for turn in turns:
        argv = ["chat", turn, "--thread", "chat-1", "--json"]
        argv += ["--tools", "examples.chat.tools"]
        assert main(argv, model=model) == 0
        outcomes.append(json.loads(capsys.readouterr().out))
    assert [o["answer"] for o in outcomes] == [
        "Got it: Priya lives in Hobart.",
        "73.5 dollars.",
        "Hobart",
    ]
    assert {o["thread_id"] for o in outcomes} == {"chat-1"}
    assert len({o["run_id"] for o in outcomes}) == 3  # a new run per turn
    third = [text(m) for m in model.requests[-1].messages]
    assert third[1:] == [
        turns[0],
        "",  # turn 1's final_answer call
        "Final answer accepted.",
        turns[1],
        "",  # turn 2's calculate call
        "73.5",
        "",  # turn 2's final_answer call
        "Final answer accepted.",
        turns[2],
    ]


async def test_a_preference_said_on_one_thread_is_recalled_on_another(tmp_path):
    """F3 (#164): the chat agent's file turns memory on, scoped to the user."""
    alice = RunContext(user_id="alice", tenant_id="t")
    said = "Alice prefers aisle seats."
    turns = [
        ("thread-1", "I prefer aisle seats.", "remember", {"text": said}),
        ("thread-2", "Book me a seat.", "recall", {"query": "seat"}),
    ]
    seen = []
    for thread, task, name, args in turns:
        model = ScriptedModel(
            {
                ("llm:0",): response(calls=[("c0", name, args)]),
                ("llm:1",): final("Done.", "c1"),
            }
        )
        harness = Harness.from_dir(
            reference_agent("chat") / "agents",
            model=model,
            tools=reference_tools("chat"),
            runtime="langgraph",
            home=tmp_path / "home",
        )
        status = await harness.run("chat", task, thread=thread, context=alice)
        assert isinstance(status, Finished) and status.result.status == "done"
        seen.append(text(model.requests[-1].messages[-1]))
    assert said in seen[1]  # a new thread, the same user


def test_just_run_acts_for_the_shell_user_in_a_local_tenant():
    from agents.cli import shell_context

    context = shell_context()
    assert context.tenant_id == "local"
    assert context.user_id is not None and context.user_id.startswith("shell:")
