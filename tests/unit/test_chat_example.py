"""#159: examples/chat, the chat assistant reference agent (B3)."""

import pytest

from agents.harness import Harness
from examples.chat.tools import calculate, lookup_note
from kernel.context import RunContext
from kernel.ports import Finished
from tests.blocks import reference_agent, reference_tools
from tests.support import ScriptedModel, final, response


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
            "chat", task, thread="chat", context=RunContext(user_id="u")
        )
        assert isinstance(status, Finished), status
        assert status.result.status == "done", status.result
        answers.append(status.result.answer)
    assert answers == ["84.", "On 3 March.", "You're welcome."]


def test_the_chat_folder_keeps_G6():
    from tests.arch.test_examples import problems

    assert problems(reference_agent("chat")) == []
