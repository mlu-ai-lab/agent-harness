"""Large outputs (F5, #163): RunFiles on both backends, harness_limits, and
LargeOutputsExtension's wrapper and read tool, below the U53 journey."""

import json

import pytest

from agents.harness import Harness
from agents.tools import tool
from contract.sqlite import SQLiteRunFiles
from features.outputs import READ_OUTPUT, LargeOutputsExtension
from kernel.effects import ToolCall, ToolFailure, ToolSpec
from kernel.ids import RunScope, idempotency_key
from kernel.ports import ToolContext
from ports.harness import harness_limits
from ports.postgres import PostgresRunFiles
from tests.support import postgres_schema

SCOPE = RunScope(thread_id="t1", run_id="r1", path=("agent:0.1", "tool:2.0"))


@pytest.fixture(params=["sqlite", "postgres"])
def files(request, tmp_path):
    if request.param == "sqlite":
        yield SQLiteRunFiles(tmp_path / "harness.sqlite")
        return
    with postgres_schema() as url:
        yield PostgresRunFiles(url)


# ---- RunFiles


def test_a_run_file_is_named_by_its_effect_path(files):
    saved = files.put(SCOPE, b"0123456789")
    assert saved.path == "outputs/agent:0.1/tool:2.0" and saved.size == 10


def test_put_again_keeps_one_file_and_a_rerun_overwrites_it(files):
    files.put(SCOPE, b"first try")
    again = files.put(SCOPE, b"the step ran again")  # its result is the one shown
    assert again.size == len(b"the step ran again")
    assert files.read("t1", "r1", again.path) == b"the step ran again"


def test_read_takes_a_byte_offset_and_limit(files):
    saved = files.put(SCOPE, b"0123456789")
    assert files.read("t1", "r1", saved.path, offset=3) == b"3456789"
    assert files.read("t1", "r1", saved.path, offset=3, limit=4) == b"3456"
    assert files.read("t1", "r1", saved.path, offset=20, limit=4) == b""


def test_a_file_is_read_only_within_its_run(files):
    saved = files.put(SCOPE, b"secret")
    for thread, run in (("t1", "r2"), ("t2", "r1")):
        with pytest.raises(FileNotFoundError):
            files.read(thread, run, saved.path)
    with pytest.raises(FileNotFoundError):
        files.read("t1", "r1", "outputs/tool:9.9")


def test_read_refuses_a_negative_offset_or_limit(files):
    saved = files.put(SCOPE, b"0123456789")
    with pytest.raises(ValueError):
        files.read("t1", "r1", saved.path, offset=-1)
    with pytest.raises(ValueError):
        files.read("t1", "r1", saved.path, limit=-1)


# ---- harness_limits


def test_limits_cut_only_over_the_limit():
    cut = harness_limits(limit_chars=10, head_chars=3, tail_chars=2)
    assert cut("x" * 10) is None  # at the limit nothing changes
    assert cut("abcdefghijk") == ("abc", "jk")


def test_limits_with_no_tail_give_an_empty_tail():
    cut = harness_limits(limit_chars=5, head_chars=2, tail_chars=0)
    assert cut("abcdefg") == ("ab", "")


@pytest.mark.parametrize(
    "numbers",
    [
        {"limit_chars": 0, "head_chars": 1, "tail_chars": 1},
        {"limit_chars": 10, "head_chars": -1, "tail_chars": 1},
        {"limit_chars": 10, "head_chars": 6, "tail_chars": 5},  # nothing left out
    ],
)
def test_limits_refuse_numbers_that_cut_nothing(numbers):
    with pytest.raises(ValueError):
        harness_limits(**numbers)


# ---- LargeOutputsExtension


class Fixed:
    """A ToolPort answering every call with `value`; counts its calls."""

    def __init__(self, value):
        self.value, self.calls = value, []

    async def run(self, call, ctx):
        self.calls.append(call.name)
        return self.value


def ctx_at(scope, name="report"):
    spec = (
        READ_OUTPUT
        if name == READ_OUTPUT.name
        else ToolSpec(name=name, description="", input_schema={"type": "object"})
    )
    return ToolContext(
        scope=scope, idempotency_key=idempotency_key(scope), attempt=1, spec=spec
    )


def extension(tmp_path, **numbers):
    numbers = {"limit_chars": 100, "head_chars": 20, "tail_chars": 10} | numbers
    files = SQLiteRunFiles(tmp_path / "harness.sqlite")
    return LargeOutputsExtension(files, **numbers), files


BIG = "H" * 20 + "m" * 200 + "T" * 10


async def test_an_output_under_the_limit_passes_unchanged(tmp_path):
    ext, _ = extension(tmp_path)
    tools = ext.wrap_tools(Fixed({"rows": [1, 2]}))
    value = await tools.run(ToolCall(id="c", name="report", args={}), ctx_at(SCOPE))
    assert value == {"rows": [1, 2]}


async def test_an_output_over_the_limit_shows_head_tail_and_path(tmp_path):
    ext, files = extension(tmp_path)
    tools = ext.wrap_tools(Fixed(BIG))
    shown = await tools.run(ToolCall(id="c", name="report", args={}), ctx_at(SCOPE))
    assert shown.startswith("H" * 20 + "\n") and shown.endswith("\n" + "T" * 10)
    assert "m" * 5 not in shown
    assert "`outputs/agent:0.1/tool:2.0`" in shown
    assert "offset 20" in shown  # where the part not shown starts
    assert files.read("t1", "r1", "outputs/agent:0.1/tool:2.0") == BIG.encode()


async def test_a_json_output_is_saved_as_the_json_the_model_would_see(tmp_path):
    ext, files = extension(tmp_path)
    rows = {"rows": [[i, "ü" * 5] for i in range(30)]}
    tools = ext.wrap_tools(Fixed(rows))
    shown = await tools.run(ToolCall(id="c", name="query", args={}), ctx_at(SCOPE))
    saved = files.read("t1", "r1", "outputs/agent:0.1/tool:2.0").decode()
    assert saved == json.dumps(rows, ensure_ascii=False)
    assert shown.startswith(saved[:20])


async def test_read_output_reads_characters_of_its_own_runs_file(tmp_path):
    ext, _ = extension(tmp_path)
    inner = Fixed("ü" * 50 + "x" * 100)  # two bytes a character, then one
    tools = ext.wrap_tools(inner)
    await tools.run(ToolCall(id="c", name="report", args={}), ctx_at(SCOPE))
    read = ToolCall(
        id="r",
        name="read_output",
        args={"path": "outputs/agent:0.1/tool:2.0", "offset": 48, "limit": 4},
    )
    later = SCOPE.model_copy(update={"path": ("tool:3.0",)})
    assert await tools.run(read, ctx_at(later, "read_output")) == "üüxx"
    assert inner.calls == ["report"]  # read_output never reaches the tools


async def test_read_output_never_returns_more_than_the_limit(tmp_path):
    ext, _ = extension(tmp_path)
    tools = ext.wrap_tools(Fixed(BIG))
    await tools.run(ToolCall(id="c", name="report", args={}), ctx_at(SCOPE))
    read = ToolCall(
        id="r", name="read_output", args={"path": "outputs/agent:0.1/tool:2.0"}
    )
    value = await tools.run(read, ctx_at(SCOPE, "read_output"))
    assert value == BIG[:100]


async def test_read_output_refuses_another_runs_file(tmp_path):
    ext, _ = extension(tmp_path)
    tools = ext.wrap_tools(Fixed(BIG))
    await tools.run(ToolCall(id="c", name="report", args={}), ctx_at(SCOPE))
    other = SCOPE.model_copy(update={"run_id": "r2"})
    read = ToolCall(
        id="r", name="read_output", args={"path": "outputs/agent:0.1/tool:2.0"}
    )
    with pytest.raises(ToolFailure) as refused:
        await tools.run(read, ctx_at(other, "read_output"))
    assert refused.value.kind == "invalid_args" and "H" not in str(refused.value)


def test_the_extension_takes_another_cut(tmp_path):
    files = SQLiteRunFiles(tmp_path / "harness.sqlite")
    ext = LargeOutputsExtension(
        files, limit_chars=5, head_chars=1, tail_chars=1, cut=lambda text: None
    )
    assert ext.cut("a long text") is None


# ---- through agent files


@tool
def report() -> str:
    """A long report."""
    return BIG


READER = """---
description: Reads reports
tools: [report]
outputs: {limit_chars: 100, head_chars: 20, tail_chars: 10}
---
You read reports.
"""


def harness_over(tmp_path, text, model=None):
    folder = tmp_path / "agents"
    folder.mkdir(exist_ok=True)
    (folder / "reader.md").write_text(text)
    from tests.support import ScriptedModel

    return Harness.from_dir(
        folder, model=model or ScriptedModel({}), tools=[report], home=tmp_path / "h"
    )


def test_an_agent_file_with_outputs_gets_read_output_and_the_extension(tmp_path):
    h = harness_over(tmp_path, READER)
    shown = h.explain()["agents"]["reader"]
    assert [t["name"] for t in shown["tools"]] == ["report", "read_output"]
    [added] = [e for e in shown["extensions"] if e["type"] == "LargeOutputsExtension"]
    assert added == {
        "type": "LargeOutputsExtension",
        "provides": ["outputs"],
        "added_by": "harness",
    }


def test_an_agent_file_without_outputs_gets_neither(tmp_path):
    h = harness_over(tmp_path, READER.replace("outputs:", "#"))
    shown = h.explain()["agents"]["reader"]
    assert [t["name"] for t in shown["tools"]] == ["report"]
    assert "LargeOutputsExtension" not in {e["type"] for e in shown["extensions"]}
