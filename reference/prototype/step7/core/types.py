"""Core v2 data types. Imports no agent framework.

Changes from step 6 (driven by the review and the fan-out requirement):
  - every effect carries a stable effect_id; results come back keyed by it
  - RunAgent: a sub-agent is just another effect
  - model calls return a full ModelResult (finish reason, usage), not just a message
  - approvals are bound to the exact arguments via a hash
  - tool failures use an explicit taxonomy, including "unknown_outcome"
  - Msg keeps the provider's original blocks verbatim (lossless round trips)
"""
import hashlib
import json
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel


# ---- messages ---------------------------------------------------------------
class ToolCall(BaseModel):
    id: str
    name: str
    args: dict


class Msg(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = []
    tool_call_id: Optional[str] = None
    provider_raw: Optional[dict] = None      # original provider blocks (e.g. thinking + signature), never edited


class ToolSpec(BaseModel):
    name: str
    description: str
    input_schema: dict
    risk: Literal["read", "write", "irreversible"] = "read"
    requires_approval: bool = False
    idempotent: bool = True


# ---- model port contract ----------------------------------------------------
class ModelRequest(BaseModel):
    execution_id: str                         # stable across replays: "/<parent effects>/<effect_id>"
    messages: list[Msg]
    tools: list[ToolSpec] = []
    settings: dict = {}


class ModelResult(BaseModel):
    message: Msg
    finish_reason: Optional[str] = None       # "end_turn", "tool_use", "max_tokens", "refusal", ...
    usage: dict = {}
    response_id: Optional[str] = None


# ---- approvals --------------------------------------------------------------
def args_hash(tool: str, args: dict) -> str:
    return hashlib.sha256(json.dumps([tool, args], sort_keys=True).encode()).hexdigest()[:16]


class ApprovalRequest(BaseModel):
    approval_id: str
    target_call_id: str                       # the exact tool call being authorised
    tool: str
    args: dict
    args_hash: str
    reason: str = ""

    @classmethod
    def for_call(cls, approval_id: str, call: ToolCall, reason: str = "") -> "ApprovalRequest":
        return cls(approval_id=approval_id, target_call_id=call.id, tool=call.name, args=call.args,
                   args_hash=args_hash(call.name, call.args), reason=reason)


class Decision(BaseModel):
    approved: bool
    args_hash: str                            # must match the request, or the decision is stale
    approver: str = "unknown"
    message: Optional[str] = None


# ---- effects ----------------------------------------------------------------
class CallLLM(BaseModel):
    kind: Literal["llm"] = "llm"
    effect_id: str
    messages: list[Msg]
    tools: list[ToolSpec] = []


class CallTool(BaseModel):
    kind: Literal["tool"] = "tool"
    effect_id: str
    call: ToolCall


class AskHuman(BaseModel):
    kind: Literal["human"] = "human"
    effect_id: str
    request: ApprovalRequest


class RunAgent(BaseModel):
    kind: Literal["agent"] = "agent"
    effect_id: str
    agent: str                                # name in the agent registry
    task: str                                 # its own small input, not the parent's transcript
                                              # (its step budget is set where the agent is registered)


class Done(BaseModel):
    kind: Literal["done"] = "done"
    answer: str


Effect = Union[CallLLM, CallTool, AskHuman, RunAgent, Done]


class EffectResult(BaseModel):
    effect_id: str
    status: Literal["ok", "error", "unknown"] = "ok"
    value: Any = None
    error_kind: Optional[str] = None
    error: Optional[str] = None


# ---- tool failure taxonomy --------------------------------------------------
class ToolFailure(Exception):
    """Raised by tools. kind: invalid_args | retryable | permanent | unknown_outcome.

    unknown_outcome = the action may or may not have happened (e.g. a timeout on a payment):
    never blindly retried; the agent must reconcile with the external system.
    """
    KINDS = ("invalid_args", "retryable", "permanent", "unknown_outcome")

    def __init__(self, kind: str, message: str):
        assert kind in self.KINDS, kind
        super().__init__(message)
        self.kind = kind
