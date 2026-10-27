"""Checks the test machinery itself without implementing the harness."""

import os
import sqlite3
import subprocess
import sys

import pytest
from pydantic import ValidationError

from kernel.ports import ModelRequest
from tests.support import ROOT, response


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
    assert result.message["content"] == "answer"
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
