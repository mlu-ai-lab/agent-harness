"""R1 seam 2: erasure and audit add-on contracts."""

from dataclasses import asdict

import pytest

from tests.r1 import (
    AUDIT_EVENTS,
    PRIMARY,
    FileAudit,
    LoggingService,
    cloud_audit,
    erase_by_code,
    expected_erasure,
    open_erasure_stores,
    seed_erasure_stores,
    text_of,
)
from tests.support import backends, stub_xfail


@stub_xfail("#465")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_R1_C1_each_registered_store_erases_only_the_target(tmp_path, tmp_stores):
    database = tmp_stores.database
    with open_erasure_stores(database, tmp_path) as stores:
        expected = seed_erasure_stores(stores)
        receipt = erase_by_code(database, stores, PRIMARY.code)
        expected_erasure(stores, expected, receipt)


def assert_audit_contract(sink, read):
    for event in AUDIT_EVENTS:
        sink.emit(event)
    emitted = read()
    assert len(emitted) == len(AUDIT_EVENTS)
    for actual, event in zip(emitted, AUDIT_EVENTS, strict=True):
        assert all(actual.get(key) == value for key, value in asdict(event).items())
    assert PRIMARY.identifier not in text_of(emitted)


@stub_xfail("#462")
def test_R1_C3_file_audit_sink_contract(tmp_path):
    path = tmp_path / "audit.jsonl"
    assert_audit_contract(FileAudit(path), lambda: FileAudit.read(path))


@stub_xfail("#466")
def test_R1_C4_cloud_audit_sink_contract():
    service = LoggingService()
    assert_audit_contract(cloud_audit(service), lambda: service.events)
