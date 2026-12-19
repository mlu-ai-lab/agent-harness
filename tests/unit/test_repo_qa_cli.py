import asyncio
import json
import os
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest

from agents import cli
from examples.repo_qa import tools
from tests.support import USAGE, ScriptedModel, response, text

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "docs/adr/0009-ledger-and-tool-step.md"
QUESTION = "Do read tools go through the ledger?"
CLAIM = "Read tools bypass the ledger."
READ = ("source", "read_source", {"path": SOURCE, "start": 13, "end": 13})
COMMIT = "2442be8ddad16fe62b8a363d494da4f10601908d"


@pytest.fixture(autouse=True)
def checkout(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    source = repo / SOURCE
    source.parent.mkdir(parents=True)
    source.write_text(
        "\n" * 12
        + "Read tools pass through the ledger untouched.\nWrites use the ledger.\n",
        encoding="utf-8",
        newline="\n",
    )
    env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.org",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.org",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    }

    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=repo, env=env, text=True
        ).strip()

    git("init", "-q", "--object-format=sha1")
    git("add", SOURCE)
    # This fixed snapshot has digits in its SHA that pass the TFN checksum.
    sha = git("commit-tree", git("write-tree"), "-m", "Repo Q&A fixture 43")
    assert sha == COMMIT
    git("update-ref", "HEAD", sha)
    monkeypatch.setattr(tools, "REPO", repo)
    (tmp_path / "examples").symlink_to(ROOT / "examples", target_is_directory=True)
    monkeypatch.chdir(tmp_path)


def sample_model():
    return ScriptedModel(
        {
            ("llm:0",): response(calls=[READ]),
            ("llm:1",): lambda request: answer(json.loads(text(request.messages[-1]))),
        }
    )


def answer(read, *, extra=()):
    citation = {key: read[key] for key in ("commit", "path", "start", "end")}
    return response(
        calls=[
            *extra,
            (
                "answer",
                "final_answer",
                {"claims": [{"text": CLAIM, "citations": [citation]}]},
            ),
        ]
    )


def test_shell_defaults_and_cited_answer(monkeypatch, capsys):
    model = sample_model()

    def provider(name):
        assert name == "openai:gpt-6.2-sol"
        return model

    monkeypatch.setattr(cli, "PydanticAIModel", provider)
    assert cli.main(["repo_qa", QUESTION]) == 0
    claims = json.loads(capsys.readouterr().out)["claims"]
    assert claims[0]["text"] == CLAIM
    citation = claims[0]["citations"][0]
    assert citation["commit"] == COMMIT
    assert {k: citation[k] for k in ("path", "start", "end")} == READ[2]
    assert model.requests[0].settings["max_tokens"] == 4096


@pytest.mark.parametrize(
    "forged", [{"end": 14}, {"commit": "0" * 40}, {"path": "prd.md"}]
)
def test_shell_rejects_citation_outside_evidence(capsys, forged):
    model = sample_model()
    for turn in range(1, 4):
        model.script[(f"llm:{turn}",)] = lambda request: answer(
            {**json.loads(text(request.messages[3])), **forged}
        )
    assert cli.main(["repo_qa", QUESTION, "--json"], model=model) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out)["answer"] is None
    assert "citation" in captured.err


def test_shell_cannot_cite_tool_results_from_same_turn(capsys):
    model = sample_model()
    first_read = {}

    def cite_later_read(request):
        first_read.update(json.loads(text(request.messages[-1])))
        return answer(
            {**first_read, "end": 14},
            extra=[
                (
                    "another_source",
                    "read_source",
                    {"path": SOURCE, "start": 13, "end": 14},
                )
            ],
        )

    def correct_citation(request):
        assert "citation does not match" in text(request.messages[-1])
        return answer(first_read)

    model.script[("llm:1",)] = cite_later_read
    model.script[("llm:2",)] = correct_citation
    assert cli.main(["repo_qa", QUESTION], model=model) == 0
    assert len(model.requests) == 3
    citations = json.loads(capsys.readouterr().out)["claims"][0]["citations"]
    assert citations[0]["end"] == 13


def test_shell_can_correct_a_citation_outside_a_read(capsys):
    model = sample_model()
    first_read = {}

    def wrong_citation(request):
        first_read.update(json.loads(text(request.messages[-1])))
        return answer({**first_read, "end": 14})

    def corrected_citation(request):
        feedback = text(request.messages[-1])
        assert "citation does not match" in feedback
        assert f"{SOURCE}:13-14" in feedback
        return answer(first_read)

    model.script[("llm:1",)] = wrong_citation
    model.script[("llm:2",)] = corrected_citation
    assert cli.main(["repo_qa", QUESTION], model=model) == 0
    citations = json.loads(capsys.readouterr().out)["claims"][0]["citations"]
    assert citations[0]["end"] == 13


def test_shell_stops_model_calls_once_the_question_cap_is_spent(capsys):
    charged = USAGE.model_copy(update={"cost_usd": Decimal("0.50")})
    model = ScriptedModel({("llm:0",): response(calls=[READ], usage=charged)})
    assert cli.main(["repo_qa", QUESTION, "--json"], model=model) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == "cost"
    assert len(model.requests) == 1


def test_shell_rejects_an_uncited_claim(capsys):
    missing = response(
        calls=[
            ("answer", "final_answer", {"claims": [{"text": CLAIM, "citations": []}]}),
        ]
    )
    model = ScriptedModel({(f"llm:{n}",): missing for n in range(3)})
    assert cli.main(["repo_qa", QUESTION, "--json"], model=model) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out)["answer"] is None
    assert "citations" in captured.err


def test_shell_rejects_citations_reused_across_questions(capsys):
    args = ["repo_qa", QUESTION, "--thread", "repo-qa-thread"]
    assert cli.main(args, model=sample_model()) == 0
    citation = json.loads(capsys.readouterr().out)["claims"][0]["citations"][0]
    model = ScriptedModel({(f"llm:{turn}",): answer(citation) for turn in range(3)})
    assert cli.main(args, model=model) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "citation" in captured.err


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
def test_shell_attaches_repeated_images_and_replays(runtime, capsys):
    from contract.messages import ImagePart, Msg

    png = ROOT / "evals/repo_qa/screenshots/ledger.png"
    image = Path("screenshot.png")
    image.write_bytes(png.read_bytes())
    model = sample_model()
    args = ["repo_qa", QUESTION, "--runtime", runtime, "--json", "--image", str(image)]
    assert cli.main([*args, "--image", str(image)], model=model) == 0
    message = Msg.model_validate(model.requests[0].messages[1])
    assert message.parts[0].text == QUESTION
    assert len(message.parts) == 3
    assert all(isinstance(part, ImagePart) for part in message.parts[1:])
    assert message.parts[1] == message.parts[2]
    run_id = json.loads(capsys.readouterr().out)["run_id"]
    image.unlink()

    harness = cli.build(cli.app(args), model)
    try:
        replay = asyncio.run(harness.replay(run_id))
        assert replay.first_divergence is None and replay.result.answer is not None
    finally:
        harness.close()


def test_shell_rejects_invalid_image_before_running(capsys):
    image = Path("invalid.png")
    image.write_text("not a PNG")
    model = sample_model()
    assert cli.main(["repo_qa", QUESTION, "--image", str(image)], model=model) == 64
    assert "PNG" in capsys.readouterr().err
    assert not model.requests
