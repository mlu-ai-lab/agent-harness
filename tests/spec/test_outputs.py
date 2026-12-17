"""U53 (building blocks, #163): large tool outputs become run files (F5, ADR 0073).

With `outputs: {limit_chars: 1000, head_chars: 200, tail_chars: 100}`, a tool
result over the limit reaches the model as its head, its tail and the run file's
path; the path is `RunFile.path`, which names the effect path (ADR 0077). The
model reads more with `read_output(path, offset, limit)`.
"""

import re

from agents.harness import Harness
from agents.tools import tool
from contract.sqlite import SQLiteRunFiles
from kernel.ids import RunScope
from kernel.ports import Finished, Paused
from tests.blocks import blocks_harness, requests_at, seen
from tests.support import ScriptedModel, final, response, stub_xfail, text

HEAD, MIDDLE, TAIL = "HEAD-MARK " * 10, "MIDDLE-MARK " * 10, " TAIL-MARK" * 10
BIG = HEAD + ("." * 2000) + MIDDLE + ("." * 2000) + TAIL
READER = """---
description: Reads reports
tools: [report, status, publish]
outputs: {limit_chars: 1000, head_chars: 200, tail_chars: 100}
---
You read reports.
"""


@tool
def report() -> str:
    """The full report."""
    return BIG


@tool
def status() -> str:
    """A short status."""
    return "all green"


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a text."""
    return "published"


TOOLS = [report, status, publish]


def path_in(request, effect="tool:0.0"):
    """The run file's path the last tool result shows: it names the effect path."""
    shown = text(request.messages[-1])
    found = re.findall(
        r"[^\s\"'`()\[\],]*" + re.escape(effect) + r"[^\s\"'`()\[\],]*", shown
    )
    assert found, shown
    return found[0]


def read_middle(request):
    offset = BIG.index(MIDDLE)
    args = {"path": path_in(request), "offset": offset, "limit": len(MIDDLE)}
    return response(calls=[("call_1", "read_output", args)])


def script(*, pause=False):
    steps = {
        ("llm:0",): response(calls=[("call_0", "report", {})]),
        ("llm:1",): read_middle,
        ("llm:2",): response(calls=[("call_2", "status", {})]),
    }
    if pause:
        steps[("llm:3",)] = response(calls=[("call_3", "publish", {"text": "done"})])
        steps[("llm:4",)] = final("read")
    else:
        steps[("llm:3",)] = final("read")
    return steps


@stub_xfail("#163")
async def test_U53_a_large_output_reaches_the_model_as_head_tail_and_path(tmp_path):
    model = ScriptedModel(script())
    h = blocks_harness(tmp_path, {"reader": READER}, model, tools=TOOLS)
    done = await h.run("reader", "Read the report.", thread="t1")
    assert isinstance(done, Finished) and done.result.answer == "read"
    shown = text(requests_at(model, ("llm:1",))[0].messages[-1])
    assert HEAD[:50] in shown and TAIL[-50:] in shown
    assert "MIDDLE-MARK" not in shown and len(shown) < len(BIG)
    middle = text(requests_at(model, ("llm:2",))[0].messages[-1])
    assert MIDDLE in middle  # read_output returned the middle
    small = text(requests_at(model, ("llm:3",))[0].messages[-1])
    assert small == "all green"  # under the limit nothing changes
    # The file is the whole output, stored with the run under its effect path.
    path = path_in(requests_at(model, ("llm:1",))[0])
    files = SQLiteRunFiles(h.database)
    assert files.read("t1", done.run_id, path) == BIG.encode()
    report_ = await h.replay(done.run_id)  # the same file and views
    assert report_.first_divergence is None and report_.live_calls == 0


@stub_xfail("#163")
def test_U53_a_run_file_is_stored_once_per_effect_path(tmp_path):
    files = SQLiteRunFiles(tmp_path / "harness.sqlite")
    scope = RunScope(thread_id="t1", run_id="r1", path=("agent:0.1", "tool:2.0"))
    first = files.put(scope, BIG.encode())
    again = files.put(scope, BIG.encode())  # the step re-ran
    assert again == first and first.size == len(BIG.encode())
    assert "tool:2.0" in first.path
    other = files.put(scope.model_copy(update={"path": ("tool:3.0",)}), b"x")
    assert other.path != first.path
    assert files.read("t1", "r1", first.path) == BIG.encode()
    assert files.read("t1", "r1", first.path, offset=10, limit=5) == BIG.encode()[10:15]


@stub_xfail("#163")
async def test_U53_a_resume_sees_the_same_file(tmp_path):
    def build(model):
        return blocks_harness(tmp_path, {"reader": READER}, model, tools=TOOLS)

    first = ScriptedModel(script(pause=True))
    paused = await build(first).run("reader", "Read and publish.", thread="t1")
    assert isinstance(paused, Paused)
    [request] = paused.requests
    second = ScriptedModel(script(pause=True))
    done = await build(second).resume(
        paused, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.answer == "read"
    shown_before = seen(requests_at(first, ("llm:1",))[0])
    shown_after = seen(requests_at(second, ("llm:4",))[0])
    assert shown_before in shown_after  # the same truncated view after the resume
    assert MIDDLE in shown_after


@stub_xfail("#163")
async def test_U53_read_output_refuses_another_runs_file(tmp_path):
    first = ScriptedModel(script())
    h = blocks_harness(tmp_path, {"reader": READER}, first, tools=TOOLS)
    await h.run("reader", "Read the report.", thread="t1")
    stolen = path_in(requests_at(first, ("llm:1",))[0])
    second = ScriptedModel(
        {
            ("llm:0",): response(
                calls=[
                    (
                        "call_0",
                        "read_output",
                        {"path": stolen, "offset": 0, "limit": 50},
                    )
                ]
            ),
            ("llm:1",): final("refused"),
        }
    )
    other = blocks_harness(tmp_path, {"reader": READER}, second, tools=TOOLS)
    done = await other.run("reader", "Read someone else's file.", thread="t2")
    assert isinstance(done, Finished)
    refused = text(requests_at(second, ("llm:1",))[0].messages[-1])
    assert refused.startswith("Error (invalid_args)") and "HEAD-MARK" not in refused
