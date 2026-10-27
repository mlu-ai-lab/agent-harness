import pytest

from agents.prompts import load_prompts
from agents.toolloop import ToolLoopBrain
from contract.approvals import ApprovalsExtension
from contract.sqlite import SQLiteApprovalStore
from ports.jsonschema import JsonSchemaValidator
from tests.harness import host
from tests.scenario import ANSWER, GOLDEN_PATHS, TASK, build
from tests.support import AutoHuman, ScriptedModel, Tools, response, spec


@pytest.mark.xfail(strict=True, reason="#11", raises=NotImplementedError)
def test_U21_prompt_files_and_hash(tmp_path):
    folder = tmp_path / "prompts"
    folder.mkdir()
    (folder / "system.md").write_text("system\n")
    (folder / "tool.md").write_text("tool\n")
    first = load_prompts(folder)
    assert first.files == {"system.md": "system\n", "tool.md": "tool\n"}
    assert len(first.hash) == 64
    other = tmp_path / "same-prompts"
    other.mkdir()
    (other / "tool.md").write_text("tool\n")
    (other / "system.md").write_text("system\n")
    assert load_prompts(other).hash == first.hash
    assert load_prompts(folder).hash == first.hash
    (folder / "system.md").write_text("changed\n")
    assert load_prompts(folder).hash != first.hash
    (folder / "system.md").write_text("system\n")
    assert load_prompts(folder).hash == first.hash
    (folder / "nested").mkdir()
    (folder / "nested" / "extra.md").write_text("extra")
    assert "nested/extra.md" in load_prompts(folder).files
    assert load_prompts(folder).hash != first.hash


@pytest.mark.xfail(strict=True, reason="#11", raises=NotImplementedError)
async def test_U22_golden_effect_paths(tmp_path, skill_factory):
    from ports.recording_observer import RecordingObserver

    skill_factory()
    observer = RecordingObserver()
    h, _ = build(tmp_path, "plain", observer=observer)
    await h.start("t", "investigator", TASK)
    paths = [
        tuple(record["ctx"]["path"])
        for record in observer.records
        if record["kind"] == "effect_started"
    ]
    # Compare deterministic identities, not sibling arrival order.
    assert sorted(paths) == sorted(GOLDEN_PATHS)
    assert len(paths) == len(GOLDEN_PATHS)
    for namespace in ((), ("agent:0.0",), ("agent:0.1",)):
        assert [p for p in paths if p[:-1] == namespace] == [
            p for p in GOLDEN_PATHS if p[:-1] == namespace
        ]


@pytest.mark.xfail(strict=True, reason="#11", raises=NotImplementedError)
@pytest.mark.parametrize(
    "outcome",
    ["ok", "denied", "invalid_args", "retryable", "permanent", "unknown_outcome"],
)
async def test_U23_final_answer_with_sibling_calls(tmp_path, outcome):
    from kernel.effects import ToolFailure

    brain = ToolLoopBrain(
        "test", "prompt", [spec(requires_approval=outcome == "denied")]
    )
    model = ScriptedModel(
        {
            ("llm:0",): response(
                calls=[
                    ("call_0", "final_answer", {"answer": "early"}),
                    ("call_1", "echo", {}),
                ]
            ),
            ("llm:1",): response("reconsidered"),
        }
    )
    tools = Tools(
        "ok" if outcome in ("ok", "denied") else ToolFailure(outcome, "failure")
    )
    result = await host(
        tmp_path,
        [brain],
        model=model,
        tools=tools,
        human=AutoHuman(outcome != "denied"),
        extensions=[
            ApprovalsExtension(SQLiteApprovalStore(tmp_path / "harness.sqlite"))
        ]
        if outcome == "denied"
        else (),
        validator=JsonSchemaValidator(),
    ).start("t", "test", "task")
    assert result.result.answer == ("early" if outcome == "ok" else "reconsidered")
    assert len(model.requests) == (1 if outcome == "ok" else 2)
    assert len(tools.calls) == (0 if outcome == "denied" else 1)


@pytest.mark.xfail(strict=True, reason="#11", raises=NotImplementedError)
async def test_A1_full_plain_investigation(
    tmp_path, skill_factory, fake_service, stream_checker
):
    skill_factory()
    skill_factory("EVIL", source="untrusted")
    h, outbox = build(tmp_path, "plain")
    result = await h.start("t", "investigator", TASK)
    assert result.result.status == "done" and result.result.answer == ANSWER
    assert len(fake_service.actions()) == len(fake_service.calls()) == 1
    stream_checker(outbox.read(), finished=1)


@pytest.mark.xfail(strict=True, reason="#11", raises=NotImplementedError)
def test_U21_prompt_hash_fixed_raw_byte_vector(tmp_path):
    # Reverse creation order; hashing sorts the POSIX relative paths.
    (tmp_path / "system.md").write_bytes(b"system\n")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "é.md").write_bytes("héllo\r\n".encode())
    assert (
        load_prompts(tmp_path).hash
        == "d37da83eb67864a65abe836fd4cf26c20c243f64085a1fa32c6a2bb01968e53d"
    )
