"""What every host builds the same way; a host adds `_runtime` and `_pin`.

`HostBase` refuses agents with skills but no Pinner (invariant 10) and builds the
observers, the event writer and the kernel's `AgentStep`. `AgentRuntime` is the
shared half of one agent's Runtime: its tool specs, step bodies and approval desk.
"""

from collections.abc import Sequence

from contract.approvals import ApprovalDesk
from contract.attempts import AttemptStore
from contract.pinning import Pinner
from kernel.agent import Agent, FailClosed, Registry
from kernel.brain import Pins
from kernel.events import Events, Keep
from kernel.ids import RunScope
from kernel.observer import Observer, Observers
from kernel.ports import ArgsValidator, EventSink, ModelPort, Runtime, ToolPort
from kernel.steps import AgentStep, ModelStep, ToolStep
from kernel.version import VersionStamp


class HostBase:
    def __init__(
        self,
        registry: Registry,
        *,
        model: ModelPort,
        tools: ToolPort,
        sink: EventSink | None,
        validator: ArgsValidator | None,
        pinner: Pinner | None,
        attempts: AttemptStore | None,
        observers: Sequence[Observer],
        keep: Keep | None = None,
    ):
        if pinner is None and any(
            agent.brain.skills for agent in registry.agents.values()
        ):
            raise FailClosed("Agents with skills need a Pinner (invariant 10)")
        self.registry = registry
        self.model = model
        self.tools = tools
        self.pinner = pinner
        self.attempts = attempts
        self.observers = Observers(observers)
        self.events = Events(sink, keep)
        self.agents = AgentStep(
            registry,
            runtime=self._runtime,
            pin=self._pin,
            validator=validator,
            observers=self.observers,
            events=self.events,
        )

    async def stamps(self, thread_id: str) -> dict[tuple[str, ...], list[VersionStamp]]:
        """The version stamps the thread's latest run recorded, by agent path,
        oldest first: one per agent, two after an accepted version change (K9)."""
        raise NotImplementedError("#47: stamps")

    def _runtime(self, agent: Agent, scope: RunScope) -> Runtime:
        raise NotImplementedError

    async def _pin(self, scope: RunScope, skills: Sequence[str]) -> Pins:
        raise NotImplementedError


class AgentRuntime:
    """One agent's step bodies under `scope.path`, through its extensions."""

    def __init__(self, host: HostBase, agent: Agent, scope: RunScope):
        self.scope = scope
        self.specs = {tool.name: tool for tool in agent.brain.tools}
        self.model = ModelStep(
            host.model, agent.extensions, host.observers, host.events, agent.brain
        )
        self.tools = ToolStep(host.tools, agent.extensions, host.observers, host.events)
        self.desk = ApprovalDesk.of(agent.extensions, agent.brain.tools)
