from contextvars import ContextVar
from enum import IntEnum
from typing import Protocol

from pydantic import BaseModel, JsonValue

from kernel.effects import CallTool, SideEffect, ToolCall, ToolFailure, ToolSpec
from kernel.ids import RunScope
from kernel.ports import ModelPort, ToolContext, ToolPort
from kernel.subagents import merge


class Stage(IntEnum):
    ALLOWLIST = 0
    VALIDATE = 1
    GUARDRAILS = 2
    APPROVAL = 3
    LEDGER = 4
    TOOL = 5
    REDACT = 6
    EVENTS = 7


class CheckContext(BaseModel):
    spec: ToolSpec
    agent: str
    path: tuple[str, ...]
    call_counts: dict[str, int]
    mcp_server: str | None = None  # the MCP server the run pinned this tool from (P3)


class Allow(BaseModel):
    pass


class Block(BaseModel):
    reason: str


class NeedsApproval(BaseModel):
    reason: str


class Extension(Protocol):
    stage: Stage
    provides: frozenset[str]

    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        raise NotImplementedError

    def wrap_model(self, model: ModelPort) -> ModelPort:
        raise NotImplementedError

    def model_view(self, messages: list[JsonValue]) -> list[JsonValue]:
        raise NotImplementedError

    def check(self, call: CallTool, ctx: CheckContext) -> Allow | Block | NeedsApproval:
        raise NotImplementedError

    def side_effects(self, scope: RunScope) -> list[SideEffect]:
        """Side effects that ran or are unknown under `scope.path` in its run (K4)."""
        raise NotImplementedError


type Verdict = Allow | Block | NeedsApproval
_RANK: dict[type[Verdict], int] = {Allow: 0, NeedsApproval: 1, Block: 2}


def most_restrictive(verdicts: list[Verdict]) -> Verdict:
    """Block > NeedsApproval > Allow; on a tie the earliest stage's reason wins."""
    return max(verdicts, key=lambda verdict: _RANK[type(verdict)], default=Allow())


class Pipeline:
    """Extensions in stage order. Ties keep registration order; checks are order-free."""

    def __init__(self, extensions: list[Extension]):
        self.extensions = sorted(extensions, key=lambda extension: extension.stage)
        self.provides = frozenset().union(*(e.provides for e in self.extensions))

    def _hooks(self, name: str) -> list:
        return [getattr(e, name) for e in self.extensions if hasattr(e, name)]

    def check(self, call: CallTool, ctx: CheckContext) -> Verdict:
        return most_restrictive([check(call, ctx) for check in self._hooks("check")])

    def side_effects(self, scope: RunScope) -> list[SideEffect]:
        return merge([listing(scope) for listing in self._hooks("side_effects")])

    def model_view(self, messages: list[JsonValue]) -> list[JsonValue]:
        for view in self._hooks("model_view"):
            messages = view(messages)
        return messages

    # Wrap from the last stage inwards so the earliest stage sees each call first.
    # A tool-stage wrapper that answers a call itself (run_command, the workspace's
    # file tools, read_skill) never passes it to the later stages' wrappers inside
    # it, so its result, or its ToolFailure, goes through them on its own, as the
    # base port's would: every tool result is redacted, and cut and saved when
    # long (#205, ADR 0124). A call it passes on goes through them once, inside.
    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        staged = [
            (e.stage, e.wrap_tools) for e in self.extensions if hasattr(e, "wrap_tools")
        ]
        later = [wrap for stage, wrap in staged if stage > Stage.TOOL]
        after: ToolPort = _Held()
        for wrap in reversed(later):
            after = wrap(after)
        for stage, wrap in reversed(staged):
            if stage == Stage.TOOL and later:
                tools = _Answered(wrap, tools, after)
            else:
                tools = wrap(tools)
        return tools

    def wrap_model(self, model: ModelPort) -> ModelPort:
        for wrap in reversed(self._hooks("wrap_model")):
            model = wrap(model)
        return model


class _Passed:
    """Whether a tool-stage wrapper passed this call on to the port under it."""

    on = False


_PASSED: ContextVar[_Passed] = ContextVar("tool_stage_passed")
_HELD: ContextVar[JsonValue | ToolFailure] = ContextVar("tool_stage_answer")


class _PassedOn(ToolPort):
    """The port under a tool-stage wrapper: notes that the call went on."""

    def __init__(self, inner: ToolPort):
        self.inner = inner

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        passed = _PASSED.get(None)
        if passed is not None:
            passed.on = True
        return await self.inner.run(call, ctx)


class _Held(ToolPort):
    """The bottom of the later stages' wrappers for an answered call: returns
    the answer, or raises its ToolFailure."""

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        held = _HELD.get()
        if isinstance(held, ToolFailure):
            raise held
        return held


class _Answered(ToolPort):
    """A tool-stage wrapper whose own answers pass through `after`: the later
    stages' wrappers over `_Held`. Context variables keep concurrent calls apart."""

    def __init__(self, wrap, inner: ToolPort, after: ToolPort):
        self.port, self.after = wrap(_PassedOn(inner)), after

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        passed = _Passed()
        token = _PASSED.set(passed)
        held: JsonValue | ToolFailure
        try:
            value = await self.port.run(call, ctx)
        except ToolFailure as failure:
            if passed.on:
                raise
            held = failure
        else:
            if passed.on:
                return value
            held = value
        finally:
            _PASSED.reset(token)
        answer = _HELD.set(held)
        try:
            return await self.after.run(call, ctx)
        finally:
            _HELD.reset(answer)


def compose(extensions: list[Extension]) -> Extension:
    # Pipeline is a composite with no single stage, so it lacks Extension.stage;
    # the K7 signature (prd.md) promises an Extension.
    return Pipeline(extensions)  # ty: ignore[invalid-explicit-return]
