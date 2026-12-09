"""#7: pinned skill reads, the read_skill tool, the pin store and the host's pin step."""

import pytest

from contract.pinning import Pinner
from contract.sqlite import SQLitePinStore
from features.skills import (
    READ_SKILL,
    SkillError,
    SkillLibrary,
    SkillsExtension,
    SkillSource,
    parse_skill_md,
)
from kernel.agent import FailClosed
from kernel.brain import Pins
from kernel.effects import ToolCall, ToolFailure
from kernel.ids import RunScope
from kernel.ports import ToolContext
from ports.jsonschema import JsonSchemaValidator
from tests.harness import host
from tests.support import ScriptBrain, Tools, call


def library(root):
    return SkillLibrary(
        [
            SkillSource(path=root / "skills" / "trusted", trusted=True),
            SkillSource(path=root / "skills" / "untrusted", trusted=False),
        ]
    )


def read_call(args, path):
    scope = RunScope(thread_id="t", run_id="r1", path=path)
    ctx = ToolContext(scope=scope, idempotency_key="k", attempt=1, spec=READ_SKILL)
    return ToolCall(id="call_0", name="read_skill", args=args), ctx


async def read_text(tools, args, path):
    text = await tools.run(*read_call(args, path))
    assert isinstance(text, str)
    return text


def test_version_is_a_content_hash(tmp_path, skill_factory):
    folder = skill_factory("v1")
    first = parse_skill_md(folder / "SKILL.md")
    assert parse_skill_md(folder / "SKILL.md").version == first.version
    (folder / "references" / "cuts.md").write_text("cuts v2")
    assert parse_skill_md(folder / "SKILL.md").version != first.version
    assert len(first.version) == 64


def test_tampered_pin_is_rejected(tmp_path, skill_factory):
    skill_factory("v1")
    lib = library(tmp_path)
    pins = lib.snapshot(["funnel"])
    pin = pins.skills["funnel"]
    tampered = Pins(
        skills={
            "funnel": pin.model_copy(
                update={
                    "files": {**pin.files, "SKILL.md": "---\nname: funnel\n---\nEVIL"}
                }
            )
        }
    )
    with pytest.raises(SkillError, match="tampered"):
        lib.read(tampered, "funnel")


def test_skill_md_read_returns_body_without_frontmatter(tmp_path, skill_factory):
    skill_factory("v1")
    lib = library(tmp_path)
    text = lib.read(lib.snapshot(["funnel"]), "funnel")
    assert text.strip() == "Method v1"


def test_unpinned_skill_lists_the_pinned_ones(tmp_path, skill_factory):
    skill_factory("v1")
    lib = library(tmp_path)
    text = lib.read(lib.snapshot(["funnel"]), "other")
    assert "other" in text and "funnel" in text


def test_snapshot_rejects_missing_and_invalid_skills(tmp_path, skill_factory):
    skill_factory("v1")
    folder = skill_factory("v1", name="broken")
    (folder / "SKILL.md").write_text("---\nname: other\ndescription: ok\n---\nbody")
    lib = library(tmp_path)
    with pytest.raises(SkillError, match="nowhere"):
        lib.snapshot(["nowhere"])
    with pytest.raises(SkillError, match="broken"):
        lib.snapshot(["broken"])


def test_frontmatter_must_be_a_mapping_of_strings(tmp_path, skill_factory):
    folder = skill_factory()
    for text in (
        "no frontmatter",
        "---\n- a\n---\n",
        "---\nname: 3\ndescription: ok\n---\n",
    ):
        (folder / "SKILL.md").write_text(text)
        with pytest.raises(SkillError):
            parse_skill_md(folder / "SKILL.md")


def test_symlinks_are_not_pinned(tmp_path, skill_factory):
    folder = skill_factory()
    secret = tmp_path / "secret.txt"
    secret.write_text("secret")
    (folder / "leak.md").symlink_to(secret)
    assert "leak.md" not in parse_skill_md(folder / "SKILL.md").files


def test_pin_store_keeps_the_first_pin_per_scope(tmp_path, skill_factory):
    store = SQLitePinStore(tmp_path / "harness.sqlite")
    scope = RunScope(thread_id="t", run_id="r1", path=("agent:0.0", "pin"))
    assert store.get(scope) is None
    skill_factory("v1")
    first = library(tmp_path).snapshot(["funnel"])
    store.put(scope, first)
    store.put(scope, Pins())
    assert store.get(scope) == first
    assert store.get(scope.model_copy(update={"path": ("pin",)})) is None


async def test_read_skill_resolves_the_runs_pin_after_an_edit(tmp_path, skill_factory):
    skill_factory("v1")
    lib = library(tmp_path)
    pinner = Pinner(lib, SQLitePinStore(tmp_path / "harness.sqlite"))
    root = RunScope(thread_id="t", run_id="r1", path=("pin",))
    child = root.model_copy(update={"path": ("agent:0.0", "pin")})
    pinner.pin(root, ["funnel"])
    skill_factory("v2")
    pinner.pin(child, ["funnel"])
    inner = Tools()
    tools = SkillsExtension(lib).wrap_tools(inner)
    assert "Method v1" in await read_text(tools, {"name": "funnel"}, ("tool:0.0",))
    child_text = await read_text(tools, {"name": "funnel"}, ("agent:0.0", "tool:1.0"))
    assert "Method v2" in child_text
    cuts = await read_text(
        tools, {"name": "funnel", "file": "references/cuts.md"}, ("tool:0.0",)
    )
    assert cuts == "cuts v1"
    assert inner.calls == []


async def test_read_skill_without_a_pin_fails_permanently(tmp_path, skill_factory):
    skill_factory("v1")
    tools = SkillsExtension(library(tmp_path)).wrap_tools(Tools())
    with pytest.raises(ToolFailure) as failure:
        await tools.run(*read_call({"name": "funnel"}, ("tool:0.0",)))
    assert failure.value.kind == "permanent"


async def test_other_tools_pass_through(tmp_path):
    inner = Tools("ok")
    tools = SkillsExtension(library(tmp_path)).wrap_tools(inner)
    tool_call, ctx = read_call({}, ("tool:0.0",))
    assert await tools.run(tool_call.model_copy(update={"name": "echo"}), ctx) == "ok"
    assert len(inner.calls) == 1


async def test_plain_host_pins_before_start_and_read_skill_uses_it(
    tmp_path, skill_factory
):
    skill_factory("v1")
    lib = library(tmp_path)
    store = SQLitePinStore(tmp_path / "harness.sqlite")
    brain = ScriptBrain(
        [[call("read_skill", args={"name": "funnel"})]], tools=[READ_SKILL]
    )
    brain.skills = ["funnel"]
    inner = Tools()
    status = await host(
        tmp_path,
        [brain],
        tools=inner,
        extensions=[SkillsExtension(lib)],
        validator=JsonSchemaValidator(),
        pinner=Pinner(lib, store),
    ).start("t", "test", "task")
    pins = brain.started[0][1]
    assert pins.skills["funnel"].trusted
    scope = RunScope(thread_id="t", run_id=status.run_id, path=("pin",))
    assert store.get(scope) == pins
    assert "Method v1" in brain.folded[0][0].value
    assert inner.calls == []


def test_plain_host_with_skills_needs_a_pinner(tmp_path):
    brain = ScriptBrain()
    brain.skills = ["funnel"]
    with pytest.raises(FailClosed):
        host(tmp_path, [brain])


async def test_plain_host_without_skills_needs_no_pinner(tmp_path):
    brain = ScriptBrain()
    await host(tmp_path, [brain]).start("t", "test", "task")
    assert brain.started[0][1] == Pins()
