"""Shared host body for a model step, including accounting and reporting."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from functools import partial

from contract.charges import ModelAccounting
from contract.events import StepEvents
from kernel.brain import Brain
from kernel.control import ModelStopped, ReadStop, SaveStop, WaitStop, timeout
from kernel.effects import CallLLM, EffectResult, ModelFailure, Usage
from kernel.ids import RunScope
from kernel.observer import NO_OBSERVER, EffectContext, Observer
from kernel.pipeline import Extension, Pipeline
from kernel.ports import ChargedFailure, ModelPort, ModelRequest, ModelResult
from kernel.steps import EffectCall, direct_call


class ModelStep:
    """Dispatch a model step through the fixed pipeline and report its outcome."""

    def __init__(
        self,
        model: ModelPort,
        extensions: Sequence[Extension],
        observers: Observer | None = None,
        events: StepEvents | None = None,
        brain: Brain | None = None,
        *,
        effect_call: EffectCall = direct_call,
        accounting: ModelAccounting | None = None,
        read_stop: ReadStop | None = None,
        wait_stop: WaitStop | None = None,
        save_stop: SaveStop | None = None,
        replaying: bool = False,
    ):
        self.model = Pipeline(list(extensions)).wrap_model(model)
        self.observers = NO_OBSERVER if observers is None else observers
        self.effect_call = effect_call
        self.events = events
        self.brain = brain
        self.accounting = accounting
        self.read_stop, self.wait_stop, self.save_stop = read_stop, wait_stop, save_stop
        self.replaying = replaying

    async def run(
        self,
        effect: CallLLM,
        scope: RunScope,
        attempt: int,
    ) -> ModelResult:
        accounting = self.accounting
        if accounting is not None:
            attempt = accounting.next_attempt(effect, scope, attempt)
        watch = EffectContext.at(scope, attempt)
        self.observers.effect_started(watch, effect)
        request = ModelRequest(
            path=scope.path,
            messages=effect.messages,
            tools=effect.tools,
            settings=effect.settings,
        )

        def prepare() -> Callable[[], Awaitable[ModelResult]]:
            limit = self._timeout(effect)
            return partial(
                self.effect_call, watch, effect, partial(self._complete, request, limit)
            )

        try:
            if accounting is not None:
                result = await accounting.answer(effect, scope, request, prepare)
            else:
                reason = self.read_stop() if self.read_stop is not None else None
                if reason is not None:
                    raise ModelStopped(reason)
                result = await prepare()()
        except ModelFailure as failure:
            self._failed(watch, effect, failure)
            raise
        if self.events is not None and self.brain is not None:
            self.events.model_said(scope, self.brain, result.message)
        # The value the brain folds (kernel/batch.py), so observers see the same.
        value = EffectResult(
            effect_id=effect.effect_id, value=result.model_dump(mode="json")
        )
        self.observers.effect_finished(watch, effect, value, result.total_usage)
        return result

    def _timeout(self, effect: CallLLM) -> float | None:
        try:
            return None if self.replaying else timeout(effect.settings.get("timeout_s"))
        except ValueError as error:
            raise ModelFailure("permanent", str(error)) from error

    async def _complete(
        self, request: ModelRequest, limit: float | None
    ) -> ModelResult:
        if self.wait_stop is None and limit is None:
            return await self.model.complete(request)
        call = asyncio.create_task(self.model.complete(request))
        stop = (
            None if self.wait_stop is None else asyncio.ensure_future(self.wait_stop())
        )
        pending = [call] if stop is None else [call, stop]
        try:
            done, _ = await asyncio.wait(
                pending, timeout=limit, return_when=asyncio.FIRST_COMPLETED
            )
            if call in done and (stop is None or stop not in done):
                return call.result()
            reason = "timeout" if stop is None or stop not in done else stop.result()
            if self.save_stop is not None:
                reason = self.save_stop(reason)
            raise ModelStopped(reason)
        finally:
            for task in pending:
                if not task.done():
                    task.cancel()
                task.add_done_callback(_retrieve)

    def _failed(
        self, watch: EffectContext, effect: CallLLM, failure: ModelFailure
    ) -> None:
        value = (
            self.accounting.failure_data(failure)
            if self.accounting is not None
            else {"stop": failure.reason}
            if isinstance(failure, ModelStopped)
            else None
        )
        failed = EffectResult(
            effect_id=effect.effect_id,
            value=value,
            error_kind=failure.kind,
            error=str(failure),
        )
        usage = failure.lost if isinstance(failure, ChargedFailure) else Usage()
        self.observers.effect_finished(watch, effect, failed, usage)


def _retrieve(task: asyncio.Future) -> None:
    # A provider can take time to unwind after cancellation. Its late answer
    # cannot re-enter a step whose stopped outcome has already been saved.
    if not task.cancelled():
        task.exception()
