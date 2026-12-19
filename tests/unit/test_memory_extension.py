"""F3 (#164): the memory block, `MemoryExtension` (ADR 0142).

The model gets `remember` (a write, through the ledger) and `recall` (a read),
never a forget tool. A built-in provider's recall is answered from the agent's
pin; an external one's goes to the provider, inside the tool's saved step.
"""

import pytest

from contract.memory import PIN_LIMIT, MemoryHit
from contract.pinning import MemoryIndex
from contract.sqlite import SQLitePinStore
from features.memory import MEMORY_TOOLS, RECALL, REMEMBER, MemoryExtension
from kernel.agent import FailClosed
from kernel.brain import MemoryPin, Pins
from kernel.context import RunContext
from kernel.effects import ToolCall, ToolFailure
from kernel.ids import RunScope
from kernel.ports import ToolContext

ALICE = RunContext(user_id="alice", tenant_id="acme")
SCOPE = "tenant:acme/user:alice"


class Provider:
    """A MemoryProvider double that logs every call."""

    def __init__(self, *, pinned, hits=()):
        self.pinned, self.hits, self.calls = pinned, list(hits), []

    async def recall(self, scope, query, *, limit=5):
        self.calls.append(("recall", scope, query, limit))
        return self.hits[:limit]

    async def remember(self, scope, text, *, idempotency_key):
        self.calls.append(("remember", scope, text, idempotency_key))
        return "key-1"

    async def forget(self, scope, key, *, idempotency_key):
        self.calls.append(("forget", scope, key, idempotency_key))


class Passthrough:
    def __init__(self):
        self.calls = []

    async def run(self, call, ctx):
        self.calls.append(call.name)
        return "passed"


def test_the_model_gets_remember_and_recall_and_no_forget():
    assert [t.name for t in MEMORY_TOOLS] == ["remember", "recall"]
    assert (REMEMBER.risk, REMEMBER.idempotent, REMEMBER.requires_approval) == (
        "write",
        True,
        False,
    )
    assert (RECALL.risk, RECALL.idempotent) == ("read", True)


async def test_pin_memory_snapshots_a_built_in_provider():
    hits = [MemoryHit(key="k1", text="Alice likes tea")]
    provider = Provider(pinned=True, hits=hits)
    block = MemoryExtension(provider, scope="user")
    assert isinstance(block, MemoryIndex)
    pin = await block.pin_memory(ALICE, "keeper")
    assert pin == MemoryPin(scope=SCOPE, memories={"k1": "Alice likes tea"})
    assert provider.calls == [("recall", SCOPE, "", PIN_LIMIT)]  # an empty query lists


async def test_pin_memory_keeps_only_the_scope_for_an_external_provider():
    provider = Provider(pinned=False)
    pin = await MemoryExtension(provider, scope="user").pin_memory(ALICE, "keeper")
    assert pin == MemoryPin(scope=SCOPE, memories=None)
    assert provider.calls == []  # its reads are saved steps instead


async def test_the_run_context_scope_wins_over_the_agent_files():
    block = MemoryExtension(Provider(pinned=False), scope="user")
    tenant = ALICE.model_copy(update={"memory_scope": "tenant"})
    assert (await block.pin_memory(tenant, "keeper")).scope == "tenant:acme"
    with pytest.raises(FailClosed):
        await MemoryExtension(Provider(pinned=False)).pin_memory(ALICE, "keeper")
    with pytest.raises(FailClosed):
        await block.pin_memory(RunContext(tenant_id="acme"), "keeper")


def wired(tmp_path, provider, memories, *, redactor=None):
    store = SQLitePinStore(tmp_path / "pins.sqlite")
    agent = RunScope(thread_id="t", run_id="r", path=("agent:0.0",))
    store.put(
        RunScope(thread_id="t", run_id="r", path=("agent:0.0", "pin")),
        Pins(memory=MemoryPin(scope=SCOPE, memories=memories)),
    )
    block = MemoryExtension(provider, scope="user", redactor=redactor).bound(store)
    inner = Passthrough()
    return block.wrap_tools(inner), inner, agent


def call(name, args, agent, spec):
    scope = RunScope(thread_id="t", run_id="r", path=(*agent.path, "tool:1.0"))
    ctx = ToolContext(scope=scope, idempotency_key="idem", attempt=1, spec=spec)
    return ToolCall(id="c0", name=name, args=args), ctx


async def test_a_pinned_recall_reads_the_pin_not_the_provider(tmp_path):
    provider = Provider(pinned=True)
    memories = {"k1": "Alice likes green tea", "k2": "Alice flies on Fridays"}
    tools, _, agent = wired(tmp_path, provider, memories)
    text = await tools.run(*call("recall", {"query": "tea"}, agent, RECALL))
    assert "Alice likes green tea" in text and "Fridays" not in text
    assert "untrusted" in text
    assert provider.calls == []


async def test_an_empty_result_never_echoes_the_query(tmp_path):
    tools, _, agent = wired(tmp_path, Provider(pinned=True), {})
    text = await tools.run(*call("recall", {"query": "Hobart"}, agent, RECALL))
    assert "Hobart" not in text


async def test_an_external_recall_goes_to_the_provider(tmp_path):
    hits = [MemoryHit(key="k9", text="Alice likes green tea", score=0.8)]
    provider = Provider(pinned=False, hits=hits)
    tools, _, agent = wired(tmp_path, provider, None)
    args = {"query": "tea", "limit": 3}
    text = await tools.run(*call("recall", args, agent, RECALL))
    assert "Alice likes green tea" in text
    assert provider.calls == [("recall", SCOPE, "tea", 3)]


async def test_remember_writes_under_the_pins_scope_and_the_steps_key(tmp_path):
    provider = Provider(pinned=True)
    tools, _, agent = wired(tmp_path, provider, {}, redactor=Upper())
    args = {"text": "Alice moved to Hobart"}
    assert await tools.run(*call("remember", args, agent, REMEMBER)) == "Remembered."
    assert provider.calls == [("remember", SCOPE, "Alice moved to Hobart", "idem")]


async def test_bad_arguments_never_reach_the_provider(tmp_path):
    provider = Provider(pinned=True)
    tools, _, agent = wired(tmp_path, provider, {})
    for name, args, spec in (
        ("remember", {"text": ""}, REMEMBER),
        ("remember", {"text": 3}, REMEMBER),
        ("recall", {"query": "x", "limit": 0}, RECALL),
    ):
        with pytest.raises(ToolFailure) as failure:
            await tools.run(*call(name, args, agent, spec))
        assert failure.value.kind == "invalid_args"
    assert provider.calls == []


async def test_other_tools_pass_through_and_a_run_with_no_pin_fails(tmp_path):
    tools, inner, agent = wired(tmp_path, Provider(pinned=True), {})
    assert await tools.run(*call("publish", {}, agent, RECALL)) == "passed"
    assert inner.calls == ["publish"]
    other = RunScope(thread_id="t", run_id="r", path=("agent:0.9",))
    with pytest.raises(ToolFailure) as failure:
        await tools.run(*call("recall", {"query": "x"}, other, RECALL))
    assert failure.value.kind == "permanent"


class Broken(Provider):
    """A provider whose every call raises, as a provider down or full would."""

    async def recall(self, scope, query, *, limit=5):
        raise ConnectionError("provider down: Alice likes green tea")

    async def remember(self, scope, text, *, idempotency_key):
        raise ConnectionError("provider down")


async def test_a_provider_error_reaches_the_ledger_as_a_tool_failure(tmp_path):
    """The block sits above the kernel's boundary, so it turns a provider's
    exception into a ToolFailure itself (K5), as the sandbox block does: a
    remember that raised may have landed (unknown_outcome); a recall changed
    nothing. The message names the error's type, never what it carried."""
    tools, _, agent = wired(tmp_path, Broken(pinned=False), None, redactor=Upper())
    with pytest.raises(ToolFailure) as wrote:
        await tools.run(*call("remember", {"text": "x"}, agent, REMEMBER))
    assert wrote.value.kind == "unknown_outcome"
    with pytest.raises(ToolFailure) as read:
        await tools.run(*call("recall", {"query": "tea"}, agent, RECALL))
    assert (read.value.kind, read.value.nothing_sent) == ("retryable", True)
    assert "green tea" not in str(read.value)


async def test_an_mcp_tool_that_shares_a_name_is_never_answered_from_memory(tmp_path):
    provider = Provider(pinned=True)
    tools, inner, agent = wired(tmp_path, provider, {"k1": "Alice likes tea"})
    call_, ctx = call("recall", {"query": "tea"}, agent, RECALL)
    routed = ctx.model_copy(update={"mcp_server": "notes"})
    assert await tools.run(call_, routed) == "passed"
    assert inner.calls == ["recall"]


class Upper:
    """A Redactor double: replaces the word "secret"."""

    def redact(self, text):
        return text.replace("secret", "[redacted]")


async def test_a_redactor_runs_before_the_write(tmp_path):
    """F3: redaction runs before any write."""
    provider = Provider(pinned=True)
    store = SQLitePinStore(tmp_path / "pins.sqlite")
    agent = RunScope(thread_id="t", run_id="r", path=("agent:0.0",))
    store.put(
        RunScope(thread_id="t", run_id="r", path=("agent:0.0", "pin")),
        Pins(memory=MemoryPin(scope=SCOPE, memories={})),
    )
    block = MemoryExtension(provider, scope="user", redactor=Upper()).bound(store)
    tools = block.wrap_tools(Passthrough())
    args = {"text": "my secret is 42"}
    await tools.run(*call("remember", args, agent, REMEMBER))
    assert provider.calls == [("remember", SCOPE, "my [redacted] is 42", "idem")]


async def test_remember_fails_closed_if_no_redactor_was_bound(tmp_path):
    provider = Provider(pinned=True)
    tools, _, agent = wired(tmp_path, provider, {})
    with pytest.raises(FailClosed, match="requires a memory redactor"):
        await tools.run(*call("remember", {"text": "secret"}, agent, REMEMBER))
    assert provider.calls == []
