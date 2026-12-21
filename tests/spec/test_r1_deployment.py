"""R1 seam 3: one lifecycle contract for both deployment profiles."""

import pytest

from tests.r1 import (
    PRIMARY,
    RETAINED_STORES,
    ReaderSource,
    assert_erasure_audit,
    lookup_model,
    open_profile,
)
from tests.support import stub_xfail


@stub_xfail("#466")
@pytest.mark.parametrize("name", ["mac-mini", "gcp"])
async def test_R1_D1_deployment_lifecycle(tmp_path, fake_oidc, name):
    profile = open_profile(tmp_path, name, oidc=fake_oidc)
    source = ReaderSource(PRIMARY)
    try:
        app = await profile.start(source=source, model=lookup_model())
        assert await profile.running()
        runner = await app.sign_in("runner-a")
        run = await app.run(runner)
        assert (await app.result(runner, run)).is_success
        code = run.answer
        assert source.lookups
        assert code and code != PRIMARY.identifier

        admin = await app.sign_in("admin")
        response = await app.erase(admin, PRIMARY.identifier)
        assert response.is_success, response.text
        receipt = response.json()
        for store in RETAINED_STORES:
            assert receipt["removed"][store] > 0, store
        events = app.audit()
        assert any(e.get("kind") == "run_started" for e in events)
        assert_erasure_audit(events, code, PRIMARY.identifier)
    finally:
        await profile.stop()
    assert not await profile.running()
