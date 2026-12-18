"""U80 (M3, #225): the run record and its export (E1, ADR 0116).

`tests.m3.recorded_run` runs the E1 scenario on LangGraph: the lead delegates to
a helper, both call `sql`, the lead's `publish` pauses for approval and a fresh
Harness approves it, and the answer cites a query. `Harness.record` lists the
answer's citations from its markers and the run's `sql` results (ADR 0117).
"""

import json
import re

from contract.records import SCHEMA_VERSION
from kernel.ids import RunScope, idempotency_key
from tests.m3 import (
    AT,
    Q_SOURCES,
    RECORD_ANSWER,
    RECORD_FILES,
    RECORD_TASK,
    ListSink,
    record_tools,
    recorded_run,
)
from tests.support import PRICE, stub_xfail

pytestmark = stub_xfail("#225")


async def test_U80_the_record_holds_what_the_run_did(tmp_path):
    h, done = await recorded_run(tmp_path)
    record = h.record(done.run_id)
    assert record.schema_version == SCHEMA_VERSION
    assert (record.thread_id, record.run_id) == ("t1", done.run_id)
    assert (record.user_id, record.tenant_id) == ("alice", "acme")
    assert record.trace_id is not None and re.fullmatch(
        r"[0-9a-f]{32}", record.trace_id
    )
    assert record.input == RECORD_TASK
    assert record.answer == RECORD_ANSWER
    assert record.status == "done"
    [citation] = record.citations
    assert (citation.ref, citation.tables, citation.at) == (
        f"q:{Q_SOURCES}",
        ["traffic"],
        AT,
    )
    kinds = {e.path: e.kind for e in record.effects}
    assert kinds["llm:0"] == "llm" and kinds["llm:2"] == "llm"
    assert kinds["tool:0.1"] == "tool:sql"
    assert kinds["agent:0.0"] == "agent:helper"
    assert kinds["agent:0.0/tool:0.0"] == "tool:sql"  # the sub-agent's effects too
    assert kinds["tool:1.0"] == "tool:publish"
    publish = next(e for e in record.effects if e.path == "tool:1.0")
    assert publish.arguments == {"text": "newsletter down"}
    assert publish.result == "published" and publish.attempts == 1
    calls = [e for e in record.effects if e.kind == "llm"]
    assert calls and all(e.cost_usd == PRICE for e in calls)
    assert record.usage.cost_usd == PRICE * len(calls)
    [side] = record.outcome
    key = idempotency_key(
        RunScope(thread_id="t1", run_id=done.run_id, path=("tool:1.0",))
    )
    assert (side.path, side.tool, side.status, side.idempotency_key) == (
        "tool:1.0",
        "publish",
        "done",
        key,
    )
    assert {s.agent for s in record.stamps} == {"lead", "helper"}


async def test_U80_redaction_keeps_sentinels_out_of_the_record_and_the_sinks(
    tmp_path, secret_sentinels
):
    files = {
        name: text.replace("---\n", "---\nguardrails: {redact: true}\n", 1)
        if name == "lead"
        else text
        for name, text in RECORD_FILES.items()
    }
    leaky = json.dumps(
        {
            "query_id": Q_SOURCES,
            "tables": ["traffic"],
            "at": AT,
            "columns": ["note"],
            "rows": [[secret_sentinels.text()]],
            "row_count": 1,
            "truncated": False,
        }
    )
    sink = ListSink()
    h, done = await recorded_run(
        tmp_path, files=files, sinks=[sink], tools=record_tools(leaky)
    )
    record = h.record(done.run_id)
    assert secret_sentinels.leaks(record=record.model_dump(mode="json")) == {}
    [(exported, _)] = sink.records
    assert secret_sentinels.leaks(sink=exported.model_dump(mode="json")) == {}


async def test_U80_each_sink_gets_each_finished_run_once_across_a_resume(tmp_path):
    first, second = ListSink(), ListSink()
    h, done = await recorded_run(tmp_path, sinks=[first, second])
    for sink in (first, second):
        assert [r.run_id for r, _ in sink.records] == [done.run_id]  # not the pause
        assert sink.records[0][0] == h.record(done.run_id)


async def test_U80_a_sink_that_raises_changes_nothing(tmp_path, caplog):
    quiet, calm = await recorded_run(tmp_path / "quiet", sinks=[ListSink()])
    kept = ListSink()
    loud, done = await recorded_run(
        tmp_path / "loud", sinks=[ListSink(fail=True), kept]
    )
    a, b = quiet.record(calm.run_id), loud.record(done.run_id)
    assert (a.answer, a.status, a.usage) == (b.answer, b.status, b.usage)
    assert [e.kind for e in a.effects] == [e.kind for e in b.effects]
    assert [r.run_id for r, _ in kept.records] == [
        done.run_id
    ]  # the next sink still ran
    assert any("sink" in r.getMessage().lower() for r in caplog.records)
