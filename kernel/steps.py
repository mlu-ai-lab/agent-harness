"""The body of a tool's durable step, shared by every host (K5, C1; ADR 0009).

A host counts the step's attempt as its first action, then calls `ToolStep.run`
inside the step it saves: ledger → tool through the pipeline's port wrappers,
with timeouts, classification and the only retry loop (invariant 13) at the tool.
"""

import asyncio
import json
from collections.abc import Sequence

from pydantic import JsonValue

from kernel.effects import CallTool, EffectResult, ToolCall, ToolFailure, ToolSpec
from kernel.ids import RunScope, idempotency_key
from kernel.pipeline import Extension, compose
from kernel.ports import ToolContext, ToolPort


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
