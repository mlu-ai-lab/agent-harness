"""U50 (building blocks, #161): the workspace (F2, ADR 0071).

The agent file's `workspace:` folder is copied into the run's sandbox at run
start. The file tools keep Harness `FileSystem`'s names (`read_file`,
`write_file`, `edit_file`, `list_directory`, `search_files`, `find_files`) and
paths relative to the workspace; they change only the copy. `apply_changes`
(irreversible, needs approval) writes the copy's changes to the real folder once.
"""

import shutil
from pathlib import Path

from agents.harness import Harness
from contract.sandbox import sandbox_name
from kernel.ports import Finished, Paused
from tests.blocks import blocks_harness, seen
from tests.support import ScriptedModel, final, response, stub_xfail

PROJECT = Path(__file__).parents[1] / "contract" / "harness" / "workspace"
CODER = """---
description: Edits a project
sandbox: {{}}
workspace: {folder}
---
You edit the project, then apply your changes.
"""
ORIGINAL = (PROJECT / "src" / "app.py").read_text()
EDITED = ORIGINAL.replace("return a - b", "return b - a")


def project(tmp_path):
    folder = tmp_path / "project"
    shutil.copytree(PROJECT, folder)
    (tmp_path / "outside.txt").write_text("not yours")
    return folder


def edit_then_apply():
    return {
        ("llm:0",): response(calls=[("call_0", "read_file", {"path": "src/app.py"})]),
        ("llm:1",): response(
            calls=[
                (
                    "call_0",
                    "edit_file",
                    {
                        "path": "src/app.py",
                        "old_text": "return a - b",
                        "new_text": "return b - a",
                    },
                )
            ]
        ),
        ("llm:2",): response(
            calls=[("call_0", "read_file", {"path": "../outside.txt"})]
        ),
        ("llm:3",): response(calls=[("call_0", "apply_changes", {})]),
        ("llm:4",): final("applied"),
    }


def build(tmp_path, folder, fake_sandbox, model):
    return blocks_harness(
        tmp_path, {"coder": CODER.format(folder=folder)}, model, sandbox=fake_sandbox
    )


def copy_of(fake_sandbox, name):
    """The workspace copy's files in the sandbox, by path relative to the copy."""
    files = fake_sandbox.files(name)
    root = next(
        path[: -len("src/app.py")] for path in files if path.endswith("src/app.py")
    )
    return {
        path[len(root) :]: data for path, data in files.items() if path.startswith(root)
    }


@stub_xfail("#161")
async def test_U50_edits_change_the_copy_and_an_approved_patch_changes_the_real_files(
    tmp_path, fake_sandbox
):
    folder = project(tmp_path)
    model = ScriptedModel(edit_then_apply())
    paused = await build(tmp_path, folder, fake_sandbox, model).run(
        "coder", "Swap sub's operands.", thread="t1"
    )
    assert isinstance(paused, Paused)
    name = sandbox_name("t1", paused.run_id)
    copy = copy_of(fake_sandbox, name)
    # The whole folder was copied in at run start; the edit changed only the copy.
    real = {
        str(p.relative_to(folder)): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file()
    }
    assert set(real) <= set(copy)
    assert copy["src/app.py"] == EDITED.encode()
    assert (folder / "src" / "app.py").read_text() == ORIGINAL
    assert ORIGINAL in seen(model.requests[1])  # read_file read the copy
    refused = seen(model.requests[3])
    assert "Error (" in refused and "not yours" not in refused  # outside the copy
    [request] = paused.requests
    assert request.tool == "apply_changes"
    shown = request.reason + repr(request.args)
    assert "-    return a - b" in shown and "+    return b - a" in shown  # the patch
    done = await build(tmp_path, folder, fake_sandbox, model).resume(
        paused, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.answer == "applied"
    assert (folder / "src" / "app.py").read_text() == EDITED
    unchanged = {p: d for p, d in real.items() if p != "src/app.py"}
    assert {p: (folder / p).read_bytes() for p in unchanged} == unchanged
    assert (tmp_path / "outside.txt").read_text() == "not yours"


@stub_xfail("#161")
async def test_U50_a_denial_leaves_the_real_files_unchanged(tmp_path, fake_sandbox):
    folder = project(tmp_path)
    model = ScriptedModel(edit_then_apply())
    h = build(tmp_path, folder, fake_sandbox, model)
    paused = await h.run("coder", "Swap sub's operands.", thread="t1")
    [request] = paused.requests
    done = await h.resume(
        paused, {request.approval_id: Harness.approve(request, "Mi", approved=False)}
    )
    assert isinstance(done, Finished) and done.result.status == "done"
    assert (folder / "src" / "app.py").read_text() == ORIGINAL


@stub_xfail("#161")
async def test_U50_a_patch_that_changed_after_approval_is_asked_again(
    tmp_path, fake_sandbox
):
    folder = project(tmp_path)
    model = ScriptedModel(edit_then_apply())
    h = build(tmp_path, folder, fake_sandbox, model)
    paused = await h.run("coder", "Swap sub's operands.", thread="t1")
    [first] = paused.requests
    # While paused, the copy changes: the approved patch is no longer the patch.
    box = await fake_sandbox.attach(sandbox_name("t1", paused.run_id))
    files = fake_sandbox.files(box.name)
    target = next(path for path in files if path.endswith("src/app.py"))
    await box.write(target, (EDITED + "\n# later\n").encode())
    again = await h.resume(paused, {first.approval_id: Harness.approve(first, "Mi")})
    assert isinstance(again, Paused)
    [second] = again.requests
    assert second.args_hash != first.args_hash
    assert (folder / "src" / "app.py").read_text() == ORIGINAL
    done = await h.resume(again, {second.approval_id: Harness.approve(second, "Mi")})
    assert isinstance(done, Finished)
    assert (folder / "src" / "app.py").read_text() == EDITED + "\n# later\n"


@stub_xfail("#161")
async def test_U50_a_real_file_changed_since_the_copy_fails_the_apply(
    tmp_path, fake_sandbox
):
    folder = project(tmp_path)
    model = ScriptedModel(edit_then_apply())
    h = build(tmp_path, folder, fake_sandbox, model)
    paused = await h.run("coder", "Swap sub's operands.", thread="t1")
    [request] = paused.requests
    (folder / "src" / "app.py").write_text(ORIGINAL + "# someone else\n")
    done = await h.resume(paused, {request.approval_id: Harness.approve(request, "Mi")})
    assert isinstance(done, Finished) and done.result.status == "done"
    failed = seen(model.requests[-1])
    assert "Error (permanent)" in failed and "src/app.py" in failed
    assert (folder / "src" / "app.py").read_text() == ORIGINAL + "# someone else\n"
