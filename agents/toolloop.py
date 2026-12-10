"""A reusable tool-loop brain (A1): model → pending tool calls → one batch → model.

Pure: no I/O, no clock, no randomness (invariant 2). Messages are `Msg` with typed
parts (agents/messages.py); the kernel carries them as opaque JSON (invariant 15).
A reply's text is its text parts; its tool calls are its tool call parts, in order.
One tool message answers every call of a turn, one tool result each, in call order.

Each model turn's tool calls become one batch, numbered by their position in the
model's message: a call to a delegate tool is a `RunAgent` (`agent:<turn>.<i>`),
every other call a `CallTool` (`tool:<turn>.<i>`), unknown names included, since
the kernel answers those (K7). The brain answers two kinds of call itself, as
they become no effect: `final_answer`, and a delegate call without a task string.

The run ends with a `final_answer` call or a reply with no tool calls. A final
answer that comes with other calls waits for them: if every one is ok, the next
decision is `Done` with that answer and no model call; otherwise the answer is
discarded and the model sees every result.

Override points (ADR 0017). Subclass and override a method to change one loop
decision without forking the loop. Each one must stay pure (invariant 2) and give
the same output for the same input, because `decide`, `fold` and `show` call it
again on every replay. Call `super()` for the default.

- `model_view(state) -> list[Msg]`: what the next model call is sent. The stored
  transcript doesn't change. Keep the task and the last two messages:

      class KeepRecent(ToolLoopBrain):
          def model_view(self, state):
              system, task, *rest = super().model_view(state)
              return [system, task, *rest[-2:]]

- `plan_call(turn, index, call) -> Planned`: what one tool call, other than
  `final_answer`, becomes: an effect, or a reply the brain gives itself. Keep ids
  positional (`tool_id(turn, index)`, `agent_id(turn, index)`). Answer `clock`
  without a tool:

      class AnswersClock(ToolLoopBrain):
          def plan_call(self, turn, index, call):
              if call.name == "clock":
                  return Planned(call, reply="12:00")
              return super().plan_call(turn, index, call)

- `render_result(effect, result) -> str`: the tool message one result becomes.
  Cut long results:

      class Truncated(ToolLoopBrain):
          def render_result(self, effect, result):
              return super().render_result(effect, result)[:2000]

- `on_text_reply(state, reply) -> ToolLoopState`: a reply with no tool calls,
  already in the transcript. By default it ends the run with its text. Ask for
  `final_answer` instead:

      class InsistOnFinalAnswer(ToolLoopBrain):
          def on_text_reply(self, state, reply):
              nudge = Msg(role="user", parts=[TextPart(text="Call final_answer to finish.")])
              return state.model_copy(update={"messages": [*state.messages, nudge]})

- `stop(state) -> Done | None`: checked first by every `decide`. A `Done` ends the
  run there, pending calls unrun. By default it returns the state's answer. Stop
  after three model calls:

      class MaxTurns(ToolLoopBrain):
          def stop(self, state):
              if state.answer is None and state.turn >= 3:
                  return Done(answer="Out of turns.")
              return super().stop(state)

`final_answer` and the join that accepts or discards it stay private (A1). For
other semantics, override `decide` and `fold`, or write any `Brain`: the kernel
runs it as a parent or a sub-agent next to ToolLoopBrain agents.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby

from pydantic import BaseModel, Field, JsonValue

from agents.messages import Msg, TextPart, ToolCallPart, ToolResultPart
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


class ToolLoopState(BaseModel):
    v: int = 2
    turn: int = 0  # model calls folded; the next one is llm:<turn>
    prompt: str = ""  # the prompt text at start; the run finishes on it (ADR 0025)
    catalogue: str = ""  # the pinned skills' catalogue, fixed at start (C3)
    messages: list[Msg] = Field(default_factory=list)  # the transcript
    answer: str | None = None  # set once the run has its answer


@dataclass(frozen=True)
class Planned:
    """One tool call of a model turn: the effect it becomes, or the brain's reply.

    `plan_call` returns one with either `effect`, or `reply` (the tool message the
    brain answers with; `failed=True` counts it as a failed call, which discards a
    final answer in the same turn). `answer` is set only for `final_answer`.
    """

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
        settings: Mapping[str, JsonValue] | None = None,
        description: str = "",
        output: type[BaseModel] | None = None,
        answer_retries: int = 2,
        text_nudges: int = 1,
    ):
        """`settings` go with every model call (`CallLLM.settings`, e.g. `model`);
        `description` describes this agent to a parent (its delegate tool, ADR 0018).
        `output` is the answer's type (A3); `answer_retries` and `text_nudges` are
        how often an invalid answer and a text-only reply are sent back (ADR 0024).
        """
        if output is not None or answer_retries != 2 or text_nudges != 1:
            raise NotImplementedError("#46: output, answer_retries, text_nudges")
        self.name, self.prompt, self.description = name, prompt, description
        self.settings = dict(settings or {})
        self.skills = tuple(skills)
        self.delegates = dict(delegates or {})
        self.upgrades = {1: self._upgrade_v1}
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
            prompt=self.prompt,
            catalogue=SkillsExtension.catalogue(pins),
            messages=[Msg(role="user", parts=[TextPart(text=task)])],
        )

    def decide(self, state: ToolLoopState) -> list[Effect]:
        done = self.stop(state)
        if done is not None:
            return [done]
        last = state.messages[-1]
        if last.role == "assistant":  # its calls are pending (fold answered the rest)
            return [p.effect for p in self._plan(state.turn - 1, last) if p.effect]
        return [
            CallLLM(
                effect_id=llm_id(state.turn),
                messages=[m.model_dump(mode="json") for m in self.model_view(state)],
                tools=self.model_tools,
                settings=self.settings,
            )
        ]

    def fold(
        self,
        state: ToolLoopState,
        effects: list[Effect],
        results: list[EffectResult],
    ) -> ToolLoopState:
        if len(effects) == 1 and isinstance(effects[0], CallLLM):
            reply = _reply(ModelResult.model_validate(results[0].value).message)
            state = state.model_copy(
                update={"turn": state.turn + 1, "messages": [*state.messages, reply]}
            )
            if not _calls(reply):
                return self.on_text_reply(state, reply)
            plan = self._plan(state.turn - 1, reply)
            if any(p.effect for p in plan):
                return state  # decide emits the batch
            return self._settled(state, plan, {})
        last = state.messages[-1]
        plan = self._plan(state.turn - 1, last)
        return self._settled(state, plan, {r.effect_id: r for r in results})

    def show(self, effect_id: str, message: JsonValue) -> Shown:
        """The message a model step returned, as a UI shows it (ADR 0014)."""
        reply = _reply(message)
        plan = self._plan(int(effect_id.removeprefix("llm:")), reply)
        answers = [p.answer for p in plan if p.answer is not None]
        return Shown(
            text="\n\n".join(t for t in (_text(reply), *answers) if t),
            calls=[
                ShownCall(effect_id=p.effect.effect_id, call=p.call)
                for p in plan
                if p.effect
            ],
        )

    # Override points (ADR 0017). Each is pure and is called again on replay.

    def stop(self, state: ToolLoopState) -> Done | None:
        """The `Done` that ends the run now, or None to go on: by default, the answer."""
        return Done(answer=state.answer) if state.answer is not None else None

    def model_view(self, state: ToolLoopState) -> list[Msg]:
        """The next model call's messages: the prompt and catalogue, then the transcript."""
        system = "\n\n".join(part for part in (state.prompt, state.catalogue) if part)
        return [Msg(role="system", parts=[TextPart(text=system)]), *state.messages]

    def plan_call(self, turn: int, index: int, call: ToolCall) -> Planned:
        """What one tool call, other than `final_answer`, becomes.

        A delegate call becomes `RunAgent`, or an `invalid_args` reply without a task
        string; any other call becomes `CallTool`.
        """
        if call.name in self.delegates:
            task = call.args.get("task")
            if not isinstance(task, str):
                error = f"{call.name} needs a task: a string"
                return Planned(call, reply=_error(error), failed=True)
            effect = RunAgent(
                effect_id=agent_id(turn, index),
                agent=self.delegates[call.name],
                task=task,
            )
            return Planned(call, effect=effect)
        return Planned(call, effect=CallTool(effect_id=tool_id(turn, index), call=call))

    def render_result(self, effect: CallTool | RunAgent, result: EffectResult) -> str:
        """The tool message the model sees for one effect's result."""
        return _content(effect, result)

    def on_text_reply(self, state: ToolLoopState, reply: Msg) -> ToolLoopState:
        """A model reply with no tool calls, already in the transcript: ends the run."""
        return state.model_copy(update={"answer": _text(reply)})

    def _upgrade_v1(self, state: dict) -> dict:
        """ToolLoopState v1 -> v2: messages in parts, plus the prompt. v1 kept none,
        and read the brain's prompt on every call, so the run goes on with it."""
        messages = [_v1_msg(m) for m in state["messages"]]
        return {**state, "v": 2, "prompt": self.prompt, "messages": messages}

    def _plan(self, turn: int, reply: Msg) -> list[Planned]:
        planned: list[Planned] = []
        has_answer = False
        for index, call in enumerate(_calls(reply)):
            if call.name == FINAL_ANSWER:
                answer = call.args.get("answer")
                if set(call.args) != {"answer"} or not isinstance(answer, str):
                    error = f"{FINAL_ANSWER} takes one argument, answer: a string"
                    planned.append(Planned(call, reply=_error(error), failed=True))
                elif has_answer:
                    planned.append(Planned(call, reply="Ignored: one final answer."))
                else:
                    has_answer = True
                    planned.append(Planned(call, answer=answer))
            else:
                planned.append(self.plan_call(turn, index, call))
        return planned

    def _settled(
        self,
        state: ToolLoopState,
        plan: list[Planned],
        results: Mapping[str, EffectResult],
    ) -> ToolLoopState:
        """Answer every call of the turn in call order; keep the final answer if all ok."""
        failed = any(
            p.failed or (p.effect and results[p.effect.effect_id].status != "ok")
            for p in plan
        )
        answer = next((p.answer for p in plan if p.answer is not None), None)
        replies = []
        for p in plan:
            is_error = p.failed
            if p.effect:
                result = results[p.effect.effect_id]
                content = self.render_result(p.effect, result)
                is_error = result.status != "ok"
            elif p.answer is not None:
                content = DISCARDED if failed else ACCEPTED
            else:
                content = p.reply
            text = [TextPart(text=content)]
            replies.append(
                ToolResultPart(call_id=p.call.id, parts=text, is_error=is_error)
            )
        return state.model_copy(
            update={
                "messages": [*state.messages, Msg(role="tool", parts=replies)],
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
    # A stopped sub-agent's partial answer and side effects.
    if result.value is not None:
        text += "\n" + _json(result.value)
    return text


def _error(message: str, kind: str = "invalid_args") -> str:
    return f"Error ({kind}): {message}"


def _json(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False)


def _reply(message: JsonValue) -> Msg:
    """A model step's message; one an M0 run stored is in the v1 shape."""
    if isinstance(message, dict) and "parts" not in message:
        message = _v1_msg(message)
    return Msg.model_validate(message)


def _v1_msg(message: dict) -> dict:
    """A v1 Msg (content, tool_calls, tool_call_id) as a v2 Msg, in parts.

    Content becomes a text part, except an assistant's empty content, which meant
    no text. A tool message becomes one tool result holding its content.
    """
    role, content = message["role"], message.get("content", "")
    text = [{"type": "text", "text": content}]
    if role == "tool":
        result = {
            "type": "tool_result",
            "call_id": message["tool_call_id"],
            "parts": text,
        }
        parts = [result]
    else:
        calls = [{"type": "tool_call", **c} for c in message.get("tool_calls", [])]
        parts = [*(text if content or role != "assistant" else []), *calls]
    return {"role": role, "parts": parts, "provider_raw": message.get("provider_raw")}


def _text(message: Msg) -> str:
    """The message's text: adjacent text parts joined, other runs a paragraph apart."""
    runs = groupby(message.parts, key=lambda p: isinstance(p, TextPart))
    return "\n\n".join(
        "".join(p.text for p in run if isinstance(p, TextPart))
        for is_text, run in runs
        if is_text
    )


def _calls(message: Msg) -> list[ToolCall]:
    """The message's tool calls, in order: their position is their effect index."""
    return [
        ToolCall(id=p.id, name=p.name, args=p.args)
        for p in message.parts
        if isinstance(p, ToolCallPart)
    ]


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
