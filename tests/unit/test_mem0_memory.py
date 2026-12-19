"""F3 (#164): mem0 as the first external provider (ADR 0142). M1 covers the
port's promises; these cover how the adapter keeps them on mem0's API.

Every test here needs the optional mem0 extra (`just mem0`); without it they
skip, and under HARNESS_REQUIRE_MEM0 they fail (tests/conftest.py)."""

import pytest

ALICE = "tenant:acme/user:alice"
BOB = "tenant:acme/user:bob"


def provider(config):
    from ports.mem0 import Mem0Memory

    return Mem0Memory(config)


def stored(memory, scope):
    """Every memory mem0 holds for `scope`, read through mem0 itself."""
    from ports.mem0 import _hashed

    owner = _hashed(scope)
    return memory.memory.get_all(filters={"user_id": owner}, top_k=100)["results"]


async def test_a_replayed_remember_finds_the_memory_its_key_wrote(mem0_local):
    memory = provider(mem0_local)
    key = await memory.remember(ALICE, "Alice likes green tea", idempotency_key="k1")
    again = await memory.remember(ALICE, "Alice likes green tea", idempotency_key="k1")
    assert again == key
    assert [m["id"] for m in stored(memory, ALICE)] == [key]
    # Another scope's same key is another memory: keys are found per scope.
    assert await memory.remember(BOB, "Bob likes tea", idempotency_key="k1") != key


async def test_mem0_stores_the_text_as_given_with_no_model_call(mem0_local):
    memory = provider(mem0_local)
    await memory.remember(ALICE, "Alice likes green tea", idempotency_key="k1")
    [saved] = stored(memory, ALICE)
    assert saved["memory"] == "Alice likes green tea"  # infer=False: no extraction


async def test_an_empty_query_lists_the_scope(mem0_local):
    memory = provider(mem0_local)
    for n, text in enumerate(["Alice likes green tea", "Alice flies on Fridays"]):
        await memory.remember(ALICE, text, idempotency_key=f"k{n}")
    listed = await memory.recall(ALICE, "", limit=10)
    assert {h.text for h in listed} == {
        "Alice likes green tea",
        "Alice flies on Fridays",
    }
    assert len(await memory.recall(ALICE, "  ", limit=1)) == 1


async def test_forget_never_reaches_another_scope(mem0_local):
    memory = provider(mem0_local)
    key = await memory.remember(ALICE, "Alice likes green tea", idempotency_key="k1")
    await memory.forget(BOB, key, idempotency_key="f1")
    await memory.forget(ALICE, "not-a-memory-id", idempotency_key="f2")
    assert [h.key for h in await memory.recall(ALICE, "green tea")] == [key]


async def test_any_scope_or_key_string_stays_exact(mem0_local):
    """mem0 trims and refuses entity ids with spaces, and reads `*` as a pattern:
    the adapter hashes both, so the port's strings mean what they say."""
    memory = provider(mem0_local)
    spaced, padded = "team a/user b", " team a/user b "
    key = await memory.remember(spaced, "Team A meets on Mondays", idempotency_key="*")
    assert [h.key for h in await memory.recall(spaced, "Mondays")] == [key]
    assert await memory.recall(padded, "Mondays") == []  # never trimmed together
    other = await memory.remember(spaced, "Team A eats at noon", idempotency_key="k2")
    assert other != key  # "*" matched nothing but itself
    assert await memory.recall(spaced, "Mondays", limit=0) == []


async def test_replayed_remember_does_not_restore_forgotten_memory(mem0_local):
    memory = provider(mem0_local)
    text = "Alice likes green tea"
    try:
        key = await memory.remember(ALICE, text, idempotency_key="k1")
        await memory.forget(ALICE, key, idempotency_key="f1")
    finally:
        memory.memory.vector_store.client.close()

    reopened = provider(mem0_local)
    try:
        assert await reopened.remember(ALICE, text, idempotency_key="k1") == key
        assert await reopened.recall(ALICE, "") == []
        assert await reopened.recall(ALICE, "green tea") == []
        assert await reopened.remember(BOB, text, idempotency_key="k1") != key
        new_key = await reopened.remember(ALICE, text, idempotency_key="k2")
        assert [hit.key for hit in await reopened.recall(ALICE, "")] == [new_key]
    finally:
        reopened.memory.vector_store.client.close()


async def test_forget_can_retry_after_interruption_before_delete(
    mem0_local, monkeypatch
):
    memory = provider(mem0_local)
    text = "Alice likes green tea"
    try:
        key = await memory.remember(ALICE, text, idempotency_key="k1")

        def interrupted(_key):
            raise OSError("delete interrupted")

        with monkeypatch.context() as patch:
            patch.setattr(memory.memory, "delete", interrupted)
            with pytest.raises(OSError, match="delete interrupted"):
                await memory.forget(ALICE, key, idempotency_key="f1")

        assert [hit.key for hit in await memory.recall(ALICE, "")] == [key]
        await memory.forget(ALICE, key, idempotency_key="f1")
        assert await memory.remember(ALICE, text, idempotency_key="k1") == key
        assert await memory.recall(ALICE, "") == []
    finally:
        memory.memory.vector_store.client.close()
