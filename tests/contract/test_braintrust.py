"""BT1 (M3, #225): the Braintrust export, against `fake_braintrust` (E1, ADR 0112).

`BraintrustExporter` is a `RecordSink` on the Braintrust SDK (an optional extra),
which finds the fake through BRAINTRUST_APP_URL. A record with its scores is one
experiment row: `input` is the record's input, `output` its answer, `scores`
each score's value by grader name, and `metadata` holds the run and thread ids,
the version stamps and the Langfuse trace URL (ending in the trace id). With
`sample=N` a record is sent when sha256 of its run id is 0 modulo N, so a
re-export makes the same choice; with a name, every record goes to the
experiment of that name (ADR 0117). A failing endpoint is logged, never raised.
"""

import hashlib

import pytest

from contract.evals import Score
from ports.braintrust import BraintrustExporter
from tests.m3 import STAMP, run_record
from tests.support import stub_xfail

pytestmark = stub_xfail("#225")

SCORES = [
    Score(
        value=1.0, passed=True, reason="exact", grader="exact_match", grader_version="1"
    ),
    Score(
        value=0.5, passed=False, reason="half", grader="citations", grader_version="1"
    ),
]


def sampled(run_id, n):
    return int(hashlib.sha256(run_id.encode()).hexdigest(), 16) % n == 0


def test_BT1_a_record_with_scores_is_one_row_of_the_pinned_shape(fake_braintrust):
    record = run_record()
    BraintrustExporter("harness", sample=1).export(record, SCORES)
    [row] = fake_braintrust.wait_rows(1)
    assert row["input"] == record.input
    assert row["output"] == record.answer
    assert row["scores"] == {"exact_match": 1.0, "citations": 0.5}
    metadata = row["metadata"]
    assert (metadata["run_id"], metadata["thread_id"]) == (
        record.run_id,
        record.thread_id,
    )
    assert metadata["stamps"] == [STAMP.model_dump(mode="json")]
    assert metadata["trace_url"].endswith(record.trace_id)
    assert metadata["trace_url"].startswith("http")


def test_BT1_a_record_with_no_trace_has_no_trace_url(fake_braintrust):
    BraintrustExporter("harness").export(run_record(trace_id=None))
    [row] = fake_braintrust.wait_rows(1)
    assert row["metadata"].get("trace_url") is None
    assert row.get("scores") in (None, {})


def test_BT1_one_in_n_sends_only_the_sampled_rows(fake_braintrust):
    exporter = BraintrustExporter("harness", sample=3)
    ids = [f"run-{i}" for i in range(30)]
    for run_id in ids:
        exporter.export(run_record(run_id=run_id), SCORES)
    expected = sorted(r for r in ids if sampled(r, 3))
    assert 0 < len(expected) < 30
    rows = fake_braintrust.wait_rows(len(expected))
    sent = sorted(row["metadata"]["run_id"] for row in rows)
    assert sent == expected


def test_BT1_a_named_run_sends_every_row_to_its_experiment(fake_braintrust):
    exporter = BraintrustExporter("harness", sample="nightly-2026-12-18")
    for i in range(4):
        exporter.export(run_record(run_id=f"run-{i}"), SCORES)
    assert len(fake_braintrust.wait_rows(4)) == 4
    created = [
        b for m, p, b in fake_braintrust.requests if p.startswith("/v1/experiment")
    ]
    assert created and all(b["name"] == "nightly-2026-12-18" for b in created)


def test_BT1_a_failing_endpoint_is_logged_and_never_raises(fake_braintrust, caplog):
    fake_braintrust.failing = True
    exporter = BraintrustExporter("harness")
    exporter.export(run_record(), SCORES)  # no exception
    import time

    deadline = time.monotonic() + 10  # the SDK may flush in its own thread
    while time.monotonic() < deadline and not warned(caplog):
        time.sleep(0.05)
    assert warned(caplog)


def warned(caplog):
    return any(r.levelname in ("WARNING", "ERROR") for r in caplog.records)


@pytest.mark.parametrize("sample", [0, -1])
def test_BT1_a_sample_below_one_is_refused(sample):
    with pytest.raises(ValueError):
        BraintrustExporter("harness", sample=sample)
