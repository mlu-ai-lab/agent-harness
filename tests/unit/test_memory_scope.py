"""F3 (#164): the memory port's pure parts, `scope_key` and `ranked` (ADR 0141)."""

import pytest

from contract.memory import ranked, scope_key
from kernel.agent import FailClosed
from kernel.context import RunContext


def key(scope, *, user=None, tenant=None, agent="keeper"):
    context = RunContext(user_id=user, tenant_id=tenant, memory_scope=scope)
    return scope_key(context, agent)


def test_each_scope_names_its_ids():
    assert key("user", user="alice", tenant="acme") == "tenant:acme/user:alice"
    assert key("tenant", user="alice", tenant="acme") == "tenant:acme"
    assert key("agent", user="alice", tenant="acme") == "tenant:acme/agent:keeper"


def test_an_agent_scope_without_a_tenant_is_its_own_space():
    """A run with no tenant (one tenant, or the shell) keeps an agent's memory in
    a space no named tenant can reach."""
    alone = key("agent")
    assert alone == "agent:keeper"
    assert alone not in {key("agent", tenant=t) for t in ("acme", "-")}


def test_ids_that_look_like_separators_never_collide():
    # A tenant named "acme/user:alice" must not read Alice's memory at Acme.
    sneaky = key("tenant", tenant="acme/user:alice")
    assert sneaky != key("user", user="alice", tenant="acme")
    assert key("agent", tenant="a", agent="b") != key("agent", tenant="a/agent:b")
    assert key("user", user="a b", tenant="t") == "tenant:t/user:a%20b"


def test_a_missing_scope_or_id_fails_closed():
    for scope, ids in (
        (None, {"user": "alice", "tenant": "acme"}),
        ("user", {"tenant": "acme"}),
        ("user", {"user": "alice"}),
        ("tenant", {"user": "alice"}),
        ("user", {"user": "", "tenant": "acme"}),
    ):
        with pytest.raises(FailClosed):
            key(scope, **ids)


MEMORIES = {
    "k2": "Alice likes green tea",
    "k1": "Alice flies on Fridays",
    "k3": "Bob drinks tea, tea and more tea",
}


def test_ranked_orders_by_query_words_found_then_key():
    hits = ranked(MEMORIES, "Tea", limit=5)
    assert [(h.key, h.score) for h in hits] == [("k3", 3.0), ("k2", 1.0)]
    both = ranked(MEMORIES, "alice tea", limit=5)
    assert [(h.key, h.score) for h in both] == [("k3", 3.0), ("k2", 2.0), ("k1", 1.0)]
    assert [h.text for h in ranked(MEMORIES, "fridays", limit=5)] == [
        "Alice flies on Fridays"
    ]
    assert ranked(MEMORIES, "coffee", limit=5) == []


def test_ranked_keeps_the_limit():
    assert len(ranked(MEMORIES, "alice tea", limit=1)) == 1
    assert ranked(MEMORIES, "tea", limit=0) == []


def test_an_empty_query_lists_every_memory_in_key_order():
    """The pin step's snapshot: recall with an empty query lists (ADR 0141)."""
    assert [h.key for h in ranked(MEMORIES, "  ", limit=5)] == ["k1", "k2", "k3"]
    assert [h.key for h in ranked(MEMORIES, "", limit=2)] == ["k1", "k2"]
    assert all(h.score is None for h in ranked(MEMORIES, "", limit=5))


def test_ranked_matches_whole_words_not_punctuation_or_parts():
    """A model asks in sentences: punctuation never hides a word, and a query
    word never matches inside another word."""
    memories = {"k1": "Alice moved to Hobart.", "k2": "Use oat milk instead"}
    assert [h.key for h in ranked(memories, "Where is Hobart?", limit=5)] == ["k1"]
    assert ranked(memories, "tea", limit=5) == []  # not inside "instead"
    assert ranked(memories, "???", limit=5) == []  # words or nothing, never a listing


def test_an_empty_id_fails_closed_like_a_missing_one():
    """An empty agent name or tenant id would name a scope nobody meant."""
    with pytest.raises(FailClosed):
        scope_key(RunContext(memory_scope="agent"), "")
    with pytest.raises(FailClosed):
        scope_key(RunContext(tenant_id="", memory_scope="agent"), "keeper")
    with pytest.raises(FailClosed):
        scope_key(RunContext(tenant_id="acme", user_id="", memory_scope="user"), "k")


def test_a_query_word_matches_the_start_of_a_word():
    """A model asks for "seat" when the user said "seats": a query word matches
    a word it starts, never the middle of one."""
    memories = {"k1": "Alice prefers aisle seats.", "k2": "Use oat milk instead"}
    assert [h.key for h in ranked(memories, "seat", limit=5)] == ["k1"]
    assert ranked(memories, "tea", limit=5) == []


def test_scope_tenant_reads_back_the_tenant_a_scope_names():
    from contract.memory import scope_tenant

    for scope, ids in (
        ("user", {"user": "a/b", "tenant": "acme:1"}),
        ("tenant", {"tenant": "x y"}),
    ):
        assert scope_tenant(key(scope, **ids)) == ids["tenant"]
    assert scope_tenant(key("agent")) is None
    assert scope_tenant("anything else") is None
