"""examples/counter's model as a Pydantic AI FunctionModel (no network), for the
`model` verify journey: the run goes through `PydanticAIModel` end to end (#44).

The lead asks the counter, the counter calls count_words, and each answers with
final_answer. Every reply carries a thinking part with a signature and fixed token
usage; `sent_back` lists the signatures each call received, to show the transcript
returns them to the provider.
"""

from pydantic_ai.messages import (
    ModelResponse,
    RequestUsage,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

NAME = "claude-sonnet-4-5"  # a priced model, so every call has a cost
USAGE = RequestUsage(
    input_tokens=1000, output_tokens=50, cache_read_tokens=600, cache_write_tokens=200
)


class CounterScript:
    def __init__(self, text: str):
        self.text = text
        self.sent_back: list[list[str]] = []

    def __call__(self, messages, info: AgentInfo) -> ModelResponse:
        parts = [p for m in messages for p in m.parts]
        self.sent_back.append(
            [p.signature for p in parts if isinstance(p, ThinkingPart) and p.signature]
        )
        returned = [p.content for p in parts if isinstance(p, ToolReturnPart)]
        lead = any(t.name == "ask_counter" for t in info.function_tools)
        if not returned:
            name, args = (
                ("ask_counter", {"task": self.text})
                if lead
                else ("count_words", {"text": self.text})
            )
        elif lead:
            name, args = "final_answer", {"answer": f"Counter said: {returned[-1]}"}
        else:
            name, args = (
                "final_answer",
                {"answer": f"[LLM counter] {returned[-1]} words"},
            )
        turn = len(self.sent_back)
        return ModelResponse(
            parts=[
                ThinkingPart(
                    f"turn {turn}", signature=f"sig-{turn}", provider_name="anthropic"
                ),
                ToolCallPart(name, args, tool_call_id=f"toolu_{turn}"),
            ],
            usage=USAGE,
            finish_reason="tool_call",
            provider_response_id=f"msg_{turn}",
        )


def counter_model(text: str) -> tuple[FunctionModel, CounterScript]:
    script = CounterScript(text)
    return FunctionModel(script, model_name=NAME), script
