"""AG-UI 1.0 over the outbox: the only module that imports `ag_ui` (invariant 1).

`AgUiSink` maps each UI fact (`contract/events.py`) to one AG-UI event,
validated by the `ag-ui-protocol` models and stored, serialised, through the
outbox under the fact's key. The ids a UI sees are derived from the run scope, so
they are the same on every replay:

- `runId`: `<run_id>.<segment>`, one AG-UI run per segment (C5).
- `toolCallId`: `<run_id>/<effect path>/<model call id>` for a tool call (the model's
  id alone repeats across turns and agents); `<run_id>/<effect path>` for a
  delegation, which carries no model call id.
- `subagentRunId`: `<run_id>/<sub-agent path>`, the same in every segment the
  invocation runs in; a delegation's call and the invocation it starts share it.
- `messageId`: `<run_id>/<model step path>`; a tool result's is `<toolCallId>/result`.
  A tool call has no `parentMessageId`: R1 compares hosts' streams with every
  runtime-generated id normalised but that one, and it is optional in AG-UI.
- `Interrupt.id`: the approval id (`<tool effect path>/ask:<n>`), or a
  question's id (the same form, under the asking call's path), which is what
  `Host.resume` keys answers by.

Each request in a pause also leaves as a `CUSTOM` event named `a2ui` whose value
is `to_a2ui(request)` (F9, ADR 0110), the card any A2UI client can draw.
"""

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, JsonValue, TypeAdapter

from contract.extras import extra_imports
from contract.outbox import Outbox
from kernel.effects import (
    AgentResult,
    ApprovalRequest,
    Choice,
    Decision,
    EffectResult,
    Question,
)
from kernel.ids import RunScope
from kernel.ports import EventSink
from ports.a2ui import to_a2ui

with extra_imports("ui"):
    from ag_ui.core import (
        CustomEvent,
        Interrupt,
        ResumeEntry,
        RunFinishedEvent,
        RunFinishedInterruptOutcome,
        RunFinishedSuccessOutcome,
        RunStartedEvent,
        SubagentErrorEvent,
        SubagentFinishedEvent,
        SubagentFinishedSuccessOutcome,
        SubagentFinishedSuspendedOutcome,
        SubagentStartedEvent,
        TextMessageContentEvent,
        TextMessageEndEvent,
        TextMessageStartEvent,
        Tool,
        ToolCallArgsEvent,
        ToolCallEndEvent,
        ToolCallResultEvent,
        ToolCallStartEvent,
        ToolMessage,
    )

REASON = "tool_approval"
QUESTION = "question"  # a question's interrupt reason (F9)


class FrontendToolsPendingImplementation(NotImplementedError):
    """The AG-UI frontend-tool adapter is still a T0 stub."""


def frontend_tool_offers(tools: Sequence[dict[str, JsonValue]]) -> list[Tool]:
    raise FrontendToolsPendingImplementation("frontend tool offers")


def frontend_tool_results(
    messages: Sequence[dict[str, JsonValue]],
) -> list[ToolMessage]:
    raise FrontendToolsPendingImplementation("frontend tool results")


def _join(run_id: str, path: Sequence[str]) -> str:
    return "/".join([run_id, *path])


def tool_call_id(run_id: str, path: Sequence[str], call_id: str | None) -> str:
    """A call's id: unique per run because the effect path is, and per thread with it."""
    return _join(run_id, path) if call_id is None else _join(run_id, [*path, call_id])


def subagent_run_id(run_id: str, agent_path: Sequence[str]) -> str | None:
    """The sub-agent invocation at `agent_path`; None for the root agent."""
    return _join(run_id, agent_path) if agent_path else None


class AgUiSink(EventSink):
    def __init__(self, outbox: Outbox):
        self.outbox = outbox

    def emit(self, scope: RunScope, key: str, event: dict[str, JsonValue]) -> None:
        """Map one kernel fact to its AG-UI event and store it once under `key`."""
        mapped = _MAPPING[str(event["type"])](scope.run_id, scope.thread_id, event)
        self.outbox.emit(scope, key, mapped.model_dump(mode="json", by_alias=True))


def to_interrupt(request: ApprovalRequest | Question) -> dict[str, JsonValue]:
    """An approval request or a question (F9) as an AG-UI `Interrupt` (C2): one per
    open request.

    Its `toolCallId` is the stream's id for the gated call, and `metadata` carries
    the tool, arguments and their hash, which a resume's payload must echo. A
    question's interrupt has reason `question`, its text as the message, a
    `Choice` as the response schema and the question's data as `metadata`; it
    names no tool call, since the brain answers `ask_user` itself.
    """
    run_id, path = request.scope.run_id, request.scope.path
    expires = request.expires_at
    expires_at = None if expires is None else _iso(expires)
    if isinstance(request, Question):
        question = Interrupt(
            id=request.question_id,
            reason=QUESTION,
            message=request.text,
            subagent_run_id=subagent_run_id(run_id, path[:-1]),
            response_schema=Choice.model_json_schema(),
            expires_at=expires_at,
            metadata=request.model_dump(
                mode="json", include={"options", "recommended", "qualities", "scores"}
            ),
        )
        return question.model_dump(mode="json", by_alias=True)
    interrupt = Interrupt(
        id=request.approval_id,
        reason=REASON,
        message=request.reason or None,
        tool_call_id=tool_call_id(run_id, path, request.target_call_id),
        subagent_run_id=subagent_run_id(run_id, path[:-1]),
        response_schema=Decision.model_json_schema(),
        expires_at=expires_at,
        metadata={
            "tool": request.tool,
            "args": request.args,
            "args_hash": request.args_hash,
        },
    )
    return interrupt.model_dump(mode="json", by_alias=True)


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat()


def decision_from_resume(entry: dict[str, JsonValue]) -> Decision:
    """An AG-UI `ResumeEntry` as our `Decision` (C2).

    `resolved` needs the payload of a typed `Decision` (`approved`, `args_hash`,
    `approver`, optional `message`), validated strictly; anything else raises.
    `cancelled` is a denial whatever the payload says. A denial still counts only
    with the hash the human saw (invariant 7), so a cancel whose payload has none
    is stale and asked again: a UI echoes `metadata.args_hash` from the interrupt.
    """
    resume = ResumeEntry.model_validate(entry)
    payload = resume.payload if isinstance(resume.payload, dict) else {}
    if resume.status == "resolved":
        fields = ("approved", "args_hash", "approver", "message")
        return Decision.model_validate(
            {k: payload[k] for k in fields if k in payload}, strict=True
        )
    args_hash, approver, message = (
        payload.get(k) for k in ("args_hash", "approver", "message")
    )
    return Decision(
        approved=False,
        args_hash=args_hash if isinstance(args_hash, str) else "",
        approver=approver if isinstance(approver, str) else "cancelled",
        message=message if isinstance(message, str) else "cancelled",
    )


# Facts to AG-UI events. Each mapper gets (run id, thread id, fact).

_REQUEST: TypeAdapter[ApprovalRequest | Question] = TypeAdapter(
    ApprovalRequest | Question
)

type _Mapper = Callable[[str, str, dict[str, Any]], BaseModel]


def _path(fact: dict[str, Any]) -> list[str]:
    return list(fact["path"])


def _owner(run_id: str, fact: dict[str, Any]) -> str | None:
    """The sub-agent an event inside one belongs to: the subject's enclosing agent."""
    return subagent_run_id(run_id, _path(fact)[:-1])


def _call(run_id: str, fact: dict[str, Any]) -> str:
    return tool_call_id(run_id, _path(fact), fact["call_id"])


def _run(run_id: str, fact: dict[str, Any]) -> str:
    return f"{run_id}.{fact['segment']}"


def _run_finished(run_id: str, thread_id: str, fact: dict[str, Any]) -> BaseModel:
    if "pending_client_calls" in fact:
        raise FrontendToolsPendingImplementation("frontend tool segment completion")
    if "interrupts" in fact:
        requests = [_REQUEST.validate_python(r) for r in fact["interrupts"]]
        outcome = RunFinishedInterruptOutcome(
            interrupts=[Interrupt.model_validate(to_interrupt(r)) for r in requests]
        )
        return RunFinishedEvent(
            thread_id=thread_id, run_id=_run(run_id, fact), outcome=outcome
        )
    return RunFinishedEvent(
        thread_id=thread_id,
        run_id=_run(run_id, fact),
        result=fact["result"],
        outcome=RunFinishedSuccessOutcome(),
    )


def _content(result: EffectResult, delegation: bool) -> str:
    """What the call returned, as text: a delegation's answer, or the error."""
    if result.error_kind is not None:
        return f"{result.error_kind}: {result.error}"
    value = result.value
    if delegation:
        value = AgentResult.model_validate(value).answer
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _tool_result(run_id: str, thread_id: str, fact: dict[str, Any]) -> BaseModel:
    call = _call(run_id, fact)
    result = EffectResult.model_validate(fact["result"])
    return ToolCallResultEvent(
        message_id=call + "/result",
        tool_call_id=call,
        content=_content(result, fact["call_id"] is None),
        role="tool",
        subagent_run_id=_owner(run_id, fact),
    )


def _subagent_finished(run_id: str, thread_id: str, fact: dict[str, Any]) -> BaseModel:
    child = _join(run_id, _path(fact))
    if "approval_ids" in fact:
        outcome = SubagentFinishedSuspendedOutcome(interrupt_ids=fact["approval_ids"])
        return SubagentFinishedEvent(subagent_run_id=child, outcome=outcome)
    result = AgentResult.model_validate(fact["result"])
    return SubagentFinishedEvent(
        subagent_run_id=child,
        result=result.answer,
        outcome=SubagentFinishedSuccessOutcome(),
    )


def _subagent_error(run_id: str, thread_id: str, fact: dict[str, Any]) -> BaseModel:
    result = AgentResult.model_validate(fact["result"])
    return SubagentErrorEvent(
        subagent_run_id=_join(run_id, _path(fact)),
        message=result.error or f"sub-agent {result.status}",
        code=result.status,
    )


_MAPPING: dict[str, _Mapper] = {
    "RUN_STARTED": lambda run, thread, fact: RunStartedEvent(
        thread_id=thread, run_id=_run(run, fact)
    ),
    "RUN_FINISHED": _run_finished,
    "TEXT_MESSAGE_START": lambda run, thread, fact: TextMessageStartEvent(
        message_id=_join(run, _path(fact)),
        role="assistant",
        subagent_run_id=_owner(run, fact),
    ),
    "TEXT_MESSAGE_CONTENT": lambda run, thread, fact: TextMessageContentEvent(
        message_id=_join(run, _path(fact)),
        delta=fact["delta"],
        subagent_run_id=_owner(run, fact),
    ),
    "TEXT_MESSAGE_END": lambda run, thread, fact: TextMessageEndEvent(
        message_id=_join(run, _path(fact)), subagent_run_id=_owner(run, fact)
    ),
    "TOOL_CALL_START": lambda run, thread, fact: ToolCallStartEvent(
        tool_call_id=_call(run, fact),
        tool_call_name=fact["name"],
        subagent_run_id=_owner(run, fact),
    ),
    "TOOL_CALL_ARGS": lambda run, thread, fact: ToolCallArgsEvent(
        tool_call_id=_call(run, fact),
        delta=json.dumps(fact["args"], ensure_ascii=False),
        subagent_run_id=_owner(run, fact),
    ),
    "TOOL_CALL_END": lambda run, thread, fact: ToolCallEndEvent(
        tool_call_id=_call(run, fact), subagent_run_id=_owner(run, fact)
    ),
    "TOOL_CALL_RESULT": _tool_result,
    "SUBAGENT_STARTED": lambda run, thread, fact: SubagentStartedEvent(
        subagent_run_id=_join(run, _path(fact)),
        name=fact["agent"],
        description=fact["task"],
        parent_subagent_run_id=_owner(run, fact),
        parent_tool_call_id=tool_call_id(run, _path(fact), None),
    ),
    "SUBAGENT_FINISHED": _subagent_finished,
    "SUBAGENT_ERROR": _subagent_error,
    "CUSTOM": lambda run, thread, fact: CustomEvent(
        name=fact["name"], value=_custom(fact), subagent_run_id=_owner(run, fact)
    ),
}


def _custom(fact: dict[str, Any]) -> Any:
    """A custom event's value: a paused request's A2UI card (F9), or as given."""
    if "request" in fact:
        return to_a2ui(_REQUEST.validate_python(fact["request"]))
    return fact["value"]
