"""Tracing (P4, ADR 0047, ADR 0061): the one module that imports OpenTelemetry.

`OpenTelemetryObserver` writes the harness's spans to the tracer provider it is
given: `invoke_agent <agent>` per agent and sub-agent, `execute_tool <tool>` per
physical tool attempt, and the point spans `approval.requested` and
`approval.resolved`. Model `chat` spans come from Pydantic AI's instrumentation
in `PydanticAIModel(instrument=...)`; while a model step runs, the observer makes
its agent's span the current parent, and `HarnessSpanProcessor` copies the
step's `harness.*` attributes onto the spans started under it.

One trace per run, across pauses, kills, retries and workers: the host saves a
random trace id with the run and each agent's span id and start time in the
agent's version step, and hands them over through `AgentSpans` (`AgentSpan`).
Every child names its agent's saved span id as its parent, in whichever process
runs it; the agent's own span is emitted once, when the agent finishes, with
that id and start time, so no span stays open across a pause. A run that raised
(`RunErrors`) emits the spans of its agents still open, with an error. Effect
callbacks fire inside durable steps, so a replayed finished step emits nothing.

The observer changes the current context only inside `EffectScopes`, which the
step leaves however its call ends; the approval spans take the host's durable
times through `HumanWaits`, the question's once (ADR 0079).

Spans carry metadata only (names, ids, effect paths, attempts, models, token
usage, cost, status). `content=True` adds the task and answer of each agent,
each tool call's arguments and result, an approval's arguments, and, through
`TRACE_CONTENT`, the prompts and responses on the model spans of the calls it
watches (O2). `otlp_tracer_provider()` builds a provider that exports over
OTLP/HTTP to the endpoint the standard `OTEL_EXPORTER_OTLP_*` variables name
(Langfuse in development: `just langfuse`).

Langfuse needs no mapping of its own: it reads the GenAI attributes Pydantic AI
puts on model spans (`gen_ai.request.model`, token usage) and shows those spans
as generations.
"""

import json
import logging
from base64 import b64encode
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass
from typing import Any

from pydantic import JsonValue

from contract.erasure import (
    EraseStore,
    ErasureUnavailable,
    PendingErasure,
    RecheckStore,
)
from contract.extras import extra_imports
from contract.guardrails import Redactor
from contract.observer import (
    AgentSpan,
    AgentSpans,
    EffectScopes,
    HumanWaits,
    Observer,
    RunErrors,
    RunInfo,
    RunInputs,
)
from contract.real_data import origin
from contract.settings import load_settings
from contract.version import VersionStamp
from kernel.effects import (
    AgentResult,
    ApprovalRequest,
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
from kernel.ports import Finished, RunStatus
from ports.model import TRACE_CONTENT

with extra_imports("tracing"):
    from opentelemetry import context as otel_context
    from opentelemetry import trace
    from opentelemetry.context import Context
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace import Span, SpanProcessor, Tracer, TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.id_generator import IdGenerator
    from opentelemetry.trace import (
        NonRecordingSpan,
        SpanContext,
        SpanKind,
        Status,
        StatusCode,
        TraceFlags,
    )
    from opentelemetry.util.types import AttributeValue

_log = logging.getLogger(__name__)

SCOPE = "agent-harness"  # the instrumentation scope of the observer's spans

# The `harness.*` attributes of the model step running in this context, for
# `HarnessSpanProcessor` to copy onto the model spans started under it.
_STEP = otel_context.create_key("harness.step")

# The ids the observer's next span must have: an agent span allocated earlier.
_PINNED: ContextVar[tuple[int, int] | None] = ContextVar(
    "harness_pinned_ids", default=None
)

type Attributes = dict[str, AttributeValue]
type _Key = tuple[str, str, tuple[str, ...]]  # thread, run, effect path


@dataclass
class _Agent:
    span: AgentSpan
    stamp: VersionStamp
    sampled: bool


@dataclass
class _Ended:
    """How an agent ended: its answer, or the error its run raised."""

    answer: JsonValue = None
    status: str = "done"  # an `AgentResult` status, or "raised"
    error_type: str | None = None
    message: str | None = None


class OpenTelemetryObserver(
    Observer, RunInputs, AgentSpans, RunErrors, HumanWaits, EffectScopes
):
    """The harness's spans on `tracer_provider`; metadata only unless `content`."""

    @classmethod
    def configured(cls, provider: object | None = None) -> OpenTelemetryObserver | None:
        """Use the model's SDK provider or the application's global provider."""
        if provider is None:
            provider = trace.get_tracer_provider()
        return cls(provider) if isinstance(provider, TracerProvider) else None

    def __init__(
        self,
        tracer_provider: TracerProvider,
        *,
        content: bool = False,
        redactor: Redactor | None = None,  # runs over content before export (F6)
        erasure: EraseStore | None = None,
    ):
        self.erasure = erasure
        self.provider = tracer_provider
        self.content = content
        self.redactor = redactor
        # What model spans go through while content is on: the provider, or a
        # stand-in that redacts their content first (`TRACE_CONTENT`).
        self._content_provider: object = (
            tracer_provider
            if redactor is None
            else _RedactedContent(tracer_provider, redactor)
        )
        self.tracer = _pinnable(tracer_provider.get_tracer(SCOPE))
        self.agents: dict[_Key, _Agent] = {}  # each running agent's span and stamp
        self.tasks: dict[_Key, str] = {}  # with content: each agent's task
        self.tools: dict[tuple[_Key, int], trace.Span] = {}  # by key and attempt

    def erase_by_code(self, tenant_id: str, code: str) -> int | PendingErasure:
        if self.erasure is None or not self.provider.force_flush():
            raise ErasureUnavailable("The tracing backend could not prepare erasure")
        return self.erasure.erase_by_code(tenant_id, code)

    def recheck_by_code(self, tenant_id: str, code: str) -> int | PendingErasure:
        if (
            not isinstance(self.erasure, RecheckStore)
            or not self.provider.force_flush()
        ):
            return PendingErasure()
        return self.erasure.recheck_by_code(tenant_id, code)

    # Runs and agents

    def run_started(self, run: RunInfo) -> None:
        self._forget(run)  # a segment that raised or was killed left these

    def run_input(self, run: RunInfo, task: str, max_cost_usd: float | None) -> None:
        if self.content:
            self.tasks[(run.thread_id, run.run_id, ())] = task

    def agent_span(self, scope: RunScope, span: AgentSpan, stamp: VersionStamp) -> None:
        # The sampler's decision for the run's root, so that every process
        # samples a run's spans alike (every trace by default).
        decision = self.provider.sampler.should_sample(
            Context(), int(span.trace_id, 16), "invoke_agent"
        )
        self.agents[_key(scope)] = _Agent(span, stamp, decision.decision.is_sampled())

    def run_finished(self, run: RunInfo, outcome: RunStatus) -> None:
        """The root agent's span when the run finished; nothing when it paused."""
        try:
            if isinstance(outcome, Finished):
                result = outcome.result
                ended = _Ended(result.answer, result.status)
                self._agent_ended((run.thread_id, run.run_id, ()), run.agent, ended)
        finally:
            self._forget(run)

    def run_raised(self, run: RunInfo, error_type: str, message: str) -> None:
        """The span of every agent of the run still open here, the root's
        included, with the error the run raised; children first, while their
        parents' saved ids are still at hand."""
        try:
            mine = (run.thread_id, run.run_id)
            ended = _Ended(None, "raised", error_type, message)
            open_ = [k for k in self.agents if k[:2] == mine]
            for key in sorted(open_, key=lambda k: len(k[2]), reverse=True):
                name = run.agent if not key[2] else self.agents[key].stamp.agent
                self._agent_ended(key, name, ended)
        finally:
            self._forget(run)

    # Effects

    def effect_started(self, ctx: EffectContext, effect: Effect) -> None:
        key = _key(ctx)
        if isinstance(effect, CallTool):
            call = effect.call
            attributes: Attributes = {
                **_common(key),
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": call.name,
                "gen_ai.tool.call.id": call.id,
                "harness.attempt": ctx.attempt,
            }
            if self.content:
                attributes["gen_ai.tool.call.arguments"] = self._shown(_json(call.args))
            self.tools[(key, ctx.attempt)] = self.tracer.start_span(
                f"execute_tool {call.name}",
                context=self._parent(key),
                kind=SpanKind.INTERNAL,
                attributes=attributes,
            )
        elif isinstance(effect, RunAgent) and self.content:
            self.tasks[key] = effect.task

    @contextmanager
    def effect_scope(self, ctx: EffectContext, effect: Effect) -> Generator[None]:
        """While a tool runs, its span is current, so its own instrumentation
        nests there; while a model is called, its agent's span is, with the
        step's `harness.*` attributes for `HarnessSpanProcessor`."""
        key = _key(ctx)
        parent = self._parent(key)
        if isinstance(effect, CallTool):
            span = self.tools.get((key, ctx.attempt))
            current = (
                parent if span is None else trace.set_span_in_context(span, parent)
            )
        elif isinstance(effect, CallLLM):
            step = {**_common(key), "harness.attempt": ctx.attempt}
            current = otel_context.set_value(_STEP, step, parent)
        else:
            yield
            return
        attached = otel_context.attach(current)
        content = (
            TRACE_CONTENT.set((*TRACE_CONTENT.get(), self._content_provider))
            if self.content and isinstance(effect, CallLLM)
            else None
        )
        try:
            yield
        finally:
            if content is not None:
                TRACE_CONTENT.reset(content)
            otel_context.detach(attached)

    def effect_finished(
        self,
        ctx: EffectContext,
        effect: Effect,
        result: EffectResult,
        usage: Usage,
    ) -> None:
        key = _key(ctx)
        if isinstance(effect, RunAgent):
            ended = AgentResult.model_validate(result.value)
            self._agent_ended(key, effect.agent, _Ended(ended.answer, ended.status))
            return
        span = self.tools.pop((key, ctx.attempt), None)
        if span is not None:
            self._tool_ended(span, result)

    def _tool_ended(self, span: trace.Span, result: EffectResult) -> None:
        if result.error_kind is None:
            if self.content:
                shown = self._shown(_json(result.value))
                span.set_attribute("gen_ai.tool.call.result", shown)
        else:
            span.set_attribute("error.type", result.error_kind)
            shown = self._shown(result.error) if self.content else None
            span.set_status(Status(StatusCode.ERROR, shown or result.error_kind))
        span.end()

    # Human waits: the spans come from `HumanWaits`, at the host's times

    def human_requested(
        self, ctx: EffectContext, request: ApprovalRequest | Question
    ) -> None:
        pass  # every time the question is asked; `human_asked` only the first

    def human_resolved(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
    ) -> None:
        pass  # `human_answered` follows, with the time the answer arrived

    def human_asked(
        self, ctx: EffectContext, request: ApprovalRequest | Question, at: float
    ) -> None:
        attributes = self._approval(ctx, request)
        if isinstance(request, Question):  # F9: a question, not a gated call
            self._point("question.requested", _key(ctx), attributes, at)
            return
        if self.content:
            attributes["gen_ai.tool.call.arguments"] = self._shown(_json(request.args))
        self._point("approval.requested", _key(ctx), attributes, at)

    def human_answered(
        self,
        ctx: EffectContext,
        request: ApprovalRequest | Question,
        decision: Decision | Choice,
        at: float,
    ) -> None:
        attributes = self._approval(ctx, request)
        if isinstance(decision, Choice):  # what was answered stays out of traces
            attributes["harness.picked"] = decision.option_id is not None
            self._point("question.answered", _key(ctx), attributes, at)
            return
        attributes["harness.approved"] = decision.approved
        self._point("approval.resolved", _key(ctx), attributes, at)

    def _approval(
        self, ctx: EffectContext, request: ApprovalRequest | Question
    ) -> Attributes:
        if isinstance(request, Question):
            return {**_common(_key(ctx)), "harness.question_id": request.question_id}
        return {
            **_common(_key(ctx)),
            "gen_ai.tool.name": request.tool,
            "harness.approval_id": request.approval_id,
        }

    def _point(self, name: str, key: _Key, attributes: Attributes, at: float) -> None:
        moment = round(at * 1e9)  # nanoseconds, as OpenTelemetry counts
        parent = self._parent(key)
        span = self.tracer.start_span(
            name, context=parent, attributes=attributes, start_time=moment
        )
        span.end(end_time=moment)

    # Agent spans

    def _agent_ended(self, key: _Key, name: str, ended: _Ended) -> None:
        """Emit the agent's span once, with the id and start time its host saved."""
        agent = self.agents.pop(key, None)
        task = self.tasks.pop(key, None)
        attributes: Attributes = {
            **_common(key),
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": name,
        }
        if agent is not None:
            attributes["harness.prompt_hash"] = agent.stamp.prompt_hash
            attributes["harness.version_stamp"] = agent.stamp.model_dump_json()
        if ended.error_type is not None:
            attributes["error.type"] = ended.error_type
        if self.content:
            if task is not None:
                attributes["gen_ai.input.messages"] = self._shown(
                    _messages("user", task)
                )
            if ended.error_type is None:
                answer = _messages("assistant", ended.answer)
                attributes["gen_ai.output.messages"] = self._shown(answer)
        parent = self._parent(key) if key[2] else Context()
        if agent is None:
            if not key[2]:
                return  # a root this observer never saw start: no trace to join
            span = self.tracer.start_span(
                f"invoke_agent {name}", context=parent, attributes=attributes
            )  # a sub-agent that never started (no budget left) has no saved span
        else:
            with _pinned(agent.span):
                span = self.tracer.start_span(
                    f"invoke_agent {name}",
                    context=parent,
                    attributes=attributes,
                    start_time=agent.span.started_at,
                )
        if ended.error_type is not None:  # the message may quote arguments
            shown = self._shown(ended.message) if self.content else None
            span.set_status(Status(StatusCode.ERROR, shown or ended.error_type))
        elif ended.status != "done":
            span.set_status(Status(StatusCode.ERROR, f"agent {ended.status}"))
        span.end()

    def _shown(self, text: str | None) -> str | None:
        """Content as it may be exported: through the redactor, if any (F6)."""
        if text is None or self.redactor is None:
            return text
        return self.redactor.redact(text)

    def _parent(self, key: _Key) -> Context:
        """A context whose current span is the saved span of the agent that
        runs the effect at `key`; empty if this observer never saw it start."""
        thread, run, path = key
        agent = self.agents.get((thread, run, path[:-1]))
        if agent is None:
            return Context()
        span = agent.span
        flags = TraceFlags(TraceFlags.SAMPLED if agent.sampled else TraceFlags.DEFAULT)
        parent = SpanContext(
            int(span.trace_id, 16), int(span.span_id, 16), False, flags
        )
        return trace.set_span_in_context(NonRecordingSpan(parent), Context())

    def _forget(self, run: RunInfo) -> None:
        """Drop what this observer kept about the run's last segment."""
        mine = (run.thread_id, run.run_id)
        for table in (self.agents, self.tasks):
            for key in [k for k in table if k[:2] == mine]:
                del table[key]
        for step in [s for s in self.tools if s[0][:2] == mine]:
            del self.tools[step]  # a tool step that raised: never exported


class HarnessSpanProcessor(SpanProcessor):
    """Adds the running model step's `harness.*` attributes (thread id, run id,
    effect path, attempt) to every span started under it, such as Pydantic AI's
    `chat` spans; spans started anywhere else are left as they are."""

    def __init__(self) -> None:
        super().__init__()

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        try:
            step = otel_context.get_value(_STEP, parent_context)
            if isinstance(step, dict):
                span.set_attributes(step)
        except Exception:  # a tracer never breaks a run (invariant 18)
            _log.warning("HarnessSpanProcessor failed", exc_info=True)


def otlp_tracer_provider() -> TracerProvider:
    """A tracer provider that exports in batches over OTLP/HTTP, to the endpoint
    and with the headers the standard `OTEL_EXPORTER_OTLP_*` variables name, and
    samples as `OTEL_TRACES_SAMPLER` says (every trace by default), with a
    `HarnessSpanProcessor`. Keys come from the environment, never a file."""
    if load_settings().real_data:
        raise ValueError("Real-data mode requires a deployment trace adapter")
    provider = TracerProvider()
    provider.add_span_processor(HarnessSpanProcessor())
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    return provider


@contextmanager
def langfuse_observer(
    *,
    endpoint: str,
    public_key: str,
    secret_key: str,
    erasure: EraseStore | None = None,
) -> Generator[OpenTelemetryObserver]:
    """Send metadata to a deployment-owned Langfuse OTLP/HTTP endpoint."""
    import requests

    endpoint = origin(endpoint)
    if not endpoint.startswith("https://") or not public_key or not secret_key:
        raise ValueError("Set a private HTTPS Langfuse origin and project keys")

    session = requests.Session()
    session.trust_env = False
    token = b64encode(f"{public_key}:{secret_key}".encode()).decode("ascii")
    exporter = OTLPSpanExporter(
        endpoint=f"{endpoint}/api/public/otel/v1/traces",
        headers={"Authorization": f"Basic {token}"},
        session=session,
        timeout=10,
    )
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(exporter))
    try:
        yield OpenTelemetryObserver(provider, erasure=erasure)
    finally:
        provider.shutdown()


class _RedactedContent(trace.TracerProvider):
    """A stand-in for `stands_for` whose spans pass every string they are given
    (attributes, events, status descriptions, exception messages) through
    `redactor` first. The observer names it in `TRACE_CONTENT`, so the model
    spans of the calls it watches carry their content redacted (F6, P4)."""

    def __init__(self, stands_for: TracerProvider, redactor: Redactor):
        self.stands_for, self.redactor = stands_for, redactor

    def get_tracer(self, *args: Any, **kwargs: Any) -> trace.Tracer:
        return _RedactingTracer(
            self.stands_for.get_tracer(*args, **kwargs), self.redactor
        )


class _RedactingTracer(trace.Tracer):
    def __init__(self, inner: trace.Tracer, redactor: Redactor):
        self.inner, self.redactor = inner, redactor

    def start_span(  # the OpenTelemetry signature
        self,
        name: str,
        context: Context | None = None,
        kind: SpanKind = SpanKind.INTERNAL,
        attributes: Any = None,
        links: Any = None,
        start_time: int | None = None,
        record_exception: bool = True,
        set_status_on_exception: bool = True,
        *,
        _type: str | None = None,
        **_kwargs: Any,
    ) -> trace.Span:
        span = self.inner.start_span(
            name,
            context,
            kind,
            _redacted(attributes, self.redactor),
            links,
            start_time,
            record_exception,
            set_status_on_exception,
            _type=_type,
        )
        return _RedactingSpan(span, self.redactor)

    @contextmanager
    def start_as_current_span(  # the OpenTelemetry signature
        self,
        name: str,
        context: Context | None = None,
        kind: SpanKind = SpanKind.INTERNAL,
        attributes: Any = None,
        links: Any = None,
        start_time: int | None = None,
        record_exception: bool = True,
        set_status_on_exception: bool = True,
        end_on_exit: bool = True,
        *,
        _type: str | None = None,
        **_kwargs: Any,
    ) -> Generator[trace.Span]:
        span = self.start_span(
            name,
            context,
            kind,
            attributes,
            links,
            start_time,
            record_exception,
            set_status_on_exception,
            _type=_type,
        )
        with trace.use_span(
            span,
            end_on_exit=end_on_exit,
            record_exception=record_exception,
            set_status_on_exception=set_status_on_exception,
        ) as current:
            yield current


class _RedactingSpan(trace.Span):
    def __init__(self, inner: trace.Span, redactor: Redactor):
        self.inner, self.redactor = inner, redactor

    def __getattr__(self, name: str) -> Any:  # the SDK span's other readers
        return getattr(self.inner, name)

    def end(self, end_time: int | None = None) -> None:
        self.inner.end(end_time)

    def get_span_context(self) -> SpanContext:
        return self.inner.get_span_context()

    def is_recording(self) -> bool:
        return self.inner.is_recording()

    def update_name(self, name: str) -> None:
        self.inner.update_name(name)

    def set_attributes(self, attributes: Any) -> None:
        self.inner.set_attributes(_redacted(attributes, self.redactor))

    def set_attribute(self, key: str, value: Any) -> None:
        self.inner.set_attribute(key, _redacted(value, self.redactor))

    def add_event(
        self, name: str, attributes: Any = None, timestamp: int | None = None
    ) -> None:
        self.inner.add_event(name, _redacted(attributes, self.redactor), timestamp)

    def add_link(self, context: SpanContext, attributes: Any = None) -> None:
        self.inner.add_link(context, attributes)

    def set_status(
        self, status: Status | StatusCode, description: str | None = None
    ) -> None:
        if isinstance(status, Status):
            text = status.description
            status = Status(status.status_code, _redacted(text, self.redactor))
        self.inner.set_status(status, _redacted(description, self.redactor))

    def record_exception(
        self,
        exception: BaseException,
        attributes: Any = None,
        timestamp: int | None = None,
        escaped: bool = False,
    ) -> None:
        """The exception's type and message, redacted; no stack trace, whose
        frames could quote what it held."""
        event = {
            "exception.type": type(exception).__qualname__,
            "exception.message": str(exception),
            "exception.escaped": str(escaped),
            **(attributes or {}),
        }
        self.add_event("exception", event, timestamp)


def _redacted(value: Any, redactor: Redactor) -> Any:
    """Each string in an attribute value, a mapping or a sequence redacted."""
    if isinstance(value, str):
        return redactor.redact(value)
    if isinstance(value, Mapping):
        return {key: _redacted(item, redactor) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redacted(item, redactor) for item in value]
    return value


class _PinnedIds(IdGenerator):
    """A tracer's own id generator, except for a span the observer emits with
    ids its host allocated earlier."""

    def __init__(self, inner: IdGenerator):
        self.inner = inner

    def generate_span_id(self) -> int:
        pinned = _PINNED.get()
        return self.inner.generate_span_id() if pinned is None else pinned[1]

    def generate_trace_id(self) -> int:
        pinned = _PINNED.get()
        return self.inner.generate_trace_id() if pinned is None else pinned[0]

    def is_trace_id_random(self) -> bool:
        return True  # trace ids come from `secrets` (runtimes/wiring.py)


def _pinnable(tracer: trace.Tracer) -> trace.Tracer:
    """A private copy of `tracer` (the SDK's, cached per scope by its provider)
    that can emit spans with pinned ids; the provider's own tracer is left as it
    is, and a disabled provider's no-op tracer needs nothing."""
    if not isinstance(tracer, Tracer):
        return tracer
    mine = copy(tracer)
    mine.id_generator = _PinnedIds(tracer.id_generator)
    return mine


@contextmanager
def _pinned(span: AgentSpan) -> Generator[None]:
    token = _PINNED.set((int(span.trace_id, 16), int(span.span_id, 16)))
    try:
        yield
    finally:
        _PINNED.reset(token)


def _key(scope: RunScope | EffectContext) -> _Key:
    return (scope.thread_id, scope.run_id, tuple(scope.path))


def _common(key: _Key) -> Attributes:
    thread, run, path = key
    return {
        "harness.thread_id": thread,
        "harness.run_id": run,
        "harness.effect_path": list(path),
    }


def _json(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _messages(role: str, value: JsonValue) -> str:
    """One GenAI message (`gen_ai.input.messages` / `gen_ai.output.messages`)."""
    text = value if isinstance(value, str) else _json(value)
    return _json([{"role": role, "parts": [{"type": "text", "content": text}]}])


def cache_bust_event(
    span: object | None, provider: str, model: str, reason: str, missed_tokens: int
) -> None:
    """Report a cache warning on the provider call's current model span."""
    if not isinstance(span, trace.Span):
        return
    span.add_event(
        "harness.cache_bust",
        {
            "provider": provider,
            "model": model,
            "reason": reason,
            "missed_tokens": missed_tokens,
        },
    )
