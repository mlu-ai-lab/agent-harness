import getpass
import json
from pathlib import Path

from agents.cli import main, resume
from agents.tools import tool
from runtimes.wiring import Backend
from tests.support import ScriptedModel, final, response


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a report."""
    return text


def test_resume_validates_a_batch_and_audits_only_the_applied_answers(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    Path("agents").mkdir()
    Path("agents/lead.md").write_text(
        "---\ndescription: Publisher\ntools: [publish]\n---\nPublish reports.\n"
    )
    model = ScriptedModel(
        {
            ("llm:0",): response(
                calls=[
                    ("c0", "publish", {"text": "one"}),
                    ("c1", "publish", {"text": "two"}),
                ]
            ),
            ("llm:1",): final("done"),
        }
    )
    tools = ["--tools", __name__]
    assert (
        main(["lead", "Publish", "--thread", "thread", "--json", *tools], model=model)
        == 2
    )
    paused = json.loads(capsys.readouterr().out)
    first, second = (request["approval_id"] for request in paused["requests"])
    backend = Backend(Path(".harness/harness.sqlite"))

    def answer(*flags):
        return resume(["thread", *flags, *tools], model=model)

    assert answer("--approve", first, "--approve", "typo") == 64
    assert len(model.requests) == 1
    assert backend.recordings.decisions(paused["run_id"]) == []

    assert (
        answer(
            "--deny",
            first,
            "--reason",
            "private reason one",
            "--deny",
            second,
            "--reason",
            "private reason two",
        )
        == 0
    )
    [line] = backend.audit.lines()
    assert line.who == f"shell:{getpass.getuser()}"
    assert line.thread_id == "thread"
    assert line.run_id == paused["run_id"]
    assert line.action == "just resume"
    assert line.detail == {"answers": [first, second]}
    assert line.outcome == "0"
    assert {
        item.decision.message for item in backend.recordings.decisions(line.run_id)
    } == {"private reason one", "private reason two"}
