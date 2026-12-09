"""A reusable tool-loop brain (A1): model → pending tool calls → one batch → model.

Pure: no I/O, no clock, no randomness (invariant 2). Messages (`Msg`) are this
module's format; the kernel carries them as opaque JSON (invariant 15).

Each model turn's tool calls become one batch, numbered by their position in the
model's message: a call to a delegate tool is a `RunAgent` (`agent:<turn>.<i>`),
every other call a `CallTool` (`tool:<turn>.<i>`), unknown names included, since
the kernel answers those (K7). The brain answers two kinds of call itself, as
they become no effect: `final_answer`, and a delegate call without a task string.

The run ends with a `final_answer` call or a reply with no tool calls. A final
answer that comes with other calls waits for them: if every one is ok, the next
decision is `Done` with that answer and no model call; otherwise the answer is
discarded and the model sees every result.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, JsonValue

from features.skills import READ_SKILL, SkillsExtension
from kernel.brain import Brain, Pins
from kernel.effects import (
    AgentResult,
    CallLLM,
    CallTool,
    Done,
    Effect,
    EffectResult,
    RunAgent,
    ToolCall,
    ToolSpec,
)
from kernel.events import Shown, ShownCall
from kernel.ids import agent_id, llm_id, tool_id
from kernel.ports import ModelResult

FINAL_ANSWER = "final_answer"

FINAL_ANSWER_SPEC = ToolSpec(
    name=FINAL_ANSWER,
    description="Give your final answer. This ends your run.",
    input_schema={
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
        "additionalProperties": False,
    },
)

ACCEPTED = "Final answer accepted."
DISCARDED = (
    "Final answer discarded: another call in the same turn did not succeed."
    " Review the results, then answer again."
)


class Msg(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    provider_raw: JsonValue = None


class ToolLoopState(BaseModel):
    v: int = 1
    turn: int = 0  # model calls folded; the next one is llm:<turn>
    catalogue: str = ""  # the pinned skills' catalogue, fixed at start (C3)
    messages: list[Msg] = Field(default_factory=list)  # the transcript
    answer: str | None = None  # set once the run has its answer


@dataclass(frozen=True)
class _Planned:
    """One tool call of a model turn: the effect it becomes, or the brain's reply."""

    call: ToolCall
    effect: CallTool | RunAgent | None = None
    reply: str = ""
    failed: bool = False
    answer: str | None = None  # a well-formed final answer


class ToolLoopBrain(Brain[ToolLoopState]):
    State = ToolLoopState

    def __init__(
        self,
        name: str,
        prompt: str,
        tools: Sequence[ToolSpec],
        *,
        skills: Sequence[str] = (),
        delegates: Mapping[str, str] | None = None,
    ):
        self.name, self.prompt = name, prompt
        self.skills = tuple(skills)
        self.delegates = dict(delegates or {})
        self.upgrades = {}  # state v1 is the first version
        self.tools = (*tools, READ_SKILL) if self.skills else tuple(tools)
        names = [tool.name for tool in self.tools]
        if FINAL_ANSWER in names:
            raise ValueError(f"{FINAL_ANSWER!r} is the brain's own tool")
        missing = sorted(set(self.delegates) - set(names))
        if missing:
            raise ValueError(f"Delegate tools with no tool spec: {missing}")
        self.model_tools = [*self.tools, FINAL_ANSWER_SPEC]

    def start(self, task: str, pins: Pins) -> ToolLoopState:
        return ToolLoopState(
            catalogue=SkillsExtension.catalogue(pins),
            messages=[Msg(role="user", content=task)],
        )

    def decide(self, state: ToolLoopState) -> list[Effect]:
        if state.answer is not None:
            return [Done(answer=state.answer)]
        last = state.messages[-1]
        if last.role == "assistant":  # its calls are pending (fold answered the rest)
            return [p.effect for p in self._plan(state.turn - 1, last) if p.effect]
        system = "\n\n".join(part for part in (self.prompt, state.catalogue) if part)
        view = [Msg(role="system", content=system), *state.messages]
        return [
            CallLLM(
                effect_id=llm_id(state.turn),
                messages=[m.model_dump(mode="json") for m in view],
                tools=self.model_tools,
            )
        ]

    def fold(
        self,
        state: ToolLoopState,
        effects: list[Effect],
        results: list[EffectResult],
    ) -> ToolLoopState:
        if len(effects) == 1 and isinstance(effects[0], CallLLM):
            message = ModelResult.model_validate(results[0].value).message
            reply = Msg.model_validate(message)
            state = state.model_copy(
                update={"turn": state.turn + 1, "messages": [*state.messages, reply]}
            )
            if not reply.tool_calls:
                return state.model_copy(update={"answer": reply.content})
            plan = self._plan(state.turn - 1, reply)
            if any(p.effect for p in plan):
                return state  # decide emits the batch
            return _settled(state, plan, {})
        last = state.messages[-1]
        plan = self._plan(state.turn - 1, last)
        return _settled(state, plan, {r.effect_id: r for r in results})

    def show(self, effect_id: str, message: JsonValue) -> Shown:
        """The message a model step returned, as a UI shows it (ADR 0014)."""
        reply = Msg.model_validate(message)
        plan = self._plan(int(effect_id.removeprefix("llm:")), reply)
        answers = [p.answer for p in plan if p.answer is not None]
        return Shown(
            text="\n\n".join(t for t in (reply.content, *answers) if t),
            calls=[
                ShownCall(effect_id=p.effect.effect_id, call=p.call)
                for p in plan
                if p.effect
            ],
        )

    def _plan(self, turn: int, reply: Msg) -> list[_Planned]:
        planned: list[_Planned] = []
        has_answer = False
        for index, call in enumerate(reply.tool_calls):
            if call.name == FINAL_ANSWER:
                answer = call.args.get("answer")
                if set(call.args) != {"answer"} or not isinstance(answer, str):
                    error = f"{FINAL_ANSWER} takes one argument, answer: a string"
                    planned.append(_Planned(call, reply=_error(error), failed=True))
                elif has_answer:
                    planned.append(_Planned(call, reply="Ignored: one final answer."))
                else:
                    has_answer = True
                    planned.append(_Planned(call, answer=answer))
            elif call.name in self.delegates:
                task = call.args.get("task")
                if not isinstance(task, str):
                    error = f"{call.name} needs a task: a string"
                    planned.append(_Planned(call, reply=_error(error), failed=True))
                    continue
                effect = RunAgent(
                    effect_id=agent_id(turn, index),
                    agent=self.delegates[call.name],
                    task=task,
                )
                planned.append(_Planned(call, effect=effect))
            else:
                effect = CallTool(effect_id=tool_id(turn, index), call=call)
                planned.append(_Planned(call, effect=effect))
        return planned


def _settled(
    state: ToolLoopState, plan: list[_Planned], results: Mapping[str, EffectResult]
) -> ToolLoopState:
    """Answer every call of the turn in call order; keep the final answer if all ok."""
    failed = any(
        p.failed or (p.effect and results[p.effect.effect_id].status != "ok")
        for p in plan
    )
    answer = next((p.answer for p in plan if p.answer is not None), None)
    replies = []
    for p in plan:
        if p.effect:
            content = _content(p.effect, results[p.effect.effect_id])
        elif p.answer is not None:
            content = DISCARDED if failed else ACCEPTED
        else:
            content = p.reply
        replies.append(Msg(role="tool", content=content, tool_call_id=p.call.id))
    return state.model_copy(
        update={
            "messages": [*state.messages, *replies],
            "answer": None if failed else answer,
        }
    )


def _content(effect: CallTool | RunAgent, result: EffectResult) -> str:
    if result.error_kind is None:
        value = result.value
        if isinstance(effect, RunAgent):
            value = AgentResult.model_validate(value).answer
        return value if isinstance(value, str) else _json(value)
    text = _error(f"{result.error}", result.error_kind)
    if (
        result.value is not None
    ):  # a stopped sub-agent's partial answer and side effects
        text += "\n" + _json(result.value)
    return text


def _error(message: str, kind: str = "invalid_args") -> str:
    return f"Error ({kind}): {message}"


def _json(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False)


def delegate_spec(name: str, description: str) -> ToolSpec:
    """A delegate tool: the model passes one task string to a sub-agent."""
    return ToolSpec(
        name=name,
        description=description,
        input_schema={
            "type": "object",
            "properties": {"task": {"type": "string"}},
            "required": ["task"],
            "additionalProperties": False,
        },
    )
