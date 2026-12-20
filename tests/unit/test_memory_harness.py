"""F3 (#164): the Harness turns memory on from an agent file's `memory:` key
(ADR 0142). U54 covers the rules end to end; these cover the wiring."""

import pytest

from agents.harness import Harness
from contract.memory import scope_key
from features.memory import MemoryExtension
from kernel.agent import FailClosed
from kernel.context import RunContext
from kernel.ports import Finished
from ports.harness import HarnessMemory
from tests.blocks import agent_files
from tests.support import ScriptBrain, ScriptedModel, final, response, text

ALICE = RunContext(user_id="alice", tenant_id="acme")
KEEPER = "---\ndescription: Remembers\nmemory: {scope: user}\n---\nYou remember.\n"
BARE = ScriptBrain(name="keeper")  # a prebuilt Brain instance listing no tools
LEAD = "---\ndescription: Leads\ndelegates: [keeper]\n---\nYou ask the keeper.\n"


def build(tmp_path, model, files=None, **options):
    folder = agent_files(tmp_path, files or {"keeper": KEEPER})
    return Harness.from_dir(folder, model=model, home=tmp_path / "home", **options)


def remembers(fact):
    return ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "remember", {"text": fact})]),
            ("llm:1",): final("ok", "c1"),
        }
    )


@pytest.mark.parametrize("wrapped", [False, True])
async def test_mem0_live_run_requires_a_shared_thread_lock(
    tmp_path, mem0_local, wrapped
):
    from ports.mem0 import Mem0Memory
    from tests.spec.test_memory import Counting

    provider = Mem0Memory(mem0_local)
    model = remembers("Alice likes green tea")
    h = build(
        tmp_path,
        model,
        memory=Counting(provider) if wrapped else provider,
        runtime="plain",
    )
    with pytest.raises(FailClosed, match="shared thread lock"):
        await h.run("keeper", "Remember my tea.", thread="a", context=ALICE)
    scope = scope_key(ALICE.model_copy(update={"memory_scope": "user"}), "keeper")
    assert await provider.recall(scope, "") == []


def test_an_agent_file_with_memory_gets_the_block_and_its_tools(tmp_path):
    h = build(tmp_path, ScriptedModel({}))
    keeper = h.explain()["agents"]["keeper"]
    assert [t["name"] for t in keeper["tools"]] == ["remember", "recall"]
    added = [e["type"] for e in keeper["extensions"] if e["added_by"] == "harness"]
    assert "MemoryExtension" in added and "LedgerExtension" in added


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
async def test_built_in_memory_lives_on_the_harness_database(tmp_path, runtime):
    h = build(tmp_path, remembers("Alice likes green tea"), runtime=runtime)
    status = await h.run("keeper", "Remember my tea.", context=ALICE)
    assert isinstance(status, Finished) and status.result.status == "done"
    assert isinstance(h.memory, HarnessMemory)
    stored = await HarnessMemory(h.database).recall(
        scope_key(ALICE.model_copy(update={"memory_scope": "user"}), "keeper"), "tea"
    )
    assert [m.text for m in stored] == ["Alice likes green tea"]


async def test_a_scope_missing_ids_fails_before_any_model_call(tmp_path):
    model = ScriptedModel({})
    h = build(tmp_path, model, {"keeper": KEEPER, "lead": LEAD})
    for agent in ("keeper", "lead"):  # the lead can delegate to the keeper
        with pytest.raises(FailClosed, match="tenant_id"):
            await h.run(agent, "Hi.", context=RunContext(user_id="alice"))
    assert model.requests == []


async def test_an_agent_scope_runs_with_no_ids(tmp_path):
    files = {"keeper": KEEPER.replace("scope: user", "scope: agent")}
    h = build(tmp_path, remembers("user-007 loves travel books"), files)
    status = await h.run("keeper", "Remember it.")
    assert isinstance(status, Finished) and status.result.status == "done"
    hits = await h.memory.recall("agent:keeper", "travel")
    assert [m.text for m in hits] == ["user-007 loves travel books"]


def test_a_prebuilt_brain_with_memory_must_list_its_tools(tmp_path):
    file = KEEPER.replace(
        "---\nYou", "brain: tests.unit.test_memory_harness:BARE\n---\nYou"
    )
    with pytest.raises(ValueError, match="remember and recall"):
        build(tmp_path, ScriptedModel({}), {"keeper": file})


async def test_forget_goes_through_the_ledger_once_per_key(tmp_path):
    h = build(tmp_path, remembers("Alice likes green tea"))
    await h.run("keeper", "Remember my tea.", context=ALICE)
    scope = scope_key(ALICE.model_copy(update={"memory_scope": "user"}), "keeper")
    [hit] = await h.memory.recall(scope, "tea")
    calls = []
    original = h.memory.forget

    async def counted(scope, key, *, idempotency_key):
        calls.append(idempotency_key)
        await original(scope, key, idempotency_key=idempotency_key)

    h.memory.forget = counted
    for _ in range(2):
        await h.forget("keeper", hit.key, context=ALICE, idempotency_key="api-1")
    assert len(calls) == 1  # the second is answered by the ledger
    assert calls[0] != "api-1"  # the provider gets the ledger's key, as remember does
    assert await h.memory.recall(scope, "tea") == []
    with pytest.raises(ValueError, match="no memory block"):
        await h.forget("lead", hit.key, context=ALICE, idempotency_key="api-2")


async def test_an_explicit_provider_replaces_the_built_in_one(tmp_path):
    given = HarnessMemory(tmp_path / "elsewhere.sqlite")
    h = build(tmp_path, remembers("Alice likes green tea"), memory=given)
    await h.run("keeper", "Remember my tea.", context=ALICE)
    [block] = [
        e
        for e in h.registry.agents["keeper"].extensions
        if isinstance(e, MemoryExtension)
    ]
    assert block.provider is given is h.memory
    seen = await given.recall("tenant:acme/user:alice", "tea")
    assert [m.text for m in seen] == ["Alice likes green tea"]


async def test_a_recall_shows_the_model_what_the_run_started_with(tmp_path):
    await build(tmp_path, remembers("Alice likes green tea")).run(
        "keeper", "Remember.", context=ALICE
    )
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "recall", {"query": "tea"})]),
            ("llm:1",): final("green tea", "c1"),
        }
    )
    await build(tmp_path, model).run("keeper", "What do I drink?", context=ALICE)
    [request] = [r for r in model.requests if tuple(r.path) == ("llm:1",)]
    shown = text(request.messages[-1])
    assert "Alice likes green tea" in shown and "untrusted" in shown


@pytest.mark.parametrize(
    ("frontmatter", "expected"), [("", 1), (", recall_limit: 2", 2)]
)
async def test_shared_memory_recall_limit_fills_only_an_omitted_default(
    tmp_path, monkeypatch, frontmatter, expected
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "harness.toml").write_text("memory_recall_limit = 1\n")
    file = KEEPER.replace(
        "memory: {scope: user}", f"memory: {{scope: user{frontmatter}}}"
    )
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "recall", {"query": "tea"})]),
            ("llm:1",): final("green tea", "c1"),
        }
    )
    h = build(tmp_path, model, files={"keeper": file})
    for i in range(3):
        await h.memory.remember(
            "tenant:acme/user:alice", f"Tea preference {i}", idempotency_key=f"tea-{i}"
        )
    done = await h.run("keeper", "What kind of tea do I like?", context=ALICE)

    assert isinstance(done, Finished) and done.result.status == "done"
    assert text(model.requests[1].messages[-1]).count("Tea preference") == expected


async def test_an_agent_with_redacting_guardrails_remembers_redacted_text(tmp_path):
    file = KEEPER.replace(
        "memory: {scope: user}", "memory: {scope: user}\nguardrails: {redact: true}"
    )
    secret = "Alice's key is sk-ant-api03-" + "a" * 90
    h = build(tmp_path, remembers(secret), {"keeper": file})
    await h.run("keeper", "Remember my key.", context=ALICE)
    scope = scope_key(ALICE.model_copy(update={"memory_scope": "user"}), "keeper")
    [hit] = await h.memory.recall(scope, "")
    assert "sk-ant" not in hit.text and "redacted" in hit.text


@pytest.mark.parametrize("given_provider", [False, True])
async def test_remember_redacts_before_provider_without_guardrails(
    tmp_path, monkeypatch, given_provider
):
    secret = "Alice's key is sk-ant-api03-" + "a" * 90
    given = HarnessMemory(tmp_path / "external.sqlite") if given_provider else None
    h = build(tmp_path, remembers(secret), memory=given)
    provider = h.memory
    remember = provider.remember
    seen = []

    async def capture(scope, text, *, idempotency_key):
        seen.append(text)
        return await remember(scope, text, idempotency_key=idempotency_key)

    monkeypatch.setattr(provider, "remember", capture)
    await h.run("keeper", "Remember my key.", context=ALICE)
    [sent] = seen
    assert sent.startswith("Alice's key is [redacted:")
    assert "sk-ant" not in sent
