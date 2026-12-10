from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, JsonValue, computed_field

from kernel.ids import RunScope

type ErrorKind = Literal["invalid_args", "retryable", "permanent", "unknown_outcome"]


class ToolSpec(BaseModel):
    name: str
    description: str
    input_schema: dict[str, JsonValue]
    risk: Literal["read", "write", "irreversible"] = "read"
    requires_approval: bool = False
    idempotent: bool = False
    timeout_s: float | None = None
    max_attempts: int = 1
    approval_ttl_s: int = 3600


class ToolCall(BaseModel):
    id: str
    name: str
    args: dict[str, JsonValue]


class CallLLM(BaseModel):
    kind: Literal["llm"] = "llm"
    effect_id: str
    messages: list[JsonValue]
    tools: list[ToolSpec] = Field(default_factory=list)
    settings: dict[str, JsonValue] = Field(default_factory=dict)


class CallTool(BaseModel):
    kind: Literal["tool"] = "tool"
    effect_id: str
    call: ToolCall


class SideEffect(BaseModel):
    path: tuple[str, ...]
    tool: str
    status: Literal["done", "unknown_outcome"]


class Usage(BaseModel):
    """One model call's tokens and cost, or a sum of them (K11, P5).

    `input` counts every input token, cache reads and writes included, as Pydantic
    AI and genai-prices count them. `cost_usd` is None when the model has no price.
    In a sum, one call with tokens and no price makes the cost unknown (None); the
    empty `Usage()`, the sum of no calls, adds nothing (ADR 0040).
    """

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    cost_usd: Decimal | None = None

    def __add__(self, other: Usage) -> Usage:
        if not isinstance(other, Usage):
            return NotImplemented
        if self.cost_usd is not None and other.cost_usd is not None:
            cost = self.cost_usd + other.cost_usd
        elif other == _EMPTY:
            cost = self.cost_usd
        elif self == _EMPTY:
            cost = other.cost_usd
        else:
            cost = None
        return Usage(
            input=self.input + other.input,
            output=self.output + other.output,
            cache_read=self.cache_read + other.cache_read,
            cache_write=self.cache_write + other.cache_write,
            cost_usd=cost,
        )


_EMPTY = Usage()


class AgentResult(BaseModel):
    status: Literal["done", "stopped", "failed"]
    answer: JsonValue
    steps: int
    error: str | None = None
    side_effects: list[SideEffect] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)  # this run's, sub-agents included


class ApprovalRequest(BaseModel):
    approval_id: str
    scope: RunScope
    target_call_id: str
    tool: str
    args: dict[str, JsonValue]
    args_hash: str
    reason: str = ""
    expires_at: float | None = None


class Decision(BaseModel):
    approved: bool
    args_hash: str
    approver: str
    message: str | None = None


class AskHuman(BaseModel):
    kind: Literal["human"] = "human"
    effect_id: str
    request: ApprovalRequest


class RunAgent(BaseModel):
    kind: Literal["agent"] = "agent"
    effect_id: str
    agent: str
    task: str


class Done(BaseModel):
    kind: Literal["done"] = "done"
    answer: JsonValue
    error: str | None = None  # set: the brain gave up and the run ends failed (A3)


type Effect = CallLLM | CallTool | AskHuman | RunAgent | Done


class EffectResult(BaseModel):
    effect_id: str
    value: JsonValue = None
    error_kind: ErrorKind | None = None
    error: str | None = None

    @computed_field
    @property
    def status(self) -> Literal["ok", "error", "unknown"]:
        """Derived from error_kind; never accepted as independent state."""
        if self.error_kind == "unknown_outcome":
            return "unknown"
        return "error" if self.error_kind is not None else "ok"


class ToolFailure(Exception):
    def __init__(self, kind: ErrorKind, message: str, *, nothing_sent: bool = False):
        super().__init__(message)
        self.kind: ErrorKind = kind
        self.nothing_sent = nothing_sent


class ModelFailure(Exception):
    def __init__(self, kind: Literal["retryable", "permanent"], message: str):
        super().__init__(message)
        self.kind = kind
