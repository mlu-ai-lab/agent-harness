"""Observers watch runs and effects and can never change them (invariant 18).

Hosts call `Observers`, the kernel's fan-out: it hands each observer its own
deep copy of every argument, so one that mutates what it receives changes
neither the run nor what the next observer sees, and drops any exception a
callback raises. Effect callbacks fire inside the effect's durable step, after
the step counts its attempt (ADR 0009), so a replayed finished step fires
nothing and a step re-entered after a crash reports its next attempt.
"""

import copy
import logging
from collections.abc import Mapping, Sequence
from typing import Protocol

from pydantic import BaseModel

from kernel.effects import ApprovalRequest, Decision, Effect, EffectResult
from kernel.ids import RunScope
from kernel.ports import RunStatus

_log = logging.getLogger(__name__)


class EffectContext(BaseModel):
    thread_id: str
    run_id: str
    path: tuple[str, ...]
    attempt: int

    @classmethod
    def at(cls, scope: RunScope, attempt: int) -> EffectContext:
        """The context of the step at `scope` on its `attempt`-th entry."""
        return cls(
            thread_id=scope.thread_id,
            run_id=scope.run_id,
            path=scope.path,
            attempt=attempt,
        )


class RunInfo(BaseModel):
    thread_id: str
    run_id: str
    agent: str


class Observer(Protocol):
    def run_started(self, run: RunInfo) -> None:
        raise NotImplementedError

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        raise NotImplementedError

    def effect_finished(
        self,
        ctx: EffectContext,
        effect: Effect,
        result: EffectResult,
        usage: Mapping[str, int],
    ) -> None:
        raise NotImplementedError

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        raise NotImplementedError

    def human_requested(self, ctx: EffectContext, request: ApprovalRequest) -> None:
        raise NotImplementedError

    def human_resolved(
        self, ctx: EffectContext, request: ApprovalRequest, decision: Decision
    ) -> None:
        raise NotImplementedError


class Observers(Observer):
    """Every observer behind one call: copies in, nothing out, errors dropped."""

    def __init__(self, observers: Sequence[Observer] = ()):
        self.observers = tuple(observers)

    def _each(self, callback: str, *args: object) -> None:
        for observer in self.observers:
            try:
                getattr(observer, callback)(*copy.deepcopy(args))
            except Exception:
                _log.warning(
                    "observer %r failed in %s", observer, callback, exc_info=True
                )

    def run_started(self, run: RunInfo) -> None:
        self._each("run_started", run)

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        self._each("effect_started", ctx, effect)

    def effect_finished(
        self,
        ctx: EffectContext,
        effect: Effect,
        result: EffectResult,
        usage: Mapping[str, int],
    ) -> None:
        self._each("effect_finished", ctx, effect, result, usage)

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        self._each("run_finished", run, outcome)

    def human_requested(self, ctx: EffectContext, request: ApprovalRequest) -> None:
        self._each("human_requested", ctx, request)

    def human_resolved(
        self, ctx: EffectContext, request: ApprovalRequest, decision: Decision
    ) -> None:
        self._each("human_resolved", ctx, request, decision)
