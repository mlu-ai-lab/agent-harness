from concurrent.futures import ThreadPoolExecutor

import pytest

from contract.audit import AuditEvent
from contract.real_data import DestinationPolicy, DestinationRefused, DestinationUse
from contract.settings import HarnessSettings, load_settings
from ports.file_audit import FileAudit


def test_destination_dials_can_be_set_in_toml_and_environment(tmp_path, monkeypatch):
    config = tmp_path / "harness.toml"
    config.write_text(
        'real_data = true\n[destination_allowlist]\nmodel = ["https://model.example.test"]\n'
    )
    monkeypatch.setenv("HARNESS_CONFIG", str(config))
    assert load_settings().real_data
    assert load_settings().destination_allowlist == {
        "model": ("https://model.example.test",)
    }
    monkeypatch.setenv(
        "HARNESS_DESTINATION_ALLOWLIST", '{"trace": ["https://trace.example.test"]}'
    )
    assert load_settings().destination_allowlist == {
        "trace": ("https://trace.example.test",)
    }


def test_destination_checks_are_exact_and_kind_specific(tmp_path):
    audit = FileAudit(tmp_path / "audit.jsonl")
    settings = HarnessSettings(
        real_data=True,
        destination_allowlist={"model": ("https://model.example.test",)},
    )
    policy = DestinationPolicy(settings.destination_allowlist, audit)
    endpoint = "https://model.example.test"
    policy.require(DestinationUse("model", endpoint))
    for use in (
        DestinationUse("trace", endpoint),
        DestinationUse("model", endpoint + ".other.example.test"),
        DestinationUse("model", "https://model.example.test:444"),
    ):
        with pytest.raises(DestinationRefused, match="allowlist"):
            policy.require(use)
    assert [e["destination"] for e in audit.read(audit.path)] == [
        endpoint,
        endpoint + ".other.example.test",
        endpoint + ":444",
    ]


def test_invalid_endpoint_is_refused_without_echoing_sensitive_parts(tmp_path):
    audit = FileAudit(tmp_path / "audit.jsonl")
    policy = DestinationPolicy({}, audit)
    target = (
        "https://fixture-identity@model.example.test/fixture-reader?token=fixture-token"
    )
    with pytest.raises(DestinationRefused) as caught:
        policy.require(DestinationUse("model", target))
    assert "fixture-" not in str(caught.value)
    assert "fixture-" not in audit.path.read_text()


def test_file_audit_appends_whole_lines_from_multiple_writers(tmp_path):
    path = tmp_path / "audit.jsonl"

    def emit(index):
        FileAudit(path).emit(AuditEvent("tool_touched", tool=f"tool_{index}"))

    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(emit, range(40)))
    assert {e["tool"] for e in FileAudit.read(path)} == {
        f"tool_{index}" for index in range(40)
    }


def test_unlisted_postgres_origin_is_refused_before_opening_a_store(
    tmp_path, monkeypatch
):
    from agents.harness import Harness
    from tests.support import ScriptedModel

    monkeypatch.setenv("HARNESS_REAL_DATA", "true")
    monkeypatch.setenv("HARNESS_DESTINATION_ALLOWLIST", "{}")
    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    home = tmp_path / "home"
    audit = FileAudit(tmp_path / "audit.jsonl")
    with pytest.raises(
        DestinationRefused, match=r"postgresql://store.example.test:5432"
    ):
        Harness(
            [],
            model=ScriptedModel({}),
            home=home,
            database="postgresql://synthetic-user:synthetic-password@store.example.test:5432/reader",
            real_data_audit=audit,
            destination_uses=(),
        )
    assert not home.exists()
    assert "synthetic-" not in audit.path.read_text()


def test_postgres_hostaddr_cannot_bypass_a_declared_host(monkeypatch):
    from ports.postgres import postgres_destination

    url = "postgresql://store.example.test:5432/reader"
    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    assert postgres_destination(url) == DestinationUse(
        "storage", "postgresql://store.example.test:5432"
    )
    assert postgres_destination(url + "?hostaddr=192.0.2.1").endpoint == ""
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.1")
    assert postgres_destination(url).endpoint == ""
