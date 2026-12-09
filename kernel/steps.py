"""The bodies of durable steps, shared by every host (ADR 0009, ADR 0010).

A host counts the step's attempt as its first action, then calls `ToolStep.run`
inside the step it saves: ledger → tool through the pipeline's port wrappers,
with timeouts, classification and the only retry loop (invariant 13) at the tool.
A sub-agent is one step of its own (invariant 5): the host calls `AgentStep.run`
inside it, and `AgentStep.start` for the root agent.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence

from pydantic import JsonValue

from kernel.agent import Agent, DelegationError, FailClosed, Registry, run_agent
from kernel.brain import Pins
from kernel.effects import (
    AgentResult,
    CallTool,
    EffectResult,
    RunAgent,
    ToolCall,
    ToolFailure,
    ToolSpec,
)
from kernel.ids import RunScope, child_path, idempotency_key
from kernel.pipeline import Extension, compose
from kernel.ports import ArgsValidator, Runtime, ToolContext, ToolPort
from kernel.subagents import Delegation, outcome


class ToolStep:
    def __init__(self, tools: ToolPort, extensions: Sequence[Extension]):
        self.tools = compose(list(extensions)).wrap_tools(_Boundary(tools))

    async def run(
        self, effect: CallTool, scope: RunScope, spec: ToolSpec, attempt: int
    ) -> EffectResult:
        """`attempt` is the step's durable attempt number (AttemptStore.increment)."""
        ctx = ToolContext(
            scope=scope,
            idempotency_key=idempotency_key(scope),
            attempt=attempt,
            spec=spec,
        )
        try:
            value = await self.tools.run(effect.call, ctx)
        except ToolFailure as failure:
            return EffectResult(
                effect_id=effect.effect_id, error_kind=failure.kind, error=str(failure)
            )
        return EffectResult(effect_id=effect.effect_id, value=value)


class _Boundary(ToolPort):
    """Innermost wrapper: every extension above it sees a JSON value or a ToolFailure.

    Retries `retryable` up to `max_attempts` only when repeating is harmless: a read,
    or a port that guarantees nothing was sent. The ledger above sees one outcome.
    """

    def __init__(self, tools: ToolPort):
        self.tools = tools

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        for remaining in reversed(range(max(1, ctx.spec.max_attempts))):
            try:
                return await self._once(call, ctx)
            except ToolFailure as failure:
                harmless = ctx.spec.risk == "read" or failure.nothing_sent
                if failure.kind != "retryable" or not harmless or remaining == 0:
                    raise
        raise AssertionError("unreachable")

    async def _once(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        read = ctx.spec.risk == "read"
        try:
            value = await asyncio.wait_for(
                self.tools.run(call, ctx), ctx.spec.timeout_s
            )
        except ToolFailure:
            raise
        except TimeoutError:
            # The request may have been sent (K5).
            kind = "retryable" if read else "unknown_outcome"
            raise ToolFailure(kind, "tool timed out") from None
        except Exception as exc:
            kind = "permanent" if read else "unknown_outcome"
            raise ToolFailure(kind, f"tool raised {type(exc).__name__}: {exc}") from exc
        try:
            return json.loads(json.dumps(value, allow_nan=False))
        except TypeError, ValueError, RecursionError:
            raise ToolFailure("permanent", "non-JSON result") from None


class AgentStep:
    """An agent's run at a path: pin step, own context, budget share, result mapping.

    The host supplies only what is engine-specific: `runtime(agent, scope)` builds
    the Runtime whose steps live under `scope.path`, and `pin(scope, skills)` runs
    the durable pin step at `scope` (C3).
    """

    def __init__(
        self,
        registry: Registry,
        *,
        runtime: Callable[[Agent, RunScope], Runtime],
        pin: Callable[[RunScope, Sequence[str]], Awaitable[Pins]],
        validator: ArgsValidator | None = None,
    ):
        self.registry, self.runtime, self.pin = registry, runtime, pin
        self.validator = validator
        unique = {id(e): e for a in registry.agents.values() for e in a.extensions}
        self.ledgers = compose(list(unique.values()))

    async def start(
        self, agent: Agent, task: str, scope: RunScope, budget: int
    ) -> AgentResult:
        """Run `agent` on `task` at `scope.path`: pin first, then its own loop."""
        pins = await self.pin(
            scope.model_copy(update={"path": child_path(scope.path, "pin")}),
            agent.brain.skills,
        )
        return await run_agent(
            agent,
            task,
            pins,
            self.runtime(agent, scope),
            budget=budget,
            validator=self.validator,
            path=scope.path,
        )

    async def run(self, effect: RunAgent, scope: RunScope) -> EffectResult:
        """The sub-agent step at `scope` (the parent's path plus the effect id)."""
        if not isinstance(effect, Delegation):
            raise FailClosed("A RunAgent reaches a host only through the kernel's gate")
        if scope.path[-1:] != (effect.effect_id,):
            raise ValueError(f"{effect.effect_id} can't run at {scope.path}")
        agent = self.registry.agents.get(effect.agent)
        if agent is None:
            raise DelegationError(f"{effect.agent!r} is not registered")
        if effect.budget < 1:
            result = AgentResult(
                status="stopped", answer=None, steps=0, error="run step budget spent"
            )
        else:
            result = await self.start(agent, effect.task, scope, effect.budget)
        listed = [] if result.status == "done" else self.ledgers.side_effects(scope)
        return outcome(effect.effect_id, result, listed)
