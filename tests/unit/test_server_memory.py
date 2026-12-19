"""The authenticated host route deletes only live, user-scoped memory."""

import pytest

from kernel.ids import RunScope
from runtimes.wiring import Backend
from tests.support import ScriptedModel, backends, final

KEEPER = "---\ndescription: Remembers\nmemory: {scope: user}\n---\nKeep notes.\n"
ALICE = "tenant:acme/user:alice"
BOB = "tenant:acme/user:bob"
OTHER_TENANT = "tenant:globex/user:alice"
TENANT = "tenant:acme"


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_delete_memory_uses_the_authenticated_user_and_tenant(api_client):
    api = await api_client(
        {"keeper": KEEPER, "shared": KEEPER.replace("scope: user", "scope: tenant")},
        ScriptedModel({("llm:0",): final("done")}),
    )
    h = api.harness
    key = await h.memory.remember(ALICE, "Alice's note", idempotency_key="alice")
    bob_key = await h.memory.remember(BOB, "Bob's note", idempotency_key="bob")
    other_key = await h.memory.remember(
        OTHER_TENANT, "Another tenant's note", idempotency_key="other"
    )
    tenant_key = await h.memory.remember(
        TENANT, "Shared note", idempotency_key="shared"
    )
    route = f"/agents/keeper/memory/{key}"
    assert (await api.anonymous().delete(route)).status_code == 401

    # Neither the same tenant with another user nor the same user ID in another
    # tenant can change the target, even when they know the memory key.
    for caller in (api.client("bob", "acme"), api.client("alice", "globex")):
        response = await caller.delete(
            route, params={"tenant_id": "acme", "user_id": "alice"}
        )
        assert (response.status_code, response.content) == (204, b"")
    assert [hit.key for hit in await h.memory.recall(ALICE, "")] == [key]

    _, secret = api.keys.create("alice", "acme")
    alice = api.anonymous({"x-api-key": secret})
    thread, run_id, _ = await api.start(alice, "keeper", "Read the notes")
    await api.wait(alice, thread, run_id, "done")
    pins = Backend(h.database, pool=h.pool).pins
    pin_scope = RunScope(thread_id=thread, run_id=run_id, path=("pin",))
    before = pins.get(pin_scope)
    assert before is not None and before.memory is not None
    assert before.memory.memories == {key: "Alice's note"}
    record = h.record(run_id)

    assert (await alice.delete(f"/agents/missing/memory/{key}")).status_code == 404
    assert (
        await alice.delete(f"/agents/shared/memory/{tenant_key}")
    ).status_code == 204
    headers = {"Idempotency-Key": "delete-note"}
    for _ in range(2):
        deleted = await alice.delete(route, headers=headers)
        assert (deleted.status_code, deleted.content) == (204, b"")

    assert await h.memory.recall(ALICE, "") == []
    for scope, remaining in (
        (BOB, bob_key),
        (OTHER_TENANT, other_key),
        (TENANT, tenant_key),
    ):
        assert [hit.key for hit in await h.memory.recall(scope, "")] == [remaining]
    assert pins.get(pin_scope) == before
    assert h.record(run_id) == record
    replayed = await h.replay(run_id)
    assert replayed.first_divergence is None and replayed.live_calls == 0
