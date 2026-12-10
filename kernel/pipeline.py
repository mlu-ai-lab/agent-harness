from enum import IntEnum
from typing import Protocol

from pydantic import BaseModel, JsonValue

from kernel.effects import CallTool, SideEffect, ToolSpec
from kernel.ids import RunScope
from kernel.ports import ModelPort, ToolPort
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
    def wrap_tools(self, tools: ToolPort) -> ToolPort:
        for wrap in reversed(self._hooks("wrap_tools")):
            tools = wrap(tools)
        return tools

    def wrap_model(self, model: ModelPort) -> ModelPort:
        for wrap in reversed(self._hooks("wrap_model")):
            model = wrap(model)
        return model


def compose(extensions: list[Extension]) -> Extension:
    # Pipeline is a composite with no single stage, so it lacks Extension.stage;
    # the K7 signature (prd.md) promises an Extension.
    return Pipeline(extensions)  # ty: ignore[invalid-explicit-return]
