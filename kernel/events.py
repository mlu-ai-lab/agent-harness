"""UI events: what the kernel and hosts tell the event sink, inside durable steps (C5).

The kernel reports what happened in its own terms: one fact per AG-UI event, named
by its AG-UI event type so any sink can filter on `event["type"]`, carrying run
data (effect paths, `ToolCall`, `EffectResult`, `ApprovalRequest`, segments).
`ports/agui.py` maps each fact to the AG-UI 1.0 event the outbox stores, ids
included. Message formats stay out (invariant 15): model text and the tool calls a
model made reach the kernel only through the brain's optional, pure `show` hook.

Every fact's key names the event, never the step that writes it: compact JSON
`[subject effect path, kind, qualifiers...]`, where the subject is the effect the
event is about and per-segment events add the segment. The outbox adds thread and
run id. A step that re-runs after a kill, a replayed agent loop, or a second
writer of the same event (the gate announcing a call its model step already
announced) writes the same key again, which changes nothing. The sink's `scope`
is the step that writes the event (its run scope), so a wrapped sink can tell
which step wrote what.

Where each event is written (the step is durable on LangGraphHost):
- run start, its end, or its pause: once per segment, by the host's run;
- `CUSTOM` `a2ui`, one per question and approval: the host's ask step, when
  it first emits the request, on every host (one that pauses and one that asks
  inline write the same stream); keyed by the request's id, so a resume that
  asks it again writes nothing new (F9, ADR 0110);
- `TEXT_MESSAGE_*` and the calls a model made (`TOOL_CALL_START/ARGS/END`): the
  model step, through `brain.show`;
- `TOOL_CALL_START/ARGS/END` again, as a no-op unless the brain shows nothing:
  the agent's loop (the kernel's gate) when it screens each call;
- `TOOL_CALL_RESULT`: the tool step after the whole tool pipeline (invariant 8:
  events come last), the sub-agent step for a delegation, or the agent's loop for
  results the kernel decides itself (rejections, denials);
- `SUBAGENT_STARTED`, and `SUBAGENT_FINISHED` (suspended) when it pauses: once per
  segment the sub-agent step runs in; `SUBAGENT_FINISHED` (success) or
  `SUBAGENT_ERROR`: once, when the sub-agent step ends;
- `CUSTOM` `skills_pinned`: the pin step.
"""

import json
from collections.abc import Awaitable, Callable, Sequence

from pydantic import BaseModel, Field, JsonValue

from kernel.approval import request_id
from kernel.brain import Brain, Pins
from kernel.effects import (
    AgentResult,
    ApprovalRequest,
    CallTool,
    EffectResult,
    Question,
    RunAgent,
    ToolCall,
)
from kernel.ids import RunScope, child_path
from kernel.ports import EventSink


class ShownCall(BaseModel):
    """A tool call a model made, and the effect the brain turns it into."""

    effect_id: str  # the CallTool's or RunAgent's effect id in the next batch
    call: ToolCall


class Shown(BaseModel):
    """One model message as a UI shows it, read by the brain that owns its format.

    An optional, pure `show(effect_id, message) -> Shown` on a brain describes the
    message its model step returned (`effect_id` is that step's id). Each call it
    lists must become the effect it names, so its result lands on the call a UI
    saw; a call that becomes nothing (a final answer) belongs in `text` instead.
    A call to one of the brain's `delegates` is shown as the delegation it starts.
    """

    text: str = ""
    calls: list[ShownCall] = Field(default_factory=list)


def event_key(path: Sequence[str], kind: str, *qualifiers: JsonValue) -> str:
    """Compact JSON `[path, kind, qualifiers...]`: one event of one run, unambiguous."""
    return json.dumps(
        [list(path), kind, *qualifiers], separators=(",", ":"), ensure_ascii=False
    )


type Keep = Callable[
    [RunScope, Callable[[], Awaitable[JsonValue]]], Awaitable[JsonValue]
]


class Events:
    """Writes the kernel's UI facts to an optional sink; with none, does nothing.

    `keep` is a durable host's way to save a model step's outcome before any event
    about it is written: `keep(scope, first)` runs `first` and saves what it
    returns, and a step that runs again gets that saved value back without
    running `first`. A model step killed after writing events runs again and a
    live model may answer differently; keeping the first means the stream and
    the brain both see the one the stream already shows. Tool steps don't use
    it: the ledger decides a replay's outcome.
    """

    def __init__(self, sink: EventSink | None, keep: Keep | None = None):
        self.sink, self.keep = sink, keep

    async def kept[M: BaseModel](
        self,
        scope: RunScope,
        first: Callable[[], Awaitable[M]],
        parse: Callable[[JsonValue], M],
    ) -> M:
        """The step's outcome as first saved, before events about it are written:
        `first()` the first time, the value it saved (through `parse`) after."""
        if self.sink is None or self.keep is None:
            return await first()

        async def saved() -> JsonValue:
            return (await first()).model_dump(mode="json")

        return parse(await self.keep(scope, saved))

    def _emit(
        self,
        scope: RunScope,
        key: str,
        kind: str,
        subject: Sequence[str],
        **fact: JsonValue,
    ) -> None:
        if self.sink is not None:
            event: dict[str, JsonValue] = {"type": kind, "path": list(subject), **fact}
            self.sink.emit(scope, key, event)

    # The run: `scope` is the run's scope (empty path); once per segment.

    def run_started(self, scope: RunScope, segment: int) -> None:
        key = event_key((), "RUN_STARTED", segment)
        self._emit(scope, key, "RUN_STARTED", (), segment=segment)

    def run_finished(self, scope: RunScope, segment: int, result: AgentResult) -> None:
        key = event_key((), "RUN_FINISHED", segment)  # one end per segment
        data = result.model_dump(mode="json")
        self._emit(scope, key, "RUN_FINISHED", (), segment=segment, result=data)

    def run_paused(
        self,
        scope: RunScope,
        segment: int,
        requests: Sequence[ApprovalRequest | Question],
    ) -> None:
        key = event_key((), "RUN_FINISHED", segment)
        asked: list[JsonValue] = [r.model_dump(mode="json") for r in requests]
        self._emit(scope, key, "RUN_FINISHED", (), segment=segment, interrupts=asked)

    # A host's ask step: `scope` is the step's scope.

    def asked(self, scope: RunScope, request: ApprovalRequest | Question) -> None:
        """`CUSTOM` `a2ui` for one request as first emitted: the sink renders its
        `request` as a card (F9). Once per request id per run."""
        path = request.scope.path
        key = event_key(path, "CUSTOM", "a2ui", request_id(request))
        card = request.model_dump(mode="json")
        self._emit(scope, key, "CUSTOM", path, name="a2ui", request=card)

    # A model step: `scope` is the step's scope.

    def model_said(self, scope: RunScope, brain: Brain, message: JsonValue) -> None:
        """Text and calls of the model's message, as the brain shows them."""
        show = getattr(brain, "show", None)
        if show is None or self.sink is None:
            return
        shown = Shown.model_validate(show(scope.path[-1], message))
        if shown.text:
            for kind, fact in (
                ("TEXT_MESSAGE_START", {}),
                ("TEXT_MESSAGE_CONTENT", {"delta": shown.text}),
                ("TEXT_MESSAGE_END", {}),
            ):
                self._emit(scope, event_key(scope.path, kind), kind, scope.path, **fact)
        agent = scope.path[:-1]
        for item in shown.calls:
            delegate = item.call.name in brain.delegates
            self.announce(
                scope,
                child_path(agent, item.effect_id),
                None if delegate else item.call.id,
                item.call.name,
                item.call.args,
            )

    # Tool calls and delegations: `path` is the call's own effect path.

    def announce(
        self,
        scope: RunScope,
        path: Sequence[str],
        call_id: str | None,
        name: str,
        args: dict[str, JsonValue],
    ) -> None:
        """`TOOL_CALL_START/ARGS/END` for one call; `call_id` None for a delegation."""
        key = event_key(path, "TOOL_CALL_START")
        self._emit(scope, key, "TOOL_CALL_START", path, call_id=call_id, name=name)
        key = event_key(path, "TOOL_CALL_ARGS")
        self._emit(scope, key, "TOOL_CALL_ARGS", path, call_id=call_id, args=args)
        key = event_key(path, "TOOL_CALL_END")
        self._emit(scope, key, "TOOL_CALL_END", path, call_id=call_id)

    def announce_effect(
        self, scope: RunScope, path: Sequence[str], effect: CallTool | RunAgent
    ) -> None:
        """Announce a call from its effect alone, for brains that show nothing."""
        if isinstance(effect, CallTool):
            call = effect.call
            self.announce(scope, path, call.id, call.name, call.args)
        else:
            self.announce(scope, path, None, effect.agent, {"task": effect.task})

    def result(
        self,
        scope: RunScope,
        path: Sequence[str],
        call_id: str | None,
        result: EffectResult,
    ) -> None:
        """`TOOL_CALL_RESULT`: once per call per run."""
        key = event_key(path, "TOOL_CALL_RESULT")
        data = result.model_dump(mode="json")
        self._emit(scope, key, "TOOL_CALL_RESULT", path, call_id=call_id, result=data)

    # A sub-agent step: `scope` is the sub-agent's scope (its path ends in its id).

    def subagent_started(self, scope: RunScope, effect: RunAgent, segment: int) -> None:
        key = event_key(scope.path, "SUBAGENT_STARTED", segment)
        self._emit(
            scope,
            key,
            "SUBAGENT_STARTED",
            scope.path,
            segment=segment,
            agent=effect.agent,
            task=effect.task,
        )

    def subagent_suspended(
        self, scope: RunScope, segment: int, approval_ids: Sequence[str]
    ) -> None:
        """The sub-agent's segment ends in a pause; `approval_ids` are its own."""
        key = event_key(scope.path, "SUBAGENT_FINISHED", "suspended", segment)
        self._emit(
            scope,
            key,
            "SUBAGENT_FINISHED",
            scope.path,
            segment=segment,
            approval_ids=list(approval_ids),
        )

    def subagent_ended(self, scope: RunScope, outcome: EffectResult) -> None:
        """Success (or an error for a stopped or failed child), then the call's result."""
        result = AgentResult.model_validate(outcome.value)
        kind = "SUBAGENT_FINISHED" if result.status == "done" else "SUBAGENT_ERROR"
        key = event_key(scope.path, "SUBAGENT_FINISHED", "ended")
        self._emit(scope, key, kind, scope.path, result=result.model_dump(mode="json"))
        self.result(scope, scope.path, None, outcome)

    # A pin step: `scope` is the pin step's scope (`<agent path>/pin`).

    def pinned(self, scope: RunScope, pins: Pins) -> None:
        """`CUSTOM` `skills_pinned` with each pinned skill's version; none if empty."""
        if not pins.skills:
            return
        versions: dict[str, JsonValue] = {
            name: {"version": pin.version, "trusted": pin.trusted}
            for name, pin in pins.skills.items()
        }
        key = event_key(scope.path, "CUSTOM", "skills_pinned")
        self._emit(
            scope, key, "CUSTOM", scope.path, name="skills_pinned", value=versions
        )
