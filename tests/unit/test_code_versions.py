import asyncio
import json
from contextlib import closing

import pytest

from agents.cli import fork, resume
from agents.harness import Harness
from contract.sqlite import connect
from runtimes.wiring import Backend
from tests.spec.test_resume_command import LEAD as GATED
from tests.spec.test_resume_command import publish
from tests.spec.test_resume_command import script as gated_script
from tests.support import ScriptedModel
from tests.unit.test_inspector_cli import LEAD, look, script


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_sqlite_fork_tags_the_new_run_and_reuses_saved_work(
    tmp_path, monkeypatch, capsys, runtime
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HARNESS_DATABASE", raising=False)
    monkeypatch.setenv("HARNESS_CODE_VERSION", "v1")
    folder = tmp_path / "agents"
    folder.mkdir()
    (folder / "lead.md").write_text(LEAD)
    harness = Harness.from_dir(
        folder, model=ScriptedModel(script()), tools=[look], runtime=runtime
    )
    try:
        source = await harness.run("lead", "Look", thread="source")
        stores = Backend(harness.database)
    finally:
        harness.close()
    monkeypatch.setenv("HARNESS_CODE_VERSION", "v2")
    model = ScriptedModel({("llm:1",): script()[("llm:1",)]})
    assert (
        fork(
            [
                "source",
                "--from",
                "1",
                "--json",
                "--tools",
                "tests.unit.test_inspector_cli",
            ],
            model=model,
        )
        == 0
    )
    made = json.loads(capsys.readouterr().out)
    assert stores.requests.get("source", source.run_id).code_version == "v1"
    assert stores.requests.get(made["thread_id"], made["run_id"]).code_version == "v2"
    assert len(model.requests) == 1


@pytest.mark.parametrize("old_version", [None, "v1"])
def test_sqlite_resume_refuses_a_different_code_version_before_writes(
    tmp_path, monkeypatch, capsys, old_version
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HARNESS_CODE_VERSION", raising=False)
    if old_version is not None:
        monkeypatch.setenv("HARNESS_CODE_VERSION", old_version)
    folder = tmp_path / "agents"
    folder.mkdir()
    (folder / "lead.md").write_text(GATED)
    harness = Harness.from_dir(
        folder,
        model=ScriptedModel(gated_script()),
        tools=[publish],
        runtime="langgraph",
    )
    try:
        paused = asyncio.run(harness.run("lead", "Publish", thread="source"))
        database = harness.database
    finally:
        harness.close()
    [request] = paused.requests
    with closing(connect(database)) as db:
        before = db.execute("SELECT * FROM thread_fences").fetchall()

    monkeypatch.setenv("HARNESS_CODE_VERSION", "v2")
    assert (
        resume(
            [
                "source",
                "--approve",
                request.approval_id,
                "--tools",
                "tests.spec.test_resume_command",
            ],
            model=ScriptedModel({}),
        )
        == 1
    )
    assert "just fork source --from 1" in capsys.readouterr().err
    with closing(connect(database)) as db:
        assert db.execute("SELECT * FROM thread_fences").fetchall() == before
        assert db.execute("SELECT * FROM langgraph_answers").fetchall() == []
