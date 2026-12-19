from contract.pinning import bind_pins
from kernel.agent import make_agent
from kernel.brain import Pins
from kernel.pipeline import Stage
from tests.support import ScriptBrain, spec


class LedgerCapability:
    stage = Stage.LEDGER
    provides = frozenset({"ledger"})


class PinnedBrain(ScriptBrain):
    mcp = ("selected",)


def test_pin_binding_is_local_to_the_agent_and_the_run():
    brain = PinnedBrain(tools=[spec("local")])
    agent = make_agent(brain, extensions=[LedgerCapability()])
    pins = Pins(mcp={"other": [spec("local")], "selected": [spec("pinned")]})

    bound = bind_pins(agent, pins)

    assert [tool.name for tool in bound.tools] == ["local", "pinned"]
    assert bound.mcp_servers == {"pinned": "selected"}
    assert agent.mcp_servers == {}
    assert list(pins.mcp) == ["other", "selected"]
