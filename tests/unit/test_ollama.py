"""Ollama as the second provider (P1, #54): an "ollama:<model>" name talks to the
server at OLLAMA_BASE_URL through Pydantic AI's Ollama provider. A fake server
speaking Ollama's OpenAI-compatible API stands in for Ollama (L2 runs the real one)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pydantic_ai.models.function import FunctionModel

from agents.harness import Harness
from agents.messages import Msg, TextPart, ToolCallPart
from agents.tools import tool
from kernel.effects import ModelFailure, ToolSpec
from kernel.ports import Finished, ModelRequest
from ports.model import PydanticAIModel
from tests.support import LiveCall, RaisingModel

MODEL = "ollama:qwen3:1.7b"
LOOKUP = ToolSpec(
    name="lookup",
    description="Look up how a metric moved last week.",
    input_schema={
        "type": "object",
        "properties": {"metric": {"type": "string"}},
        "required": ["metric"],
        "additionalProperties": False,
    },
)


def text(content):
    return {"role": "assistant", "content": content}


def call(name, args, id="call_0"):
    function = {"name": name, "arguments": json.dumps(args)}
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": id, "type": "function", "function": function}],
    }


class FakeOllama:
    """Answers each POST to /v1/chat/completions with the next scripted message."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append((self.path, body))
                message = fake.replies.pop(0)
                reply = {
                    "id": f"chatcmpl-{len(fake.requests)}",
                    "object": "chat.completion",
                    "created": 0,
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": message,
                            "finish_reason": "tool_calls"
                            if message.get("tool_calls")
                            else "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 12,
                        "completion_tokens": 3,
                        "total_tokens": 15,
                    },
                }
                data = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def ollama(monkeypatch):
    servers = []

    def serve(*replies):
        fake = FakeOllama(replies)
        servers.append(fake)
        monkeypatch.setenv("OLLAMA_BASE_URL", fake.url)
        return fake

    yield serve
    for fake in servers:
        fake.server.shutdown()
        fake.server.server_close()


def ask(prompt, *, tools=(), settings=None):
    message = Msg(role="user", parts=[TextPart(text=prompt)])
    return ModelRequest(
        path=("llm:0",),
        messages=[message.model_dump(mode="json")],
        tools=list(tools),
        settings=settings or {},
    )


async def test_an_ollama_name_talks_to_the_server_at_ollama_base_url(ollama):
    fake = ollama(text("ready"))
    result = await PydanticAIModel(MODEL).complete(ask("Say ready"))
    [(path, body)] = fake.requests
    assert path == "/v1/chat/completions" and body["model"] == "qwen3:1.7b"
    assert Msg.model_validate(result.message).parts == [TextPart(text="ready")]
    assert (result.usage.input, result.usage.output) == (12, 3)
    assert result.usage.cost_usd is None
    assert result.model == MODEL


async def test_a_tool_call_comes_back_and_tools_go_without_strict_schemas(ollama):
    # Ollama doesn't take strict tool schemas (ADR 0042), whatever the port asks.
    fake = ollama(call("lookup", {"metric": "signups"}))
    result = await PydanticAIModel(MODEL, strict=True).complete(
        ask("Check signups", tools=[LOOKUP])
    )
    [part] = Msg.model_validate(result.message).parts
    assert isinstance(part, ToolCallPart)
    assert (part.name, part.args) == ("lookup", {"metric": "signups"})
    [(_, body)] = fake.requests
    [sent] = body["tools"]
    assert sent["function"]["name"] == "lookup" and "strict" not in sent["function"]


async def test_settings_model_can_pick_an_ollama_model_per_call(ollama):
    fake = ollama(text("hi"))
    result = await PydanticAIModel(MODEL).complete(
        ask("hi", settings={"model": "ollama:llama3.2:1b"})
    )
    assert fake.requests[0][1]["model"] == "llama3.2:1b"
    assert result.model == "ollama:llama3.2:1b"


async def test_an_ollama_model_without_ollama_base_url_is_a_permanent_failure(
    monkeypatch,
):
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    port = PydanticAIModel(FunctionModel(lambda messages, info: None))
    with pytest.raises(ModelFailure, match="OLLAMA_BASE_URL") as failure:
        await port.complete(ask("hi", settings={"model": MODEL}))
    assert failure.value.kind == "permanent"


def analyst(tmp_path, live):
    @tool
    def lookup(metric: str) -> str:
        """Look up how a metric moved last week."""
        if not live:
            raise LiveCall("lookup")
        return f"{metric}: -18% week on week, all from paid search"

    agents = tmp_path / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "analyst.md").write_text(
        "---\n"
        "description: Explains metric moves\n"
        f"model: {MODEL}\n"
        "tools: [lookup]\n"
        "---\n"
        "Use lookup, then answer in one sentence.\n"
    )
    return agents, [lookup]


async def test_a_run_on_ollama_replays_with_no_live_call(tmp_path, ollama):
    ollama(
        call("lookup", {"metric": "signups"}),
        call("final_answer", {"answer": "Paid search fell."}, id="call_1"),
    )
    agents, tools = analyst(tmp_path, live=True)
    home = tmp_path / ".harness"
    harness = Harness.from_dir(
        agents, model=PydanticAIModel(MODEL), tools=tools, home=home
    )
    run = await harness.run("analyst", "Why did signups move?")
    assert isinstance(run, Finished) and run.result.status == "done"
    assert run.result.usage.input == 24 and run.result.usage.cost_usd is None

    agents, tools = analyst(tmp_path, live=False)
    again = Harness.from_dir(agents, model=RaisingModel(), tools=tools, home=home)
    report = await again.replay(run.run_id)
    assert report.result == run.result
    assert report.live_calls == 0 and report.first_divergence is None


async def test_a_cost_cap_on_an_ollama_model_fails_closed(tmp_path, ollama):
    # K11: a local model has no price, so the cap can't be enforced.
    fake = ollama(call("lookup", {"metric": "signups"}), text("unreachable"))
    agents, tools = analyst(tmp_path, live=True)
    harness = Harness.from_dir(
        agents, model=PydanticAIModel(MODEL), tools=tools, home=tmp_path / ".h"
    )
    run = await harness.run("analyst", "Why did signups move?", max_cost_usd=1.0)
    assert isinstance(run, Finished) and run.result.status == "failed"
    assert run.result.error is not None and "no price" in run.result.error
    assert len(fake.requests) == 1
