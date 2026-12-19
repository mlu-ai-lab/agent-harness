"""A reusable tool-loop brain (A1): model → pending tool calls → one batch → model.

Pure: no I/O, no clock, no randomness (invariant 2). Messages are `Msg` with typed
parts (contract/messages.py); the kernel carries them as opaque JSON (invariant 15).
A reply's text is its text parts; its tool calls are its tool call parts, in order.
One tool message answers every call of a turn, one tool result each, in call order.

Each model turn's tool calls become one batch, numbered by their position in the
model's message: a call to a delegate tool is a `RunAgent` (`agent:<turn>.<i>`),
every other call a `CallTool` (`tool:<turn>.<i>`), unknown names included, since
the kernel answers those (K7). The brain answers two kinds of call itself, as
they become no effect: `final_answer`, and a delegate call without a task string.

With `ask_user` on (F9), the model also sees the `ask_user` tool, which the brain
handles itself like `final_answer`: a valid call becomes an `AskHuman` question
(`tool:<turn>.<i>`), which pauses the run in the same pause as the batch's
approvals; a malformed one is an `invalid_args` reply naming each broken rule,
with no pause. The answer, a `Choice`, is the call's tool result: advice the
model weighs, never control. The kernel stamps the question's scope and id.

The run ends with a valid `final_answer` call (A1, A3). Its arguments are the
output type's fields (`output=`, a Pydantic model; the answer is their
`model_dump(mode="json")`), or `{answer: string}` without one (the answer is the
string). A final answer that comes with other calls waits for them: if every one
is ok, the next decision is `Done` with that answer and no model call; otherwise
the answer is discarded and the model sees every result. Beside an `ask_user`
call it is set aside too, so the model reads the user's answer first. An invalid answer is
a failed call: its tool message is the validation error, and the model may try
again `answer_retries` times in the run. A reply with no tool calls gets a nudge
to call `final_answer`, `text_nudges` times in the run. Once either limit is
passed, the next decision is `Done(error=...)` and the run ends `failed` (ADR 0037).

Override points (ADR 0017). Subclass and override a method to change one loop
decision without forking the loop. Each one must stay pure (invariant 2) and give
the same output for the same input, because `decide`, `fold` and `show` call it
again on every replay. Call `super()` for the default.

- `model_view(state) -> list[Msg]`: what the next model call is sent. The stored
  transcript doesn't change; by default it shows compaction's summary and
  cleared results (F4). Keep the task and the last two messages:

      class KeepRecent(ToolLoopBrain):
          def model_view(self, state):
              system, task, *rest = super().model_view(state)
              return [system, task, *rest[-2:]]

- `continue_thread(previous, task, pins) -> ToolLoopState`: the start of a run
  that continues its thread's last done run (ADR 0095). By default the run
  starts as `start` makes it, with the previous transcript before its task:
  prompt, catalogue, MCP tools, answer, counters and turn are this run's own.
  Calls left pending by `stop` get error results before the new user message.
  The previous run's summary and cleared results carry too (F4); they count
  messages from the start, so a cut transcript drops them. Carry only the last
  ten messages:

      class ShortMemory(ToolLoopBrain):
          def continue_thread(self, previous, task, pins):
              short = {"messages": previous.messages[-10:], "summary": None, "cleared": 0}
              return super().continue_thread(previous.model_copy(update=short), task, pins)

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
  already in the transcript. By default it counts the reply in `text_replies`
  and adds a nudge to call `final_answer` while `text_nudges` lasts; `stop` ends
  the run failed after that. End the run with the text instead, as M0 did:

      class TextEnds(ToolLoopBrain):
          def on_text_reply(self, state, reply):
              text = "".join(p.text for p in reply.parts if isinstance(p, TextPart))
              return state.model_copy(update={"answer": text})

- `stop(state) -> Done | None`: checked first by every `decide`. A `Done` ends the
  run there, pending calls unrun. By default it returns `Done(error=...)` once
  `answer_retries` or `text_nudges` is spent, else the state's answer. Stop
  after three model calls:

      class MaxTurns(ToolLoopBrain):
          def stop(self, state):
              done = super().stop(state)
              if done is None and state.turn >= 3:
                  return Done(answer="Out of turns.")
              return done

`final_answer` and the join that accepts or discards it stay private (A1). For
other semantics, override `decide` and `fold`, or write any `Brain`: the kernel
runs it as a parent or a sub-agent next to ToolLoopBrain agents.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from copy import copy
from dataclasses import dataclass
from hashlib import sha256
from itertools import groupby

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from agents.agentfile import AskUser, Compaction
from contract.data import Citation
from contract.events import Shown, ShownCall
from contract.messages import Msg, TextPart, ToolCallPart, ToolResultPart
from features.ask import ASK_USER, ask_user_spec, question_of, render_choice
from features.citations import CitationEvidence
from features.compaction import (
    COMPACT,
    COMPACT_REPLY,
    COMPACT_SPEC,
    Summary,
    cleared,
    cut_point,
    estimate_tokens,
    estimate_tool_tokens,
    is_summary,
    last_turn,
    summary_id,
    summary_request,
    tracked,
    user_messages,
)
from features.skills import READ_SKILL, SkillsExtension
from kernel.brain import Brain, Pins
from kernel.effects import (
    AgentResult,
    AskHuman,
    CallLLM,
    CallTool,
    Done,
    Effect,
    EffectResult,
    Question,
    RunAgent,
    ToolCall,
    ToolSpec,
)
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
INVALID = "Invalid final answer: {}. Call final_answer again with an answer that matches its schema."
NUDGE = "Your reply did not end your run. To finish, call final_answer."
BRAIN_TEXTS = frozenset({NUDGE})  # user messages the brain writes, not the user
DISCARDED = (
    "Final answer discarded: another call in the same turn did not succeed."
    " Review the results, then answer again."
)
ASKED = (
    "Final answer set aside: you asked the user in the same turn."
    " Read their answer, then answer again."
)
STRICT_ANSWER = (
    " Put [q:<query_id>] immediately after each reported number, using a value"
    " returned by sql at the precision you show. For a number in a metric"
    " definition use [metric:<name>] from search_metrics. Dates, times and"
    " numbers copied from the task may stand alone. Write numeric claims with"
    " digits and use % for percentages shown from query fractions."
)


class _StrictCitations(BaseModel):
    task: str
    retries: int
    evidence: CitationEvidence = Field(default_factory=CitationEvidence)
    failures: int = 0
    error: str | None = None
    sources: list[Citation] = Field(default_factory=list)


class ToolLoopState(BaseModel):
    v: int = 4
    turn: int = 0  # model calls folded; the next one is llm:<turn>
    prompt: str = ""  # the prompt text at start; the run finishes on it (ADR 0025)
    catalogue: str = ""  # the pinned skills' catalogue, fixed at start (C3)
    mcp_tools: list[ToolSpec] = Field(default_factory=list)  # pinned at start (P3)
    messages: list[Msg] = Field(default_factory=list)  # the transcript
    answer: JsonValue = None  # set once the run has its answer
    # A3 (ADR 0037): totals per run; `stop` ends the run once one passes its limit.
    invalid_answers: int = 0  # settled model turns whose final answer was invalid
    answer_error: str | None = None  # the last invalid answer's validation error
    text_replies: int = 0  # model replies with no tool calls
    strict_citations: _StrictCitations | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # F4 (ADR 0107): the transcript above is never rewritten; these change the view.
    summary: Summary | None = None  # the latest summary, carried across a thread
    cleared: int = 0  # messages before it show their tool results cleared
    summaries: int = 0  # summary steps folded this run; the next is summary:<n>
    compact: str | None = None  # a pending `compact` call's focus ("" for none)
    legacy_threshold: bool = False  # a pre-v4 run keeps its saved effect order


class _TextAnswer(BaseModel):
    """The answer of an agent without an output type: `{answer: string}`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    answer: str


@dataclass(frozen=True)
class Planned:
    """One tool call of a model turn: the effect it becomes, or the brain's reply.

    `plan_call` returns one with either `effect`, or `reply` (the tool message the
    brain answers with; `failed=True` counts it as a failed call, which discards a
    final answer in the same turn). `answer` and `answer_error` are set only for
    `final_answer`: a valid answer, as JSON, or why the answer is invalid.
    """

    call: ToolCall
    effect: CallTool | RunAgent | AskHuman | None = None
    reply: str = ""
    failed: bool = False
    answer: JsonValue = None  # a valid final answer
    answer_error: str | None = None  # an invalid final answer's validation error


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
        mcp: Sequence[str] = (),
        compaction: Compaction | None = None,
        ask_user: bool | AskUser = False,
        citations: bool = False,
        citation_retries: int = 2,
    ):
        """`settings` go with every model call (`CallLLM.settings`, e.g. `model`);
        `description` describes this agent to a parent (its delegate tool, ADR 0018).
        `output` is the answer's type (A3); `answer_retries` and `text_nudges` are
        how often an invalid answer and a text-only reply are sent back, in total
        per run (ADR 0024, ADR 0037). `compaction` turns on summaries (F4);
        `ask_user` adds the ask_user tool, which the brain handles itself (F9).
        `citations` checks every number in the final answer against the run's
        `sql` results before accepting it (F10), sending the problems back up to
        `citation_retries` times before the run ends failed, "citations failed".
        """
        self.mcp = tuple(mcp)  # MCP server names, like `skills` (P3)
        limits = {
            "answer_retries": answer_retries,
            "text_nudges": text_nudges,
            "citation_retries": citation_retries,
        }
        for limit, value in limits.items():
            if type(value) is not int or value < 0:
                raise ValueError(f"{limit} must be an int >= 0, not {value!r}")
        self.output = output
        self.answer_retries, self.text_nudges = answer_retries, text_nudges
        self.citations, self.citation_retries = citations, citation_retries
        self.answer_type: type[BaseModel] = _TextAnswer if output is None else output
        self.name, self.prompt, self.description = name, prompt, description
        # The version stamp's prompt hash (K9). A loader that read the prompt from
        # files sets their A2 hash here instead (agents/harness.py).
        self.prompt_hash = sha256(prompt.encode()).hexdigest()
        self.settings = dict(settings or {})
        self.skills = tuple(skills)
        self.delegates = dict(delegates or {})
        self.upgrades = {1: self._upgrade_v1, 2: self._upgrade_v2, 3: self._upgrade_v3}
        # Summaries (F4): a threshold, the `compact` tool, or neither. Trims are
        # the CompactionExtension's, on the view this brain sends.
        self.compaction = compaction
        self._compaction_view: Callable[[list[JsonValue]], list[JsonValue]] | None = (
            None
        )
        self.compact_tool = compaction is not None and compaction.compact_tool
        self.tools = (*tools, READ_SKILL) if self.skills else tuple(tools)
        names = [tool.name for tool in self.tools]
        if FINAL_ANSWER in names:
            raise ValueError(f"{FINAL_ANSWER!r} is the brain's own tool")
        # F9: ask_user, the brain's own too when on; its TTL is the question's.
        self.asks: tuple[ToolSpec, ...] = ()
        if ask_user:
            if ASK_USER in names:
                raise ValueError(f"{ASK_USER!r} is the brain's own tool")
            ttl = ask_user.ttl_s if isinstance(ask_user, AskUser) else None
            spec = ask_user_spec()
            if ttl is not None:
                spec = spec.model_copy(update={"approval_ttl_s": ttl})
            self.asks = (spec,)
        missing = sorted(set(self.delegates) - set(names))
        if missing:
            raise ValueError(f"Delegate tools with no tool spec: {missing}")
        answer_spec = _answer_spec(output)
        if citations:
            answer_spec = answer_spec.model_copy(
                update={"description": answer_spec.description + STRICT_ANSWER}
            )
        # `compact`, like final_answer, is answered by the brain itself.
        own = [COMPACT_SPEC] if self.compact_tool else []
        if own and COMPACT in names:
            raise ValueError(f"{COMPACT!r} is the brain's own tool with compact_tool")
        self.model_tools = [*self.tools, *self.asks, *own, answer_spec]
        # final_answer's schema, for the version stamp (K9, ADR 0043).
        self.answer_schema = self.model_tools[-1].input_schema

    @property
    def model(self) -> str | None:
        """The model every call asks for (`settings["model"]`), for the version stamp."""
        model = self.settings.get("model")
        return model if isinstance(model, str) else None

    def start(self, task: str, pins: Pins) -> ToolLoopState:
        return ToolLoopState(
            prompt=self.prompt,
            catalogue=SkillsExtension.catalogue(pins),
            mcp_tools=[tool for name in self.mcp for tool in pins.mcp.get(name, [])],
            messages=[Msg(role="user", parts=[TextPart(text=task)])],
            strict_citations=(
                _StrictCitations(task=task, retries=self.citation_retries)
                if self.citations
                else None
            ),
        )

    def attach_start_message(self, state: ToolLoopState, message: Msg) -> ToolLoopState:
        return state.model_copy(update={"messages": [*state.messages[:-1], message]})

    def continue_thread(
        self, previous: ToolLoopState, task: str, pins: Pins
    ) -> ToolLoopState:
        """A run on the thread of `previous`, a done run of this agent (ADR 0095):
        this run's start, after the previous run's transcript."""
        fresh = self.start(task, pins)
        messages = [*previous.messages]
        if messages and messages[-1].role == "assistant":
            # fold settles whole batches, so a trailing assistant's calls are all pending.
            replies = [
                ToolResultPart(
                    call_id=call.id,
                    parts=[
                        TextPart(text="The run ended before this call was executed.")
                    ],
                    is_error=True,
                )
                for call in _calls(messages[-1])
            ]
            if replies:
                messages.append(Msg(role="tool", parts=replies))
        carried = {"summary": previous.summary, "cleared": previous.cleared}
        return fresh.model_copy(
            update={"messages": [*messages, *fresh.messages], **carried}
        )

    def fold_input(
        self, state: ToolLoopState, messages: list[JsonValue]
    ) -> ToolLoopState:
        """Append another user turn once the preceding tool calls have settled."""
        incoming = [
            Msg(
                role="user",
                parts=[
                    TextPart(text=value if isinstance(value, str) else _json(value))
                ],
            )
            for value in messages
        ]
        return state.model_copy(
            update={
                "messages": [*state.messages, *incoming],
                "answer": None,
                "invalid_answers": 0,
                "answer_error": None,
                "text_replies": 0,
            }
        )

    def decide(self, state: ToolLoopState) -> list[Effect]:
        done = self.stop(state)
        if done is not None:
            return [done]
        last = state.messages[-1]
        if last.role == "assistant":  # its calls are pending (fold answered the rest)
            return [p.effect for p in self._plan(state.turn - 1, last) if p.effect]
        summary = self._summary_call(state)
        if summary is not None:
            return [summary]
        return [
            CallLLM(
                effect_id=llm_id(state.turn),
                messages=[m.model_dump(mode="json") for m in self.model_view(state)],
                tools=self._request_tools(state),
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
            if is_summary(effects[0].effect_id):
                return self._summarised(state, results[0])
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
        """The message a model step returned, as a UI shows it (ADR 0014). A
        summary is the brain's own bookkeeping: it shows nothing."""
        if is_summary(effect_id):
            return Shown(text="", calls=[])
        reply = _reply(message)
        plan = self._plan(int(effect_id.removeprefix("llm:")), reply)
        answers = [_shown(p.answer) for p in plan if p.answer is not None]
        return Shown(
            # The model step runs before the answer check. The checked answer
            # is published by the run's finished event.
            text=""
            if self.citations
            else "\n\n".join(t for t in (_text(reply), *answers) if t),
            calls=[  # a question leaves as an interrupt and a card, not a call
                ShownCall(effect_id=p.effect.effect_id, call=p.call)
                for p in plan
                if isinstance(p.effect, (CallTool, RunAgent))
            ],
        )

    # Override points (ADR 0017). Each is pure and is called again on replay.

    def stop(self, state: ToolLoopState) -> Done | None:
        """The `Done` that ends the run now, or None to go on: by default, the
        answer, or a failed `Done` once `answer_retries` or `text_nudges` is spent."""
        citations = state.strict_citations
        if citations is not None and citations.failures > citations.retries:
            return Done(answer=None, error=citations.error or "citations failed")
        last = f"the last final answer was invalid: {state.answer_error}"
        if state.invalid_answers > self.answer_retries:
            error = f"answer_retries ({self.answer_retries}) spent: {last}"
            return Done(answer=None, error=error)
        if state.text_replies > self.text_nudges:
            error = (
                f"text_nudges ({self.text_nudges}) spent: the model replied with"
                f" text instead of calling {FINAL_ANSWER}"
            )
            if state.answer_error is not None:
                error += f"; {last}"
            return Done(answer=None, error=error)
        return Done(answer=state.answer) if state.answer is not None else None

    def model_view(self, state: ToolLoopState) -> list[Msg]:
        """The next model call's messages: the prompt and catalogue, then the
        transcript as compaction shows it (F4)."""
        system = "\n\n".join(part for part in (state.prompt, state.catalogue) if part)
        return [Msg(role="system", parts=[TextPart(text=system)]), *_compacted(state)]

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

    def render_result(
        self, effect: CallTool | RunAgent | AskHuman, result: EffectResult
    ) -> str:
        """The tool message the model sees for one effect's result; a question's
        is the user's answer (F9)."""
        return _content(effect, result)

    def on_text_reply(self, state: ToolLoopState, reply: Msg) -> ToolLoopState:
        """A model reply with no tool calls, already in the transcript: counted, and
        nudged to call `final_answer` while `text_nudges` lasts (`stop` ends the run
        after that)."""
        count = state.text_replies + 1
        nudge = [Msg(role="user", parts=[TextPart(text=NUDGE)])]
        messages = [*state.messages, *(nudge if count <= self.text_nudges else [])]
        return state.model_copy(update={"text_replies": count, "messages": messages})

    def _upgrade_v1(self, state: dict) -> dict:
        """ToolLoopState v1 -> v2: messages in parts, plus the prompt. v1 kept none,
        and read the brain's prompt on every call, so the run goes on with it."""
        messages = [_v1_msg(m) for m in state["messages"]]
        return {**state, "v": 2, "prompt": self.prompt, "messages": messages}

    def _upgrade_v2(self, state: dict) -> dict:
        """ToolLoopState v2 -> v3: compaction's fields, empty: nothing summarised."""
        return {**state, "v": 3}

    def _upgrade_v3(self, state: dict) -> dict:
        """ToolLoopState v3 -> v4: preserve the threshold decisions of this run."""
        return {**state, "v": 4, "legacy_threshold": True}

    def with_compaction_view(
        self, view: Callable[[list[JsonValue]], list[JsonValue]]
    ) -> ToolLoopBrain:
        """Bind the agent's pure trims on a copy of this brain for its run."""
        bound = copy(self)
        bound._compaction_view = view
        return bound

    def _request_tools(self, state: ToolLoopState) -> list[ToolSpec]:
        own = self.model_tools[len(self.tools) :]  # ask_user, compact, final_answer
        return [*self.tools, *state.mcp_tools, *own]

    # Summaries (F4, ADR 0107). Pure, and called again on replay like the rest.

    def _cut(self, state: ToolLoopState) -> int | None:
        """Where a summary now would end (the first message it keeps verbatim),
        or None when no summary is due: no `compact` call is pending, and the
        view is under `threshold_tokens` or has nothing new to summarise."""
        compaction = self.compaction
        if compaction is None:
            return None
        start = max(state.summary.upto if state.summary else 0, state.cleared)
        cut = cut_point(state.messages, start, compaction.keep_tokens)
        if state.compact is not None:  # asked for: even when every message fits
            return cut if cut > start else last_turn(state.messages, start)
        threshold = compaction.threshold_tokens
        if threshold is None or cut <= start:
            return None
        view = self.model_view(state)
        if state.v < 4 or state.legacy_threshold:
            size = sum(estimate_tokens(m) for m in view)
        else:
            if self._compaction_view is not None:
                trimmed = self._compaction_view(
                    [m.model_dump(mode="json") for m in view]
                )
                view = [Msg.model_validate(m) for m in trimmed]
            size = sum(estimate_tokens(m) for m in view)
            size += sum(estimate_tool_tokens(t) for t in self._request_tools(state))
        return cut if size > threshold else None

    def _summary_call(self, state: ToolLoopState) -> CallLLM | None:
        """The summary step due now, if any: the previous summary and what the
        model has seen since, in Pi's shape (`summary_request`); no tools."""
        if self._cut(state) is None:
            return None
        messages = summary_request(state.summary, _recent(state), state.compact)
        return CallLLM(
            effect_id=summary_id(state.summaries),
            messages=[m.model_dump(mode="json") for m in messages],
            tools=[],
            settings=self.settings,
        )

    def _summarised(self, state: ToolLoopState, result: EffectResult) -> ToolLoopState:
        """A summary step's reply folded: the new summary, or, when there is none
        (the call failed, or came back empty or cut off at its length limit), the
        old tool results up to the cut cleared instead (F4)."""
        cut = self._cut(state)
        assert cut is not None  # the same state decided the call
        answered = ModelResult.model_validate(result.value)
        text = _text(_reply(answered.message)).strip()
        update: dict[str, object] = {"summaries": state.summaries + 1, "compact": None}
        if not text or answered.finish_reason == "length":
            update["cleared"] = max(cut, state.cleared)
        else:
            previous = state.summary
            start = previous.upto if previous else 0
            read, modified = tracked(previous, state.messages[start:cut])
            update["summary"] = Summary(
                text=text, upto=cut, read_files=read, modified_files=modified
            )
        return state.model_copy(update=update)

    def _plan(self, turn: int, reply: Msg) -> list[Planned]:
        planned: list[Planned] = []
        has_answer = False
        for index, call in enumerate(_calls(reply)):
            if call.name == FINAL_ANSWER:
                answer, error = self._validate(call.args)
                if error is not None:
                    text = _error(INVALID.format(error))
                    planned.append(
                        Planned(call, reply=text, failed=True, answer_error=error)
                    )
                elif has_answer:
                    planned.append(Planned(call, reply="Ignored: one final answer."))
                else:
                    has_answer = True
                    planned.append(Planned(call, answer=answer))
            elif call.name == ASK_USER and self.asks:
                planned.append(self._question(turn, index, call))
            elif call.name == COMPACT and self.compact_tool:
                planned.append(Planned(call, reply=COMPACT_REPLY))
            else:
                planned.append(self.plan_call(turn, index, call))
        return planned

    def _question(self, turn: int, index: int, call: ToolCall) -> Planned:
        """An `ask_user` call: a question to pause for, or an `invalid_args` reply
        naming each broken rule, which the model can fix (F9)."""
        question = question_of(call.args)
        if isinstance(question, list):
            text = _error(f"{ASK_USER} was not asked: " + "; ".join(question))
            return Planned(call, reply=text, failed=True)
        effect = AskHuman(effect_id=tool_id(turn, index), request=question)
        return Planned(call, effect=effect)

    def _validate(self, args: dict[str, JsonValue]) -> tuple[JsonValue, str | None]:
        """A final answer's arguments: (the answer as JSON, None) or (None, why not).

        Both paths validate the JSON the model sent, as JSON: the output type, or
        `{answer: string}` whose answer is the string, as in M0.
        """
        try:
            value = self.answer_type.model_validate_json(_json(args))
        except ValidationError as exc:
            return None, _problems(exc)
        if isinstance(value, _TextAnswer):
            return value.answer, None
        return value.model_dump(mode="json"), None

    def _settled(
        self,
        state: ToolLoopState,
        plan: list[Planned],
        results: Mapping[str, EffectResult],
    ) -> ToolLoopState:
        """Answer every call of the turn in call order; keep the final answer if all
        ok and nothing asked the user, whose answer the model must read first (F9)."""
        failed = any(
            p.failed or (p.effect and results[p.effect.effect_id].status != "ok")
            for p in plan
        )
        asked = any(isinstance(p.effect, AskHuman) for p in plan)
        answer = next((p.answer for p in plan if p.answer is not None), None)
        invalid = [p.answer_error for p in plan if p.answer_error is not None]
        citations = state.strict_citations
        citation_error = None
        if citations is not None:
            citations = self._citation_evidence(citations, plan, results)
            if answer is not None and not failed and not asked:
                report = citations.evidence.inspect(answer, task=citations.task)
                if report.problems:
                    citation_error = f"citations failed: {report.problems_text()}"
                    citations = citations.model_copy(
                        update={
                            "failures": citations.failures + 1,
                            "error": citation_error,
                        }
                    )
                else:
                    citations = citations.model_copy(
                        update={"sources": list(report.sources.values())}
                    )
        replies = []
        for p in plan:
            is_error = p.failed
            if p.effect:
                result = results[p.effect.effect_id]
                if (
                    result.status == "ok"
                    and isinstance(result.value, list)
                    and result.value
                    and type(self).render_result is ToolLoopBrain.render_result
                ):
                    try:
                        reply = ToolResultPart.model_validate(
                            {"call_id": p.call.id, "parts": result.value}
                        )
                    except ValidationError:
                        pass  # ordinary JSON values use render_result
                    else:
                        replies.append(reply)
                        continue
                content = self.render_result(p.effect, result)
                is_error = result.status != "ok"
            elif p.answer is not None:
                if citation_error is not None:
                    content = _error(
                        f"{citation_error}. Fix these citations and call final_answer again."
                    )
                    is_error = True
                else:
                    content = DISCARDED if failed else ASKED if asked else ACCEPTED
            else:
                content = p.reply
            text = [TextPart(text=content)]
            replies.append(
                ToolResultPart(call_id=p.call.id, parts=text, is_error=is_error)
            )
        counted = {}  # one model turn is one try, however many answers it holds
        if invalid:
            counted = {
                "invalid_answers": state.invalid_answers + 1,
                "answer_error": invalid[-1],
            }
        compacts = [
            p.call for p in plan if p.call.name == COMPACT and self.compact_tool
        ]
        if compacts:  # the next decision is a summary step (F4)
            focus = compacts[-1].args.get("focus")
            counted["compact"] = focus if isinstance(focus, str) else ""
        return state.model_copy(
            update={
                "messages": [*state.messages, Msg(role="tool", parts=replies)],
                "answer": None if failed or asked or citation_error else answer,
                "strict_citations": citations,
                **counted,
            }
        )

    @staticmethod
    def _citation_evidence(
        citations: _StrictCitations,
        plan: list[Planned],
        results: Mapping[str, EffectResult],
    ) -> _StrictCitations:
        # Collect at the transcript join, from successful, settled effects
        # before rendering. Model views and compaction can omit the tool text.
        tools = [
            p.effect
            for p in plan
            if isinstance(p.effect, CallTool)
            and p.effect.call.name in {"sql", "search_metrics"}
            and results[p.effect.effect_id].status == "ok"
        ]
        if not tools:
            return citations
        evidence = citations.evidence.model_copy(
            update={
                "queries": dict(citations.evidence.queries),
                "metrics": dict(citations.evidence.metrics),
            }
        )
        for effect in tools:
            evidence.add_result(effect.call.name, results[effect.effect_id].value)
        return citations.model_copy(update={"evidence": evidence})


def _compacted(state: ToolLoopState) -> list[Msg]:
    """The transcript as the model sees it (F4): with a summary, the user's own
    messages it covers verbatim, then the summary, then the messages after it;
    tool results before `cleared` show as cleared. The transcript is untouched."""
    summary = state.summary
    if summary is None:
        return _recent(state)
    covered = user_messages(state.messages[: summary.upto], BRAIN_TEXTS)
    return [*covered, summary.message(), *_recent(state)]


def _recent(state: ToolLoopState) -> list[Msg]:
    """The messages after the summary, as the model sees them."""
    start = state.summary.upto if state.summary else 0
    return [
        cleared(m) if i < state.cleared else m
        for i, m in enumerate(state.messages[start:], start)
    ]


def _answer_spec(output: type[BaseModel] | None) -> ToolSpec:
    """`final_answer`'s spec: `{answer: string}`, or the output type's JSON schema.

    The schema goes as Pydantic writes it. The model port asks for strict mode, and
    Pydantic AI shapes the schema for each provider's strict mode (ADR 0037).
    """
    if output is None:
        return FINAL_ANSWER_SPEC
    if (
        not isinstance(output, type)
        or not issubclass(output, BaseModel)
        or (output is BaseModel)
    ):
        raise ValueError(f"output must be a Pydantic model class, not {output!r}")
    schema = output.model_json_schema()
    root = schema  # a recursive model's root is a reference to its definition
    if isinstance(ref := schema.get("$ref"), str):
        root = schema["$defs"][ref.removeprefix("#/$defs/")]
    if root.get("type") != "object":
        raise ValueError(f"output {output.__name__} must have an object schema")
    return FINAL_ANSWER_SPEC.model_copy(update={"input_schema": schema})


def _problems(exc: ValidationError) -> str:
    """A validation error as one line: `<field>: <message>`, joined by "; "."""
    return "; ".join(
        f"{'.'.join(str(part) for part in error['loc']) or 'answer'}: {error['msg']}"
        for error in exc.errors(include_url=False)
    )


def _shown(answer: JsonValue) -> str:
    return answer if isinstance(answer, str) else _json(answer)


def _content(effect: CallTool | RunAgent | AskHuman, result: EffectResult) -> str:
    if result.error_kind is None:
        value = result.value
        if isinstance(effect, AskHuman) and isinstance(effect.request, Question):
            return render_choice(effect.request, value)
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
