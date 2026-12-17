"""M1 (building blocks, #164): every memory provider keeps the `MemoryProvider`
promises (F3, ADR 0074): write then read; no duplicate after a replay; tenant
isolation; delete deletes. On the built-in provider (SQLite and Postgres) and
on mem0 (`mem0_local`)."""

import pytest

from tests.support import backends, stub_xfail

ALICE = "tenant:acme/user:alice"
OTHER_TENANT = "tenant:globex/user:alice"


async def keeps_the_promises(provider, *, pinned):
    assert provider.pinned is pinned
    key = await provider.remember(ALICE, "Alice likes green tea", idempotency_key="k1")
    replayed = await provider.remember(
        ALICE, "Alice likes green tea", idempotency_key="k1"
    )
    assert replayed == key  # the same step again writes nothing new
    hits = await provider.recall(ALICE, "green tea")
    assert [(h.key, h.text) for h in hits] == [(key, "Alice likes green tea")]
    other = await provider.remember(
        ALICE, "Alice flies on Fridays", idempotency_key="k2"
    )
    assert other != key
    assert {h.key for h in await provider.recall(ALICE, "Alice", limit=5)} == {
        key,
        other,
    }
    assert len(await provider.recall(ALICE, "Alice", limit=1)) == 1
    assert await provider.recall(OTHER_TENANT, "green tea") == []  # tenants never mix
    await provider.forget(ALICE, key, idempotency_key="k3")
    await provider.forget(ALICE, key, idempotency_key="k3")  # a replay of the delete
    assert [h.key for h in await provider.recall(ALICE, "green tea")] in ([], [other])
    assert key not in {h.key for h in await provider.recall(ALICE, "Alice")}


@pytest.mark.parametrize("tmp_stores", backends("#164", sqlite="#164"), indirect=True)
async def test_M1_built_in_provider(tmp_stores):
    from ports.harness import HarnessMemory

    await keeps_the_promises(HarnessMemory(tmp_stores.database), pinned=True)


@stub_xfail("#164")
async def test_M1_mem0_provider(mem0_local):
    from ports.mem0 import Mem0Memory

    await keeps_the_promises(Mem0Memory(mem0_local), pinned=False)
