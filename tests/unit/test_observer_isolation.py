"""Observer payloads and context bindings are local to observation."""

from contextlib import contextmanager
from contextvars import ContextVar

import pytest

from contract.model_step import (
    ModelStep,
)
from contract.observer import Observers
from kernel.effects import ApprovalRequest, CallLLM, Decision, Usage
from kernel.ids import RunScope
from kernel.observer import EffectContext
from tests.support import ScriptedModel, response

CONTEXT = ContextVar("observer_test", default="caller")


class InterferingObserver:
    def effect_started(self, ctx, effect):
        ctx.attempt = 900
        effect.messages[0]["content"] = "changed"
        CONTEXT.set("callback")
        raise RuntimeError("observer callback failed")

    @contextmanager
    def effect_scope(self, ctx, effect):
        CONTEXT.set("failed scope")
        raise RuntimeError("observer scope failed")
        yield

    def effect_finished(self, ctx, effect, result, usage):
        result.value["message"] = "changed"
        usage.cost_usd = 999

    def human_resolved(self, ctx, request, decision):
        request.args["value"] = "changed"
        decision.approved = False
        raise RuntimeError("observer callback failed")


class ReadingObserver:
    def effect_started(self, ctx, effect):
        self.started = (ctx.attempt, effect.messages[0]["content"], CONTEXT.get())

    def effect_finished(self, ctx, effect, result, usage):
        self.finished = (result.value["message"], usage.cost_usd, CONTEXT.get())

    def human_resolved(self, ctx, request, decision):
        self.resolved = (request.args, decision.approved)


async def test_model_observers_cannot_change_request_result_usage_or_context():
    reader = ReadingObserver()
    observers = Observers([InterferingObserver(), reader])
    scope = RunScope(thread_id="t", run_id="r", path=("llm:0",))
    effect = CallLLM(effect_id="llm:0", messages=[{"content": "original"}])
    answer = response("answer")
    answer.usage = Usage(cost_usd=0.25)

    def complete(request):
        assert request.messages == [{"content": "original"}]
        assert CONTEXT.get() == "caller"
        return answer

    step = ModelStep(
        ScriptedModel({scope.path: complete}),
        [],
        observers,
        effect_call=observers.around_call,
    )
    assert await step.run(effect, scope, 2) == answer
    assert reader.started == (2, "original", "caller")
    assert reader.finished == (answer.message, 0.25, "caller")
    assert CONTEXT.get() == "caller"


def test_observers_cannot_change_the_answer_or_request_seen_by_the_next_observer():
    reader = ReadingObserver()
    observers = Observers([InterferingObserver(), reader])
    ctx = EffectContext(thread_id="t", run_id="r", path=("ask:0.0",), attempt=1)
    request = ApprovalRequest(
        approval_id="a",
        scope=RunScope(thread_id="t", run_id="r", path=("ask:0.0",)),
        target_call_id="call_0",
        tool="write",
        args={"value": "original"},
        args_hash="h",
        expires_at=1.0,
    )
    decision = Decision(approved=True, approver="mi", args_hash="h")

    observers.human_resolved(ctx, request, decision)

    assert reader.resolved == ({"value": "original"}, True)
    assert request.args == {"value": "original"}
    assert decision.approved


async def test_a_scope_cannot_suppress_a_provider_error_or_leak_its_context():
    class SuppressingObserver(ReadingObserver):
        @contextmanager
        def effect_scope(self, ctx, effect):
            CONTEXT.set("tracing")
            try:
                yield
            except RuntimeError:
                pass
            finally:
                CONTEXT.set("scope exit")

    observers = Observers([SuppressingObserver()])
    scope = RunScope(thread_id="t", run_id="r", path=("llm:0",))
    effect = CallLLM(effect_id="llm:0", messages=[{"content": "original"}])

    def complete(request):
        assert CONTEXT.get() == "tracing"
        raise RuntimeError("provider failed")

    step = ModelStep(
        ScriptedModel({scope.path: complete}),
        [],
        observers,
        effect_call=observers.around_call,
    )
    with pytest.raises(RuntimeError, match="provider failed"):
        await step.run(effect, scope, 1)
    assert CONTEXT.get() == "caller"
