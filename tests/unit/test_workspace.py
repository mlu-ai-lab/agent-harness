"""The workspace block (F2, #161, ADR 0104) beyond U50 and X14: the desk's shown
argument, the file tools on a sandbox copy, the copy and the patch."""

import shutil

import pytest

from agents.harness import Harness
from contract.approvals import ApprovalDesk, args_hash
from contract.sandbox import sandbox_name
from contract.sqlite import SQLiteApprovalStore, SQLiteRecordingStore, SQLiteSandboxLog
from features.sandbox import SandboxExtension, _replay, write_entry
from features.workspace import WorkspaceExtension, _Change, patch
from kernel.effects import ApprovalRequest, AskHuman, Decision, ToolFailure
from kernel.ids import RunScope
from kernel.ports import Finished, Paused, ToolContext
from ports.harness import HarnessFileSystem
from tests.blocks import blocks_harness, seen
from tests.support import ROOT, ScriptedModel, final, response

PROJECT = ROOT / "tests" / "contract" / "harness" / "workspace"
SCOPE = RunScope(thread_id="t", run_id="r", path=("llm:3", "tool:3.0"))


def project(tmp_path):
    folder = tmp_path / "project"
    shutil.copytree(PROJECT, folder)
    return folder


def agent(folder, **more):
    lines = "".join(f"{k}: {v}\n" for k, v in more.items())
    return (
        f"---\ndescription: Edits\nsandbox: {{}}\nworkspace: {folder}\n{lines}---\n"
        "You edit.\n"
    )


def build(tmp_path, folder, fake_sandbox, script, **files):
    model = ScriptedModel(script)
    agents = {"coder": agent(folder), **files}
    return blocks_harness(tmp_path, agents, model, sandbox=fake_sandbox), model


async def approved(harness, status):
    while isinstance(status, Paused):
        status = await harness.resume(
            status, {r.approval_id: Harness.approve(r, "Mi") for r in status.requests}
        )
    assert isinstance(status, Finished), status
    return status


# ---- the desk shows an argument read at ask time


class Shows:
    def __init__(self):
        self.shows = {"apply_changes": "patch"}
        self.value = "P1"

    async def shown(self, request):
        return self.value


def ask(tool="apply_changes"):
    request = ApprovalRequest(
        approval_id="tool:3.0/ask:0",
        scope=SCOPE,
        target_call_id="call_0",
        tool=tool,
        args={},
        args_hash=args_hash(tool, {}),
        reason=f"{tool} requires approval",
    )
    return AskHuman(effect_id="ask:0", request=request)


async def test_a_shown_argument_is_hashed_into_the_request():
    desk = ApprovalDesk(None, shows=[Shows()])
    shown = (await desk.show(ask())).request
    assert shown.args == {"patch": "P1"}
    assert shown.args_hash == args_hash("apply_changes", {"patch": "P1"})
    other = (await desk.show(ask("publish"))).request
    assert other.args_hash == args_hash("publish", {})  # nothing shows it


async def test_the_kernel_gets_the_decision_bound_to_the_calls_own_arguments(
    tmp_path,
):
    store = SQLiteApprovalStore(tmp_path / "a.sqlite")
    desk = ApprovalDesk(store, shows=[Shows()])
    effect = await desk.show(ask())
    decision = Decision(
        approved=True, args_hash=effect.request.args_hash, approver="Mi"
    )
    result = await desk.decide(effect, decision.model_dump(), 0)
    assert result.error_kind is None
    assert result.value["args_hash"] == args_hash("apply_changes", {})
    assert store.get(SCOPE) == decision  # recorded as the human gave it


async def test_an_answer_after_the_shown_argument_changed_is_stale():
    shows = Shows()
    desk = ApprovalDesk(None, shows=[shows])
    effect = await desk.show(ask())
    assert await desk.decide(effect, None, 0) is None  # still waiting
    shows.value = "P2"
    decision = Decision(
        approved=True, args_hash=effect.request.args_hash, approver="Mi"
    )
    result = await desk.decide(effect, decision.model_dump(), 0)
    assert result.error_kind == "retryable" and "changed" in str(result.error)


# ---- the file tools on a sandbox copy


async def test_the_sandbox_file_tools_walk_the_named_files(fake_sandbox):
    box = await fake_sandbox.create("box")
    await box.write("/workspace/src/a.py", b"def a():\n    return 1\n")
    await box.write("/workspace/notes.md", b"notes\n")
    files = HarnessFileSystem.in_sandbox(box, ["src/a.py", "notes.md"])
    assert (
        await files.call("list_directory", {"path": "."}) == "notes.md  (6 bytes)\nsrc/"
    )
    assert await files.call("find_files", {"pattern": "**/*.py"}) == "src/a.py"
    found = str(await files.call("search_files", {"pattern": "return"}))
    assert "src/a.py:2:    return 1" in found
    await files.call("write_file", {"path": "src/b.py", "content": "B = 2\n"})
    assert fake_sandbox.files("box")["/workspace/src/b.py"] == b"B = 2\n"
    listed = str(await files.call("find_files", {"pattern": "**/*.py"}))
    assert "src/b.py" in listed
    with pytest.raises(ToolFailure) as refused:
        await files.call("read_file", {"path": "../etc/passwd"})
    assert refused.value.kind == "invalid_args"
    assert "/etc/passwd" not in fake_sandbox.files("box")


# ---- the patch


def test_the_patch_is_a_unified_diff_and_names_binary_bytes():
    text = patch(
        [
            _Change("a.txt", b"one\ntwo\n", b"one\n2"),
            _Change("new.txt", None, b"hi\n"),
            _Change("img.bin", b"\xff\x00", b"\xfe\x00"),
        ]
    )
    assert "--- a/a.txt\n+++ b/a.txt\n" in text
    assert "-two\n+2\n\\ No newline at end of file\n" in text
    assert "--- /dev/null\n+++ b/new.txt\n" in text
    assert "Binary file img.bin: sha256:" in text
    assert patch([]).startswith("No changes")


async def test_a_rebuild_writes_the_logged_files_and_skips_notes(fake_sandbox):
    box = await fake_sandbox.create("box")
    entries = [
        write_entry({"/workspace/a.txt": b"one\n"}),
        {"op": "run", "command": "echo two >> /workspace/a.txt", "timeout_s": 5},
        {"op": "applied", "call": "llm:1/tool:1.0", "files": {"a.txt": None}},
        {"op": "run", "command": "true", "timeout_s": 5, "exit_code": 0},
    ]
    entries[1]["exit_code"] = 0
    assert await _replay(box, entries) == []
    assert fake_sandbox.files("box") == {"/workspace/a.txt": b"one\ntwo\n"}


# ---- the copy and apply_changes through the Harness


async def test_run_command_finds_the_copy_and_git_is_left_out(tmp_path, fake_sandbox):
    folder = project(tmp_path)
    (folder / ".git").mkdir()
    (folder / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    script = {
        ("llm:0",): response(
            calls=[("call_0", "run_command", {"command": "cat /workspace/src/app.py"})]
        ),
        ("llm:1",): final("read"),
    }
    harness, model = build(tmp_path, folder, fake_sandbox, script)
    done = await approved(harness, await harness.run("coder", "Look.", thread="t1"))
    assert "return a - b" in seen(model.requests[1])
    copied = {e["path"] for e in fake_sandbox.written()}
    assert "/workspace/src/app.py" in copied
    assert not any(".git" in p for p in copied)
    assert done.result.answer == "read"


async def test_a_second_apply_holds_only_the_later_changes(tmp_path, fake_sandbox):
    folder = project(tmp_path)
    edit = {"path": "src/app.py", "old_text": "a - b", "new_text": "b - a"}
    script = {
        ("llm:0",): response(calls=[("call_0", "edit_file", edit)]),
        ("llm:1",): response(calls=[("call_0", "apply_changes", {})]),
        ("llm:2",): response(
            calls=[
                (
                    "call_0",
                    "write_file",
                    {"path": "src/new.py", "content": "NEW = 1\n"},
                )
            ]
        ),
        ("llm:3",): response(calls=[("call_0", "apply_changes", {})]),
        ("llm:4",): final("done"),
    }
    harness, model = build(tmp_path, folder, fake_sandbox, script)
    status = await harness.run("coder", "Edit twice.", thread="t1")
    [first] = status.requests
    assert "+    return b - a" in first.args["patch"]
    status = await harness.resume(
        status, {first.approval_id: Harness.approve(first, "Mi")}
    )
    [second] = status.requests
    assert "src/app.py" not in second.args["patch"]  # already applied
    assert "+++ b/src/new.py" in second.args["patch"]
    done = await approved(harness, status)
    assert done.result.answer == "done"
    assert "return b - a" in (folder / "src" / "app.py").read_text()
    assert (folder / "src" / "new.py").read_text() == "NEW = 1\n"
    assert "Error (" not in seen(model.requests[-1])


@pytest.mark.parametrize("stale_first", [False, True])
async def test_replay_serves_a_workspace_approval(tmp_path, fake_sandbox, stale_first):
    folder = project(tmp_path)
    edit = {"path": "src/app.py", "old_text": "a - b", "new_text": "b - a"}
    script = {
        ("llm:0",): response(calls=[("call_0", "edit_file", edit)]),
        ("llm:1",): response(calls=[("call_0", "apply_changes", {})]),
        ("llm:2",): final("done"),
    }
    harness, model = build(tmp_path, folder, fake_sandbox, script)
    paused = await harness.run("coder", "Edit.", thread="t1")
    [request] = paused.requests
    assert "+    return b - a" in request.args["patch"]
    if stale_first:
        wrong = Harness.approve(request, "Mi").model_copy(update={"args_hash": "old"})
        paused = await harness.resume(paused, {request.approval_id: wrong})
        [next_request] = paused.requests
        assert next_request.approval_id != request.approval_id
    done = await approved(harness, paused)
    assert "return b - a" in (folder / "src" / "app.py").read_text()
    shown = [
        effect.arguments
        for effect in harness.record(done.run_id).effects
        if effect.kind == "human"
    ]
    assert request.model_dump(mode="json") in shown
    decisions = SQLiteRecordingStore(harness.database).decisions(done.run_id)
    assert len(decisions) == (2 if stale_first else 1)
    assert all(d.args_hash == args_hash("apply_changes", {}) for d in decisions)

    later = "changed after the run\n"
    (folder / "src" / "app.py").write_text(later)
    sandbox_events = fake_sandbox.events()
    model_calls = len(model.requests)
    report = await harness.replay(done.run_id)
    assert report.first_divergence is None
    assert report.result == done.result
    assert report.live_calls == 0
    assert len(model.requests) == model_calls
    assert fake_sandbox.events() == sandbox_events
    assert (folder / "src" / "app.py").read_text() == later


async def test_a_lost_sandbox_comes_back_with_the_copy_and_the_edits(
    tmp_path, fake_sandbox
):
    folder = project(tmp_path)
    edit = {"path": "src/app.py", "old_text": "a - b", "new_text": "b - a"}
    script = {
        ("llm:0",): response(calls=[("call_0", "edit_file", edit)]),
        ("llm:1",): response(calls=[("call_0", "apply_changes", {})]),
        ("llm:2",): final("done"),
    }
    harness, _ = build(tmp_path, folder, fake_sandbox, script)
    paused = await harness.run("coder", "Edit.", thread="t1")
    fake_sandbox.lose(sandbox_name("t1", paused.run_id))
    done = await approved(harness, paused)  # the patch is read from a rebuilt copy
    assert done.result.answer == "done"
    assert "return b - a" in (folder / "src" / "app.py").read_text()
    assert (folder / "README.md").read_text() == (PROJECT / "README.md").read_text()


def test_a_workspace_needs_a_sandbox(tmp_path):
    folder = project(tmp_path)
    text = f"---\ndescription: Edits\nworkspace: {folder}\n---\nYou edit.\n"
    with pytest.raises(ValueError, match="needs sandbox"):
        blocks_harness(tmp_path, {"coder": text}, ScriptedModel({}))


def test_agents_in_one_run_share_one_workspace(tmp_path, fake_sandbox):
    a, b = project(tmp_path / "a"), project(tmp_path / "b")
    files = {
        "lead": agent(a, delegates="[helper]"),
        "helper": agent(b),
    }
    with pytest.raises(ValueError, match="different workspace"):
        blocks_harness(tmp_path, files, ScriptedModel({}), sandbox=fake_sandbox)


async def test_apply_refuses_changes_other_than_the_approved_ones(
    tmp_path, fake_sandbox
):
    folder = project(tmp_path)
    log = SQLiteSandboxLog(tmp_path / "log.sqlite")
    store = SQLiteApprovalStore(tmp_path / "approvals.sqlite")
    sandbox = SandboxExtension(fake_sandbox, log)
    workspace = WorkspaceExtension(
        folder, sandbox=sandbox, files=HarnessFileSystem.in_sandbox, approvals=store
    )
    box = await sandbox.sandbox(SCOPE)
    await workspace.copy(SCOPE, box)
    await box.write("/workspace/src/app.py", b"changed\n")
    store.put(SCOPE, Decision(approved=True, args_hash="0" * 64, approver="Mi"))
    ctx = ToolContext(
        scope=SCOPE,
        idempotency_key="k",
        attempt=1,
        spec=workspace_spec(),
    )
    with pytest.raises(ToolFailure) as refused:
        await workspace.apply(ctx)
    assert refused.value.kind == "permanent"
    assert (folder / "src" / "app.py").read_text() == (
        PROJECT / "src" / "app.py"
    ).read_text()


def workspace_spec():
    from features.workspace import apply_changes_spec

    return apply_changes_spec()


@pytest.mark.parametrize("tool", ["read_file", "run_command"])
@pytest.mark.parametrize("limit", [5, 6])
async def test_workspace_snapshot_byte_limit(tmp_path, fake_sandbox, tool, limit):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "a.txt").write_bytes(b"abc")
    (folder / "b.bin").write_bytes(b"\x00\xff\x00")
    (folder / ".git").mkdir()
    (folder / ".git" / "ignored").write_bytes(b"ignore me")
    (folder / "link").symlink_to("a.txt")
    config = f"{{folder: {folder}, max_bytes: {limit}}}"
    args = (
        {"path": "a.txt"}
        if tool == "read_file"
        else {"command": "cat /workspace/a.txt"}
    )
    script = {
        ("llm:0",): response(calls=[("call_0", tool, args)]),
        ("llm:1",): final("done"),
    }
    harness, model = build(tmp_path, config, fake_sandbox, script)
    done = await approved(harness, await harness.run("coder", "Read.", thread="t1"))
    log = SQLiteSandboxLog(harness.database).commands("t1", done.run_id)
    if limit == 5:
        assert "Error (permanent)" in seen(model.requests[1])
        assert "max_bytes=5" in seen(model.requests[1])
        assert fake_sandbox.written() == []
        assert fake_sandbox.history() == []
        assert log == []
    else:
        assert "abc" in seen(model.requests[1])
        assert {e["path"] for e in fake_sandbox.written()} == {
            "/workspace/a.txt",
            "/workspace/b.bin",
        }
        assert log[0]["copy"] is True


def test_agents_sharing_a_workspace_must_agree_on_the_snapshot_limit(
    tmp_path, fake_sandbox
):
    folder = project(tmp_path)
    files = {
        "lead": agent(f"{{folder: {folder}, max_bytes: 1024}}", delegates="[helper]"),
        "helper": agent(f"{{folder: {folder}, max_bytes: 2048}}"),
    }
    with pytest.raises(ValueError, match="different workspace: snapshot limits"):
        blocks_harness(tmp_path, files, ScriptedModel({}), sandbox=fake_sandbox)
