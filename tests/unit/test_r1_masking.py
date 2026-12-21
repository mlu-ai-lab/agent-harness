"""Regressions at the R1 adapter boundaries, using synthetic contacts."""

import pytest

from features.masking import Masking, StandInCodes
from ports.file_audit import FileAudit
from tests.r1 import PRIMARY, ReaderSource, lookup_model, open_masking_server, text_of
from tests.support import final


def test_declared_value_is_masked_in_nested_results_and_repeated_text(tmp_path):
    sink = FileAudit(tmp_path / "audit.jsonl")
    codes = StandInCodes(b"synthetic-masking-test-key")
    masking = Masking(codes, sink)
    code = codes.code_for(PRIMARY.identifier)
    references = set()
    value = [
        {"description": f"Reader {PRIMARY.identifier}", "reader_id": PRIMARY.identifier}
    ]
    assert masking.declared(
        value, frozenset({"reader_id"}), refer=references.add, warn=pytest.fail
    ) == [{"description": f"Reader {code}", "reader_id": code}]
    assert references == {code}


async def test_start_input_and_model_output_are_masked_before_persistence(tmp_path):
    email = "fixture-input@example.test"
    phone = "+1 (202) 555-0100"
    model = lookup_model()
    model.script[("llm:2",)] = final(f"Reply to {email} or {phone}")
    async with open_masking_server(
        tmp_path, source=ReaderSource(PRIMARY), model=model
    ) as app:
        run = await app.run(await app.sign_in("runner-a"), task=f"Contact {email}")
        visible = text_of([run, app.observe(run), [r.messages for r in model.requests]])
        assert email not in visible
        assert phone not in visible
        assert "Reply to reader_" in run.answer


async def test_masked_recording_replays_after_reopening_the_harness(tmp_path):
    reader = ReaderSource(PRIMARY)
    async with open_masking_server(
        tmp_path, source=reader, model=lookup_model(resolve=True)
    ) as app:
        run = await app.run(await app.sign_in("runner-a"))
    model = lookup_model(resolve=True)
    async with open_masking_server(tmp_path, source=reader, model=model) as app:
        replay = await app.api.harness.replay(run.run_id)
        assert replay.first_divergence is None
        assert replay.live_calls == 0
        assert replay.result is not None
        assert replay.result.answer == run.answer
    assert reader.lookups == ["sample"]
    assert reader.resolutions == [PRIMARY.identifier]
    assert not model.requests
