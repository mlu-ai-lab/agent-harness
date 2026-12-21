import pytest

from contract.memory import scope_key
from kernel.context import RunContext
from ports.harness import HarnessMemory
from runtimes.langgraph import LangGraphStores
from tests.r1 import PRIMARY
from tests.support import backends


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_erase_memory_committed_before_its_tenant_tag(tmp_stores, monkeypatch):
    memory = HarnessMemory(tmp_stores.database)
    tenant = "synthetic-tenant"
    scope = scope_key(RunContext(tenant_id=tenant, memory_scope="tenant"), "lead")

    async def interrupt_tag(*args):
        raise RuntimeError("simulated process interruption")

    with monkeypatch.context() as patch:
        patch.setattr(memory, "_tag", interrupt_tag)
        with pytest.raises(RuntimeError, match="simulated process interruption"):
            await memory.remember(
                scope, PRIMARY.code, idempotency_key="synthetic-write"
            )

    restarted = HarnessMemory(tmp_stores.database)
    assert [item.text for item in await restarted.recall(scope, "")] == [PRIMARY.code]
    binding = LangGraphStores(tmp_stores.database).erase_stores()["memory"]
    assert binding.erase_by_code("another-tenant", PRIMARY.code) == 0
    assert binding.erase_by_code(tenant, PRIMARY.code) == 1
    assert await restarted.recall(scope, "") == []
    assert binding.erase_by_code(tenant, PRIMARY.code) == 1

    # The provider's remembered operation still dedupes a replayed write.
    await restarted.remember(scope, PRIMARY.code, idempotency_key="synthetic-write")
    assert await restarted.recall(scope, "") == []


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_retry_erasure_when_checkpoints_committed_before_session_rows(
    tmp_stores, tmp_path, monkeypatch
):
    from runtimes.langgraph import _Checkpoints
    from tests.r1 import (
        erase_by_code,
        expected_erasure,
        open_erasure_stores,
        seed_erasure_stores,
    )

    database = tmp_stores.database
    forget = _Checkpoints.forget

    def interrupt_after_checkpoints(store, thread_id):
        forget(store, thread_id)
        raise RuntimeError("simulated process interruption")

    with open_erasure_stores(database, tmp_path) as stores:
        expected = seed_erasure_stores(stores)
        with monkeypatch.context() as patch:
            patch.setattr(_Checkpoints, "forget", interrupt_after_checkpoints)
            with pytest.raises(RuntimeError, match="simulated process interruption"):
                erase_by_code(database, stores, PRIMARY.code)
        assert stores["sessions"].read(PRIMARY.code)

    with open_erasure_stores(database, tmp_path) as restarted:
        receipt = erase_by_code(database, restarted, PRIMARY.code)
        expected_erasure(restarted, expected, receipt)
