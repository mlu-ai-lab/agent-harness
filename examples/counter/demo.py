"""Two counter sub-agents under one lead, on the simple agent API (ADR 0018).

agents/lead.md delegates to "counter": first RuleCounter, a Brain written by hand
with no LLM, then agents/counter.md, an LLM agent, each on both runtimes. The
model is scripted. `--explain` prints everything the layer generated.

    PYTHONPATH=. uv run python examples/counter/demo.py [--explain]

The same agents run from the shell on a real model (`just run`, ADR 0067).
gated/agents/announcer.md asks for approval before it announces, so on
LangGraph it pauses:

    cd examples/counter
    just run lead "How many words in 'the quick brown fox'?" --tools examples.counter.demo --model <id>
    cd gated && just run announcer "Count the words in 'the quick brown fox' and announce the count." \
        --tools examples.counter.demo --runtime langgraph --json --model <id>
"""

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, JsonValue

from agents.harness import Harness
from agents.messages import Msg, Part, TextPart, ToolCallPart, ToolResultPart
from agents.tools import tool
from kernel.brain import Brain, Pins
from kernel.effects import CallTool, Done, Effect, EffectResult, ToolCall
from kernel.ports import Finished, ModelRequest, ModelResult
from ports.recording_observer import RecordingObserver

AGENTS = Path(__file__).parent / "agents"
TEXT = "the quick brown fox"


@tool
def count_words(text: str) -> int:
    """Count words in a text"""
    return len(text.split())


@tool(approval=True)
def announce(text: str) -> str:
    """Announce a text; a human approves each announcement"""
    return f"announced: {text}"


class CounterState(BaseModel):
    v: int = 1  # state version, required by the kernel
    task: str = ""
    count: JsonValue = None


class RuleCounter(Brain[CounterState]):
    """A Brain written by hand (start, decide, fold): plain rules, no LLM."""

    name, description, State = "counter", "Count words in a text", CounterState
    tools, skills, delegates, upgrades = (count_words,), (), {}, {}

    def start(self, task: str, pins: Pins) -> CounterState:
        return CounterState(task=task)

    def decide(self, state: CounterState) -> list[Effect]:
        if state.count is None:
            call = ToolCall(id="c1", name="count_words", args={"text": state.task})
            return [CallTool(effect_id="tool:0.0", call=call)]
        return [Done(answer=f"[rule-based counter] {state.count} words")]

    def fold(
        self, state: CounterState, effects: list[Effect], results: list[EffectResult]
    ) -> CounterState:
        return state.model_copy(update={"count": results[0].value})


def reply(text: str = "", **calls: dict[str, JsonValue]) -> ModelResult:
    """A model reply: text, and tool calls as `tool_name={args}`."""
    parts: list[Part] = [TextPart(text=text)] if text else []
    parts += [ToolCallPart(id=n, name=n, args=a) for n, a in calls.items()]
    return ModelResult(message=Msg(role="assistant", parts=parts).model_dump())


def text_of(message: Msg) -> str:
    """The text of a message, or of the tool results it carries."""
    parts = [
        q
        for p in message.parts
        for q in (p.parts if isinstance(p, ToolResultPart) else [p])
    ]
    return "".join(p.text for p in parts if isinstance(p, TextPart))


class ScriptedModel:
    """The lead delegates, then answers with what the counter said."""

    async def complete(self, request: ModelRequest) -> ModelResult:
        last = text_of(Msg.model_validate(request.messages[-1]))
        match request.path:
            case ("llm:0",):
                return reply(ask_counter={"task": TEXT})
            case ("llm:1",):
                return reply(final_answer={"answer": f"Counter said: {last}"})
            case (_, "llm:0"):  # the LLM counter
                return reply(count_words={"text": TEXT})
            case _:  # a text-only reply wouldn't end the run (A3)
                return reply(final_answer={"answer": f"[LLM counter] {last} words"})


async def run(
    counter: RuleCounter | None, runtime: Literal["plain", "langgraph"], home: Path
) -> tuple[JsonValue, list[str]]:
    observer = RecordingObserver()
    harness = Harness.from_dir(
        AGENTS,
        agents=[counter] if counter else [],  # RuleCounter replaces counter.md
        model=ScriptedModel(),
        tools=[count_words],
        runtime=runtime,
        home=home,
        observers=[observer],
    )
    if "--explain" in sys.argv:
        print(json.dumps(harness.explain(), indent=2))
    status = await harness.run("lead", f"How many words in '{TEXT}'?")
    assert isinstance(status, Finished)
    started = [r for r in observer.records if r["kind"] == "effect_started"]
    return status.result.answer, sorted({"/".join(r["ctx"]["path"]) for r in started})


async def main() -> None:
    home = Path(tempfile.mkdtemp())
    for runtime in ("plain", "langgraph"):
        for label, counter in (("RuleCounter", RuleCounter()), ("counter.md", None)):
            answer, paths = await run(counter, runtime, home)
            print(f"\n== {label} ({runtime})\nanswer: {answer}\nsteps run: {paths}")


if __name__ == "__main__":
    asyncio.run(main())
