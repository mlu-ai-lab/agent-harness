"""F3 (#164): the pin step snapshots an agent's memory (C3, invariant 10, ADR 0108).

`Pins.memory` holds the scope the run reads and writes and, for a built-in
provider, what that scope held at run start. The host attaches its pin store to
each memory index and runs the pin step for an agent that has one, even with no
skill library.
"""

import pytest

from contract.pinning import MemoryIndex, Pinner, memory_index
from contract.sqlite import SQLitePinStore
from kernel.agent import FailClosed, Registry, make_agent
from kernel.brain import MemoryPin, Pins
from kernel.context import RunContext
from kernel.ids import RunScope
from kernel.pipeline import Stage
from runtimes.plain import PlainHost
from tests.support import ScriptBrain, ScriptedModel, Tools


class Index:
    """A MemoryIndex test double: one scope per agent, a fixed snapshot."""

    stage = Stage.TOOL
    provides = frozenset({"memory"})

    def __init__(self, memories=None):
        self.memories, self.calls, self.store = memories, [], None

    async def pin_memory(self, context, agent):
        self.calls.append((context.user_id, agent))
        return MemoryPin(scope=f"user:{context.user_id}", memories=self.memories)

    def bound(self, store):
        copy = Index(self.memories)
        copy.calls, copy.store = self.calls, store
        return copy


def test_a_pin_saved_before_memory_still_loads():
    assert Pins.model_validate({"skills": {}, "mcp": {}}).memory is None
    pin = Pins(memory=MemoryPin(scope="s", memories={"k": "tea"}))
    assert Pins.model_validate_json(pin.model_dump_json()) == pin


def test_memory_index_finds_the_extension_that_pins_memory():
    index = Index()
    assert isinstance(index, MemoryIndex)
    assert memory_index([object(), index]) is index
    assert memory_index([object()]) is None


async def test_capture_snapshots_memory_once_per_scope(tmp_path):
    store = SQLitePinStore(tmp_path / "pins.sqlite")
    pinner = Pinner(None, store)
    scope = RunScope(thread_id="t", run_id="r", path=("pin",))
    calls = []

    async def snapshot():
        calls.append(1)
        return MemoryPin(scope="s", memories={"k1": "Alice likes tea"})

    pins = await pinner.capture(scope, [], [], RunContext(), memory=snapshot)
    again = await pinner.capture(scope, [], [], RunContext(), memory=snapshot)
    assert (
        pins.memory
        == again.memory
        == MemoryPin(scope="s", memories={"k1": "Alice likes tea"})
    )
    assert calls == [1]  # a resumed step reads the stored pin
    assert store.get(scope) == pins


def host(tmp_path, index, *, pinner):
    brain = ScriptBrain(name="keeper")
    agent = make_agent(brain, extensions=[index])
    return PlainHost(
        Registry(agents={"keeper": agent}, run_step_budget=50),
        model=ScriptedModel({}),
        tools=Tools(),
        pinner=pinner,
    ), brain


def test_an_agent_with_memory_needs_a_pinner(tmp_path):
    with pytest.raises(FailClosed, match="memory"):
        host(tmp_path, Index(), pinner=None)


async def test_the_pin_step_runs_for_memory_with_no_skill_library(tmp_path):
    store = SQLitePinStore(tmp_path / "pins.sqlite")
    index = Index({"k": "Alice likes tea"})
    plain, brain = host(tmp_path, index, pinner=Pinner(None, store))
    assert index.store is None  # the host binds a copy per runtime, never the block
    alice = RunContext(user_id="alice")
    await plain.start("t", "keeper", "hi", context=alice)
    assert index.calls == [("alice", "keeper")]
    [(_, pins)] = brain.started
    assert pins.memory == MemoryPin(
        scope="user:alice", memories={"k": "Alice likes tea"}
    )


def test_two_hosts_sharing_one_agent_each_read_their_own_pins(tmp_path):
    """An Agent object can serve two hosts (a harness and its replay): binding
    the block to one host's pin store must not move the other's."""
    from runtimes.wiring import bound_extensions

    index = Index()
    first, second = (SQLitePinStore(tmp_path / f"{n}.sqlite") for n in (1, 2))
    [one] = bound_extensions([index], first)
    [two] = bound_extensions([index], second)
    assert (one.store, two.store, index.store) == (first, second, None)
    plain = object()
    assert bound_extensions([plain], first) == [plain]
