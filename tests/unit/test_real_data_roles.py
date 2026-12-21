"""Exercise authorization on the HTTP paths that can change run state."""

import pytest

from runtimes.wiring import Backend
from tests.r1 import open_identity_server
from tests.support import backends


async def test_runner_cannot_start_or_control_another_users_thread(tmp_path, fake_oidc):
    async with open_identity_server(tmp_path, profile="iap", oidc=fake_oidc) as app:
        alice = await app.sign_in("runner-a")
        bob = await app.sign_in("runner-b")
        admin = await app.sign_in("admin")
        thread = (await alice.post("/threads")).json()["thread_id"]
        path = f"/threads/{thread}/runs"

        for caller in (bob, admin):
            assert (
                await caller.post(path, json={"agent": "lead", "task": "test"})
            ).status_code == 404
        run = await app.run(alice)
        assert (
            await bob.post(f"/threads/{run.thread_id}/runs/{run.run_id}/cancel")
        ).status_code == 404
        assert (await bob.post("/retention")).status_code == 403

        other_tenant = app.client(
            headers=fake_oidc.headers(
                "admin", "another-tenant", claims={"groups": ["synthetic-admins"]}
            )
        )
        assert (await app.result(other_tenant, run)).status_code == 404


async def test_unmapped_claims_and_shared_keys_cannot_sign_in(tmp_path, fake_oidc):
    async with open_identity_server(tmp_path, profile="iap", oidc=fake_oidc) as app:
        unmapped = app.client(
            headers=fake_oidc.headers(
                "unmapped", "r1", claims={"service": True, "role": "tenant_admin"}
            )
        )
        wrong_tenant = app.client(
            headers=fake_oidc.headers("r1-automation", "another-tenant")
        )
        shared_key = app.client(headers={"X-API-Key": "synthetic-shared-key"})
        assert (await unmapped.get("/auth/session")).status_code == 403
        assert (await wrong_tenant.get("/auth/session")).status_code == 403
        assert (await shared_key.get("/auth/session")).status_code == 401


async def test_settings_validation_keeps_last_approved_allowlist(tmp_path, fake_oidc):
    async with open_identity_server(tmp_path, profile="iap", oidc=fake_oidc) as app:
        admin = await app.sign_in("admin")
        before = await app.settings(admin)
        refused = await app.customise(
            admin, destinations={"outbound": "https://synthetic.example.test/path"}
        )
        assert refused.status_code == 422
        assert await app.settings(admin) == before


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_original_thread_user_is_visible_only_in_its_tenant(tmp_stores):
    owners = Backend(tmp_stores.database).owners
    assert owners.user_owner("synthetic-thread", tenant_id="tenant-a") is None

    owners.claim("synthetic-thread", tenant_id="tenant-a", user_id="runner-a")
    owners.claim("synthetic-thread", tenant_id="tenant-a", user_id="runner-b")

    assert owners.user_owner("synthetic-thread", tenant_id="tenant-a") == "runner-a"
    assert owners.user_owner("synthetic-thread", tenant_id="tenant-b") is None
