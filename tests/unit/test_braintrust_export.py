"""Regression coverage for an upload failure after SDK initialization."""

from ports.braintrust import BraintrustExporter
from tests.m3 import run_record


def test_logs3_failure_is_reported_after_experiment_is_open(fake_braintrust, caplog):
    exporter = BraintrustExporter("harness")
    exporter.export(run_record(run_id="first"))
    assert fake_braintrust.wait_rows(1)

    fake_braintrust.reset()
    fake_braintrust.failing = True
    exporter.export(run_record(run_id="second"))

    assert any(path.startswith("/logs3") for _, path, _ in fake_braintrust.requests)
    assert "Braintrust failed to flush run records" in caplog.text
