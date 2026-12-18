"""RR1 (M3, #225): the run record is a public contract (E1, ADR 0116).

The record round-trips through JSON; its outcome is exactly the ledger's
committed side effects; it carries the version stamps and the answer's
citations; and `RunRecord`'s JSON Schema equals the pinned
`contract/records.schema.json`, so a change to the public contract fails here
until `SCHEMA_VERSION` and the pin move together. T0 wrote the pin from the
section 7 shape (ADR 0117).
"""

import json

from contract.ledger import LedgerExtension
from contract.records import SCHEMA_VERSION, RunRecord
from runtimes.wiring import Backend
from tests.m3 import Q_SOURCES, ROOT, recorded_run
from tests.support import stub_xfail

pytestmark = stub_xfail("#225")

PIN = ROOT / "contract" / "records.schema.json"


async def test_RR1_the_record_round_trips_and_matches_the_pinned_schema(tmp_path):
    h, done = await recorded_run(tmp_path)
    record = h.record(done.run_id)
    assert RunRecord.model_validate_json(record.model_dump_json()) == record
    assert RunRecord.model_validate(json.loads(record.model_dump_json())) == record
    assert record.schema_version == SCHEMA_VERSION
    assert RunRecord.model_json_schema() == json.loads(PIN.read_text())
    import jsonschema

    jsonschema.validate(
        json.loads(record.model_dump_json()), json.loads(PIN.read_text())
    )


async def test_RR1_the_outcome_is_the_ledgers_committed_side_effects(tmp_path):
    h, done = await recorded_run(tmp_path)
    record = h.record(done.run_id)
    ledger = LedgerExtension(Backend(h.database).ledger)
    from kernel.ids import RunScope

    committed = ledger.side_effects(
        RunScope(thread_id="t1", run_id=done.run_id, path=())
    )
    assert sorted((s.path, s.tool, s.status) for s in record.outcome) == sorted(
        ("/".join(s.path), s.tool, s.status) for s in committed
    )
    assert sorted((s.path, s.tool) for s in record.outcome) == [("tool:1.0", "publish")]
    assert {(s.tool, s.status) for s in done.result.side_effects} == {
        (s.tool, s.status) for s in record.outcome
    }


async def test_RR1_stamps_and_citations_are_present(tmp_path):
    h, done = await recorded_run(tmp_path)
    record = h.record(done.run_id)
    assert record.stamps and all(s.prompt_hash and s.agent for s in record.stamps)
    assert [c.ref for c in record.citations] == [f"q:{Q_SOURCES}"]
