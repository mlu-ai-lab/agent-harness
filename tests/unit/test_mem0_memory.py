"""F3 (#164): mem0 as the first external provider (ADR 0108). M1 covers the
port's promises; these cover how the adapter keeps them on mem0's API.

Every test here needs the optional mem0 extra (`just mem0`); without it they
skip, and under HARNESS_REQUIRE_MEM0 they fail (tests/conftest.py)."""

ALICE = "tenant:acme/user:alice"
BOB = "tenant:acme/user:bob"


def provider(config):
    from ports.mem0 import Mem0Memory

    return Mem0Memory(config)


def stored(memory, scope):
    """Every memory mem0 holds for `scope`, read through mem0 itself."""
    return memory.memory.get_all(filters={"user_id": scope}, top_k=100)["results"]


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
