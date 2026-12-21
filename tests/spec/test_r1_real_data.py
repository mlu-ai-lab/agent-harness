"""R1 seam 1: exercise real-data protections through the server."""

import pytest

from contract.retention import RetentionStub
from tests.r1 import (
    ALLOWLIST,
    DESTINATIONS,
    OBSERVATIONS,
    PRIMARY,
    RETAINED_STORES,
    SECONDARY,
    DestinationRefused,
    MissingDeclaration,
    Probe,
    ReaderSource,
    assert_coded,
    assert_erasure_audit,
    lookup_model,
    open_destination_server,
    open_identity_server,
    open_masking_server,
    open_retention_server,
    text_of,
)
from tests.support import stub_xfail


@stub_xfail("#462")
async def test_R1_S1_real_data_is_opt_in_and_approved_destinations_work(tmp_path):
    probes = {kind: Probe() for kind in DESTINATIONS}
    async with open_destination_server(tmp_path / "defaults") as app:
        admin = await app.sign_in("admin")
        assert (await app.settings(admin)).real_data is False

    async with open_destination_server(
        tmp_path / "enabled", real_data=True, destinations=ALLOWLIST, probes=probes
    ) as app:
        admin = await app.sign_in("admin")
        assert (await app.settings(admin)).real_data is True
        runner = await app.sign_in("runner-a")
        run = await app.run(runner, task="Exercise the approved destinations")
        assert run.answer == "Run complete"
        for kind, probe in probes.items():
            assert probe.calls, kind


@stub_xfail("#462")
@pytest.mark.parametrize("kind", DESTINATIONS)
async def test_R1_S2_unlisted_destination_is_refused_and_audited(tmp_path, kind):
    probes = {name: Probe() for name in DESTINATIONS}
    blocked = ALLOWLIST[kind]
    approved = {name: url for name, url in ALLOWLIST.items() if name != kind}
    async with open_destination_server(
        tmp_path, real_data=True, destinations=approved, probes=probes
    ) as app:
        with pytest.raises(DestinationRefused) as refused:
            caller = await app.sign_in("runner-a")
            await app.run(caller, task="Exercise the configured destinations")
        assert blocked in str(refused.value)
        assert not probes[kind].calls
        matching = [
            e
            for e in app.audit()
            if e.get("kind") == "destination_refused"
            and e.get("destination") == blocked
        ]
        assert matching


@stub_xfail("#463")
async def test_R1_S3_declared_fields_are_coded_at_every_boundary(tmp_path):
    source = ReaderSource(PRIMARY)
    model = lookup_model()
    async with open_masking_server(tmp_path, source=source, model=model) as app:
        runner = await app.sign_in("runner-a")
        codes = []
        for _ in range(2):
            start = len(model.requests)
            run = await app.run(runner)
            observed = app.observe(run)
            observed["model"] = [r.messages for r in model.requests[start:]]
            assert set(observed) >= set(OBSERVATIONS)
            code = run.answer
            assert code and code != PRIMARY.identifier
            for name in OBSERVATIONS:
                assert_coded(observed[name], code, PRIMARY.identifier)
            assert PRIMARY.note in text_of(observed["model"])
            codes.append(code)
        assert len(source.lookups) == 2
        assert codes[0] == codes[1]


@stub_xfail("#463")
async def test_R1_S4_only_the_owning_source_receives_the_resolved_identifier(
    tmp_path, fake_secret_manager
):
    source = ReaderSource(PRIMARY)
    other = ReaderSource(SECONDARY)
    secrets = fake_secret_manager
    secrets.put("r1/reader-key", "synthetic-r1-key-only-for-tests")
    model = lookup_model(resolve=True)
    async with open_masking_server(
        tmp_path,
        source=source,
        other_source=other,
        model=model,
        secret_store=secrets,
        key_path="r1/reader-key",
    ) as app:
        run = await app.run(await app.sign_in("runner-a"))
        code = run.answer
        assert code and code != PRIMARY.identifier
        assert "r1/reader-key" in secrets.lookups
        assert source.resolutions == [PRIMARY.identifier]
        assert all(value == code for value in other.resolutions)
        assert PRIMARY.identifier not in text_of([r.messages for r in model.requests])


@stub_xfail("#463")
async def test_R1_S5_detector_masks_an_undeclared_email_and_warns(tmp_path):
    email = "synthetic-detector@example.test"
    source = ReaderSource(PRIMARY, extra={"comment": f"Contact {email} about delivery"})
    model = lookup_model()
    async with open_masking_server(tmp_path, source=source, model=model) as app:
        run = await app.run(await app.sign_in("runner-a"))
        observed = app.observe(run)
        observed["model"] = [r.messages for r in model.requests]
        for name in ("model", "step_log", "recordings", "traces"):
            assert "about delivery" in text_of(observed[name]), name
        for name, payload in observed.items():
            assert email not in text_of(payload), name
        warnings = [e for e in app.audit() if e.get("kind") == "detector_warning"]
        assert warnings
        assert email not in text_of(app.audit())


@stub_xfail("#463")
@pytest.mark.parametrize("missing", ["tool", "source"])
async def test_R1_S6_missing_personal_field_declarations_prevent_start(
    tmp_path, missing
):
    source = ReaderSource(PRIMARY)
    model = lookup_model()
    with pytest.raises(MissingDeclaration) as refused:
        async with open_masking_server(
            tmp_path,
            source=source,
            model=model,
            tool_fields=None if missing == "tool" else ("reader_id",),
            source_fields=None if missing == "source" else ("reader_id",),
        ):
            pytest.fail(f"Deployment started with an undeclared {missing}")
    assert missing in str(refused.value).lower()
    assert not source.lookups
    assert not model.requests


@stub_xfail("#464")
@pytest.mark.parametrize("profile", ["mac-mini", "iap"])
async def test_R1_S7_roles_follow_profile_sign_in(tmp_path, fake_oidc, profile):
    async with open_identity_server(tmp_path, profile=profile, oidc=fake_oidc) as app:
        alice = await app.sign_in("runner-a")
        bob = await app.sign_in("runner-b")
        admin = await app.sign_in("admin")
        own = await app.run(alice)
        theirs = await app.run(bob)

        assert (await app.result(alice, own)).status_code == 200
        assert (await app.result(bob, theirs)).status_code == 200
        assert (await app.result(alice, theirs)).status_code in {403, 404}
        assert (await app.result(bob, own)).status_code in {403, 404}
        current = await app.settings(admin)
        changed = dict(current.destinations) | {
            "outbound": "https://changed-outbound.r1.example.test"
        }
        assert changed != current.destinations
        assert (await app.customise(alice, destinations=changed)).status_code == 403
        assert (await app.settings(admin)).destinations == current.destinations

        assert (await app.result(admin, own)).status_code == 200
        assert (await app.result(admin, theirs)).status_code == 200
        assert (await app.customise(admin, destinations=changed)).is_success
        assert (await app.settings(admin)).destinations == changed


@stub_xfail("#464")
async def test_R1_S8_automation_uses_service_identity_without_a_shared_key(
    tmp_path, fake_oidc
):
    async with open_identity_server(tmp_path, profile="iap", oidc=fake_oidc) as app:
        headers = fake_oidc.headers("r1-automation", "r1", claims={"service": True})
        service = app.client(headers=headers)
        run = await app.run(service)
        assert run.answer == "Run complete"
        assert (await app.result(service, run)).status_code == 200


@stub_xfail("#465")
@pytest.mark.parametrize("entry", ["route", "command"])
async def test_R1_S9_admin_erases_one_reader_and_receives_a_receipt(tmp_path, entry):
    async with open_retention_server(
        tmp_path, source=ReaderSource(PRIMARY), model=lookup_model()
    ) as app:
        admin = await app.sign_in("admin")
        run = await app.run(admin)
        code = run.answer
        assert code and code != PRIMARY.identifier
        before = app.observe(run)
        for store in RETAINED_STORES:
            assert_coded(before[store], code, PRIMARY.identifier)

        if entry == "route":
            runner = await app.sign_in("runner-a")
            assert (await app.erase(runner, PRIMARY.identifier)).status_code == 403
            response = await app.erase(admin, PRIMARY.identifier)
            assert response.is_success, response.text
            receipt = response.json()
        else:
            receipt = await app.erase_command(admin, PRIMARY.identifier)
        after = app.observe(run)
        for store in RETAINED_STORES:
            assert receipt["removed"][store] > 0, store
            remaining = text_of(after[store])
            assert code not in remaining, store
            assert PRIMARY.identifier not in remaining, store
            assert PRIMARY.note not in remaining, store
        assert_erasure_audit(app.audit(), code, PRIMARY.identifier)


@stub_xfail("#465")
@pytest.mark.parametrize("window", [None, 7], ids=["default-30-days", "custom-7-days"])
async def test_R1_S10_retention_keeps_full_record_until_the_window_expires(
    tmp_path, fake_clock, window
):
    async with open_retention_server(
        tmp_path, clock=fake_clock, retention_days=window
    ) as app:
        admin = await app.sign_in("admin")
        days = 30 if window is None else window
        assert (await app.settings(admin)).retention_days == days
        run = await app.run(admin)
        record = app.record(run)
        assert record and record.answer == run.answer
        fake_clock.days(days - 1)
        await app.retention()
        assert app.record(run) == record
        assert app.retention_stub(run) is None

        fake_clock.days(2)
        await app.retention()
        assert app.record(run) is None
        stub = app.retention_stub(run)
        assert isinstance(stub, RetentionStub)
        assert (stub.thread_id, stub.run_id) == (run.thread_id, run.run_id)
        assert stub.cost_usd == float(record.usage.cost_usd)


@stub_xfail("#465")
async def test_R1_S11_masked_eval_case_outlives_its_source_run(tmp_path, fake_clock):
    async with open_retention_server(
        tmp_path,
        clock=fake_clock,
        source=ReaderSource(PRIMARY),
        model=lookup_model(),
    ) as app:
        admin = await app.sign_in("admin")
        run = await app.run(admin)
        code = run.answer
        assert code and code != PRIMARY.identifier
        case_id = await app.save_eval_case(admin, run)
        case = app.eval_case(case_id)
        assert_coded(case, code, PRIMARY.identifier)
        fake_clock.days(31)
        await app.retention()
        assert app.record(run) is None
        assert app.retention_stub(run) is not None
        assert app.eval_case(case_id) == case
        assert_coded(app.eval_case(case_id), code, PRIMARY.identifier)
