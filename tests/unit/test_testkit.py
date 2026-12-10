"""Checks the test machinery itself without implementing the harness."""

import os
import sqlite3
import subprocess
import sys

import pytest
from pydantic import ValidationError

from kernel.ports import ModelRequest
from tests.support import ROOT, response, text


def test_service_dedupes_and_log_survives_process(tmp_path, fake_service, exec_log):
    assert fake_service.commit("same", "spring_promo") == "paused spring_promo"
    fake_service.commit("same", "spring_promo")
    assert fake_service.calls() == ["same", "same"]
    assert fake_service.actions() == [("same", "spring_promo")]
    exec_log.append("parent")
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from tests.support import ExecutionLog; from pathlib import Path; import sys; "
                'ExecutionLog(Path(sys.argv[1])).append("child")'
            ),
            str(exec_log.path),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr
    assert exec_log.counts() == {"parent": 1, "child": 1}


async def test_scripted_model_keys_by_effect_path_and_asserts_view(scripted_model):
    def answer(request):
        assert request.messages == [{"role": "user", "content": "hello"}]
        return response("answer")

    model = scripted_model({("llm:0",): answer})
    result = await model.complete(
        ModelRequest(path=("llm:0",), messages=[{"role": "user", "content": "hello"}])
    )
    assert text(result.message) == "answer"
    with pytest.raises(KeyError):
        await model.complete(ModelRequest(path=("llm:1",), messages=[]))


def test_store_file_is_fresh_and_wal(tmp_stores):
    with sqlite3.connect(tmp_stores.database) as db:
        assert db.execute("pragma journal_mode").fetchone()[0] == "wal"
        assert (
            db.execute("select name from sqlite_master where type='table'").fetchall()
            == []
        )


@pytest.mark.crash
def test_hard_kill_and_sink_write_survive(tmp_path):
    target = tmp_path / "emitted.jsonl"
    script = """
from tests.support import CrashSink, ExecutionLog
from kernel.ids import RunScope
import sys
class Sink:
    def emit(self,scope,key,event):
        ExecutionLog(sys.argv[1]).append('written')
CrashSink(Sink()).emit(RunScope(thread_id='t',run_id='r',path=('tool:0.0',)), 'key', {})
raise AssertionError('kill did not happen')
"""
    process = subprocess.run(
        [sys.executable, "-c", script, str(target)],
        cwd=ROOT,
        env={**os.environ, "CRASH_AT": "after_emit:/tool:0.0"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 9, process.stderr
    assert target.read_text() == "written\n"


def test_stream_checker_rejects_incomplete_or_invalid_stream(stream_checker):
    with pytest.raises(AssertionError):
        stream_checker([], finished=0)
    valid = [
        {"type": "RUN_STARTED", "threadId": "t", "runId": "r.0"},
        {
            "type": "RUN_FINISHED",
            "threadId": "t",
            "runId": "r.0",
            "outcome": {"type": "success"},
        },
    ]
    stream_checker(valid, finished=1)
    with pytest.raises(AssertionError):
        stream_checker(valid + valid, finished=2)
    with pytest.raises(ValidationError):
        stream_checker([{"type": "INVALID"}], finished=0)


@pytest.mark.parametrize(
    "source,expected",
    [
        ("client.invoke({}); client.stream({})", 0),
        ("from unrelated import Graph\ngraph=Graph().compile()\ngraph.invoke({})", 0),
        (
            "from langgraph.graph import StateGraph as SG\nbuilder=SG(dict)\ngraph=builder.compile()\ncopy=graph\ncopy.invoke({})",
            1,
        ),
        (
            "from langgraph.func import entrypoint\n@entrypoint()\ndef workflow(x): return x\nworkflow.astream({})",
            1,
        ),
        (
            "from langgraph.graph.state import CompiledStateGraph\ndef run(graph: CompiledStateGraph): graph.ainvoke({})",
            1,
        ),
        (
            "import langgraph.graph\ngraph=langgraph.graph.StateGraph(dict).compile()\ngraph.stream({})",
            1,
        ),
        (
            "from langgraph.graph import StateGraph\ndef build():\n return StateGraph(dict).compile()\ngraph=build()\ngraph.invoke({})",
            1,
        ),
    ],
)
def test_langgraph_execution_detection_excludes_unrelated_clients(source, expected):
    from tests.arch.test_boundaries import langgraph_execution_calls

    assert len(langgraph_execution_calls(source)) == expected


def test_host_helper_has_no_implicit_future_ticket_dependencies(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from tests import harness
    from tests.support import ScriptBrain

    made = []

    def make(brain, *, max_steps, extensions):
        made.append((max_steps, extensions))
        return SimpleNamespace(brain=brain)

    captured = {}

    def plain(registry, **options):
        captured.update(options)
        captured["registry"] = registry
        return captured

    monkeypatch.setattr(harness, "make_agent", make)
    monkeypatch.setattr(harness, "PlainHost", plain)
    result = harness.host(tmp_path, [ScriptBrain()])
    assert made == [(50, ())]
    assert result["validator"] is result["attempts"] is result["pinner"] is None
    assert set(result["registry"].agents) == {"test"}
    assert result["registry"].run_step_budget == 500


def test_tmp_stores_constructs_only_requested_stores(tmp_stores, monkeypatch):
    from contract import sqlite

    requested = []
    for field, class_name in [
        ("ledger", "SQLiteLedgerStore"),
        ("approvals", "SQLiteApprovalStore"),
        ("pins", "SQLitePinStore"),
        ("attempts", "SQLiteAttemptStore"),
        ("events", "SQLiteOutboxStore"),
    ]:

        def construct(path, field=field):
            requested.append((field, path))
            return path

        monkeypatch.setattr(sqlite, class_name, construct)
    assert requested == []
    assert tmp_stores.checkpoints == tmp_stores.database
    for field in ("ledger", "approvals", "pins", "attempts", "events"):
        assert getattr(tmp_stores, field) == tmp_stores.database
    assert requested == [
        (field, tmp_stores.database)
        for field in ("ledger", "approvals", "pins", "attempts", "events")
    ]


def test_langgraph_detection_keeps_local_bindings_separate():
    from tests.arch.test_boundaries import langgraph_execution_calls

    source = """
from langgraph.graph import StateGraph
graph = StateGraph(dict).compile()
def unrelated(graph):
    graph.invoke({})
def durable():
    graph.invoke({})
"""
    calls = langgraph_execution_calls(source)
    assert len(calls) == 1 and calls[0].lineno == 7
