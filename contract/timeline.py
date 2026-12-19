"""The run timeline (S8, #51, ADR 0122): what the inspector shows, written as runs go.

`TimelineObserver` is an observer (invariant 18): it only watches, and notes
each fact the inspector needs as a row of the `Timeline` store, keyed by
(thread, run, effect path, kind), in the order they first happened:

- `started`, `finished`: each model call, tool call and sub-agent step as it
  starts (its kind, a tool's name and arguments hash, the attempt) and ends (its
  status, a model call's usage and lost-call charge, K11). The latest attempt's
  fact replaces the one before, so a step shows how many attempts it took.
- `agent`: each agent's version stamp, span and the run's trace id, from
  `AgentSpans` (K9, P4).
- `asked`, `answered`, `stale`: each question, when it was asked, who answered
  it and when, from `HumanWaits` (C2, F9).

Effect callbacks fire inside the effect's durable step and a replayed finished
step fires nothing, so the timeline holds each step once, as it ran. Neither the
plain host nor the outbox keeps stamps, trace ids or the times of an answer, and
the effect paths the outbox's UI ids carry are the AG-UI mapping's business, so
the inspector reads its facts from here rather than piece them together.
"""

import time
from typing import Literal, Protocol

from pydantic import BaseModel, JsonValue

from contract.observer import (
    AgentSpan,
    AgentSpans,
    HumanWaits,
    Observer,
    RunInfo,
)
from contract.version import VersionStamp
from kernel.approval import args_hash
from kernel.effects import (
    ApprovalRequest,
    AskHuman,
    CallLLM,
    CallTool,
    Choice,
    Decision,
    Effect,
    EffectResult,
    Question,
    RunAgent,
    Usage,
)
from kernel.ids import RunScope
from kernel.observer import EffectContext
from kernel.ports import RunStatus

type Kind = Literal["started", "finished", "agent", "asked", "answered", "stale"]


class Fact(BaseModel):
    """One timeline row: what happened at one effect path of one run."""

    seq: int  # the order facts were first noted in
    run_id: str
    path: tuple[str, ...]
    kind: Kind
    fact: dict[str, JsonValue]


class Timeline(Protocol):
    def note(
        self, scope: RunScope, kind: Kind, fact: dict[str, JsonValue], *, first: bool
    ) -> None:
        """Note `fact` at `scope`: kept as first noted when `first`, else the
        latest replaces it (keeping its place in the order)."""
        raise NotImplementedError

    def facts(self, thread_id: str, *, tenant_id: str | None = None) -> list[Fact]:
        """The thread's facts in the order first noted; only rows of
        `tenant_id` when given (S3)."""
        raise NotImplementedError


class TimelineObserver(Observer, AgentSpans, HumanWaits):
    """Notes each run's steps, stamps and questions in a `Timeline` store."""

    def __init__(self, store: Timeline):
        self.store = store

    def run_started(self, run: RunInfo) -> None:
        pass

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        pass

    def human_requested(
        self, ctx: EffectContext, request: ApprovalRequest | Question
    ) -> None:
        pass

    def human_resolved(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
    ) -> None:
        pass

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        fact: dict[str, JsonValue]
        if isinstance(effect, CallLLM):
            fact = {"kind": "llm"}
        elif isinstance(effect, CallTool):
            call = effect.call
            fact = {
                "kind": "tool",
                "tool": call.name,
                "args_hash": args_hash(call.name, call.args),
            }
        elif isinstance(effect, RunAgent):
            fact = {"kind": "agent", "agent": effect.agent}
        else:  # a question: noted when it is asked and answered
            return
        fact |= {"attempt": ctx.attempt, "at": time.time()}
        self.store.note(_scope(ctx), "started", fact, first=False)

    def effect_finished(
        self, ctx: EffectContext, effect: Effect, result: EffectResult, usage: Usage
    ) -> None:
        if isinstance(effect, AskHuman):
            if result.error_kind is not None:  # expired, or answered for other args
                fact: dict[str, JsonValue] = {"error": result.error, "at": time.time()}
                self.store.note(_scope(ctx), "stale", fact, first=True)
            return
        value = result.value if isinstance(result.value, dict) else {}
        status = result.error_kind or "ok"
        if isinstance(effect, RunAgent):  # the child's own status
            status = str(value.get("status") or status)
        fact = {"status": status, "attempt": ctx.attempt, "at": time.time()}
        if isinstance(effect, CallLLM):
            fact["usage"] = usage.model_dump(mode="json")  # with any lost calls
            lost = value.get("lost")
            fact["lost"] = lost if isinstance(lost, dict) else None
        self.store.note(_scope(ctx), "finished", fact, first=False)

    def agent_span(self, scope: RunScope, span: AgentSpan, stamp: VersionStamp) -> None:
        fact: dict[str, JsonValue] = {
            "trace_id": span.trace_id,
            "span_id": span.span_id,
            "stamp": stamp.model_dump(mode="json"),
        }
        self.store.note(scope, "agent", fact, first=True)

    def human_asked(
        self, ctx: EffectContext, request: ApprovalRequest | Question, at: float
    ) -> None:
        fact: dict[str, JsonValue]
        if isinstance(request, Question):  # F9: a question, not an approval
            fact = {"question": True, "id": request.question_id, "text": request.text}
        else:
            fact = {
                "id": request.approval_id,
                "tool": request.tool,
                "args_hash": request.args_hash,
            }
        self.store.note(_scope(ctx), "asked", fact | {"at": at}, first=True)

    def human_answered(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
        at: float,
    ) -> None:
        fact: dict[str, JsonValue]
        if isinstance(decision, Choice):
            fact = {
                "answer": decision.option_id or decision.text,
                "note": decision.note,
                "answerer": decision.answerer,
            }
        else:
            fact = {
                "approved": decision.approved,
                "approver": decision.approver,
                "message": decision.message,
            }
        self.store.note(_scope(ctx), "answered", fact | {"at": at}, first=True)


def _scope(ctx: EffectContext) -> RunScope:
    return RunScope(thread_id=ctx.thread_id, run_id=ctx.run_id, path=ctx.path)
