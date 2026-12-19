"""Prepare each agent's durable run and report its side effects."""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal

from pydantic import JsonValue

from contract.events import StepEvents
from contract.ledger import merge
from contract.pinning import bind_pins
from contract.run_input import RunTask
from kernel.agent import Agent, FailClosed, Registry, cost_cap, run_agent
from kernel.brain import Pins
from kernel.context import RunContext
from kernel.effects import AgentResult, EffectResult, RunAgent, SideEffect, Usage
from kernel.ids import PIN, VERSION, RunScope, child_scope
from kernel.observer import NO_OBSERVER, EffectContext, Observer
from kernel.pipeline import Pipeline
from kernel.ports import AddUsage, ArgsValidator, Runtime
from kernel.steps import admit_child, dispatch_child


def run_cap(max_cost_usd: float | None, context: RunContext) -> Decimal | None:
    """The root agent's cost cap: the tighter of the run's and its context's
    `budget_usd`; `run_agent` adds the agent's own, so the tightest of the three
    applies (K11, K6). Raises ValueError for either."""
    caps = (cost_cap(max_cost_usd), cost_cap(context.budget_usd, "budget_usd"))
    return min((cap for cap in caps if cap is not None), default=None)


class AgentStep:
    """An agent's run at a path: pin and version steps, own context, budget share,
    result mapping.

    The host supplies only what is engine-specific: `runtime(agent, scope,
    context)` builds the Runtime whose steps live under `scope.path`, acting for
    the run's context, `pin(scope, agent, context)` runs the durable pin step at
    `scope`, pinning the agent's skills and its MCP servers' tool lists with the
    run's credentials (C3, P3). The host's version step saves the stamp
    and returns the validated start state (K9).
    """

    def __init__(
        self,
        registry: Registry,
        *,
        runtime: Callable[[Agent, RunScope, RunContext], Runtime],
        pin: Callable[[RunScope, Agent, RunContext], Awaitable[Pins]],
        version: Callable[
            [RunScope, Agent, RunTask, Pins, Mapping[str, JsonValue] | None],
            Awaitable[dict[str, JsonValue]],
        ],
        validator: ArgsValidator | None = None,
        observers: Observer | None = None,
        events: StepEvents | None = None,
    ):
        self.registry, self.runtime, self.pin = registry, runtime, pin
        self.version = version
        self.validator = validator
        self.observers = NO_OBSERVER if observers is None else observers
        self.events = events
        # Every agent's extensions, each once: those that list side effects (K4).
        unique = {id(e): e for a in registry.agents.values() for e in a.extensions}
        ordered = sorted(unique.values(), key=lambda extension: extension.stage)
        self.listings = [e.side_effects for e in ordered if hasattr(e, "side_effects")]

    async def start(
        self,
        agent: Agent,
        task: RunTask,
        scope: RunScope,
        budget: int,
        cost: Decimal | None = None,
        context: RunContext | None = None,
        basis: Decimal | None = None,
        tally: AddUsage | None = None,
        previous: Mapping[str, JsonValue] | None = None,
        keep: Callable[[dict[str, JsonValue]], None] | None = None,
    ) -> AgentResult:
        """Run `agent` on `task` at `scope.path`: pin, stamp, then its own loop.

        `cost` is the run's cost cap, or a child's share of it, and `basis` what
        the child charges a lost model call until it saves one (ADR 0062).
        `tally` is the run's spend this execution, which a pausing host reports
        (ADR 0065); the same for every agent in the run.
        `context` is the run's context, the same for every agent in the run
        (K6). The result lists the side effects that ran or are unknown under
        `scope.path`, the root's too: a run that isn't done so the caller sees
        which irreversible actions already ran (K4, ADR 0027, ADR 0040), and a
        done one, contained calls included, as its record of them, when its
        ledger can list (ADR 0096).

        A host continuing its thread (ADR 0095) passes the root's `previous`
        state, which the version step starts from, and `keep`,
        which gets the root's final state if it ends done. Sub-agents get
        neither: each starts fresh.
        """
        context = context or RunContext()
        pins = await self.pin(child_scope(scope, PIN), agent, context)
        agent = bind_pins(agent, pins)
        # Estimate with the same pure compaction hooks the gate will apply.
        bind_view = getattr(agent.brain, "with_compaction_view", None)
        trims = [e for e in agent.extensions if "compaction" in e.provides]
        if bind_view is not None and trims:
            agent = replace(agent, brain=bind_view(Pipeline(trims).model_view))
        state = await self.version(
            child_scope(scope, VERSION), agent, task, pins, previous
        )
        result = await run_agent(
            agent,
            state,
            self.runtime(agent, scope, context),
            budget=budget,
            cost=cost,
            validator=self.validator,
            scope=scope,
            events=self.events,
            basis=basis,
            tally=tally,
            keep=keep,
        )
        try:
            listed = merge([listing(scope) for listing in self.listings])
        except FailClosed:
            if result.status != "done":
                raise
            return result  # a ledger that can't list leaves a done run unlisted
        return result.model_copy(update={"side_effects": listed})

    async def run(
        self,
        effect: RunAgent,
        scope: RunScope,
        attempt: int,
        *,
        segment: int = 0,
        context: RunContext | None = None,
        tally: AddUsage | None = None,
    ) -> EffectResult:
        """The sub-agent step at `scope` (the parent's path plus the effect id).

        The child acts under its parent's `context`, unchanged (K6), and adds to
        the run's `tally` (ADR 0065).

        `segment` is the run's current segment: the step announces the sub-agent
        once per segment it runs in, and its end once (C5). A host whose step is
        paused announces the suspension itself; only it can tell a pause.
        """
        watch = EffectContext.at(scope, attempt)
        self.observers.effect_started(watch, effect)
        child, delegation = admit_child(self.registry, effect, scope)
        if self.events is not None:
            self.events.subagent_started(scope, delegation, segment)
        result = await dispatch_child(
            delegation,
            child,
            scope,
            self.start,
            context=context,
            tally=tally,
        )
        reported = _outcome(effect.effect_id, result, result.side_effects)
        if self.events is not None:
            self.events.subagent_ended(scope, reported)
        self.observers.effect_finished(watch, effect, reported, Usage())
        return reported


def _outcome(
    effect_id: str, result: AgentResult, side_effects: Sequence[SideEffect]
) -> EffectResult:
    """The child's `AgentResult` as the parent's `RunAgent` result.

    `done` is ok. `stopped` and `failed` are `permanent`, carrying the partial
    answer and the side effects that ran or are `unknown_outcome`, so the parent
    doesn't blindly re-delegate an irreversible action.
    """
    if result.status == "done":
        return EffectResult(effect_id=effect_id, value=result.model_dump(mode="json"))
    listed = result.model_copy(update={"side_effects": list(side_effects)})
    return EffectResult(
        effect_id=effect_id,
        value=listed.model_dump(mode="json"),
        error_kind="permanent",
        error=f"sub-agent {result.status}: {result.error or 'no reason given'}"
        f" ({len(side_effects)} side effects ran or are unknown)",
    )
