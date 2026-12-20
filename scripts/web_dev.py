"""Run both sides of the web app against a scripted model on loopback."""

import asyncio
import os
import signal
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from agents.harness import Harness
from agents.toolloop import FINAL_ANSWER
from agents.tools import tool
from contract.messages import Msg, TextPart, ToolCallPart, ToolResultPart
from kernel.ports import ModelRequest, ModelResult
from server.app import create_app
from server.auth import Authenticator, api_keys

WEB = Path(__file__).resolve().parents[1] / "clients" / "web"
HOST = "127.0.0.1"
WEB_PORT = 3000
HARNESS_PORT = 8123
REPLY = "This is a scripted local reply."


@tool(risk="write", approval=True)
def publish_report() -> str:
    """Publish the local demo report."""
    return "Published"


class DemoModel:
    async def complete(self, request: ModelRequest) -> ModelResult:
        transcript = [Msg.model_validate(message) for message in request.messages]
        task = next(
            (message for message in reversed(transcript) if message.role == "user"),
            None,
        )
        reply = REPLY
        if task and any(
            isinstance(part, TextPart)
            and part.text.strip() == "Publish the demo report"
            for part in task.parts
        ):
            if request.path[-1] == "llm:0":
                return self._reply(
                    "Ready to publish the demo report.", "publish_report", {}
                )
            if any(
                isinstance(part, ToolResultPart)
                and part.call_id == "demo"
                and not part.is_error
                for part in transcript[-1].parts
            ):
                reply = "The demo report is published."
            else:
                reply = "The demo report was not published."
        return self._reply(reply, FINAL_ANSWER, {"answer": reply})

    @staticmethod
    def _reply(text: str, tool_name: str, args: dict[str, str]) -> ModelResult:
        message = Msg(
            role="assistant",
            parts=[
                TextPart(text=text),
                ToolCallPart(id="demo", name=tool_name, args=args),
            ],
        )
        return ModelResult(message=message.model_dump(mode="json"))


async def serve(home: Path) -> None:
    agent = home / "lead.md"
    agent.write_text(
        "---\ndescription: Local web demo\ntools: [publish_report]\n---\nRespond to chat.\n"
    )
    harness = Harness(
        [agent],
        model=DemoModel(),
        tools=[publish_report],
        home=home,
        runtime="langgraph",
    )
    keys = api_keys(harness.database)
    _, key = keys.create("developer", "local")
    app = create_app(harness, auth=Authenticator(keys=keys))
    server = uvicorn.Server(
        uvicorn.Config(app, host=HOST, port=HARNESS_PORT, timeout_graceful_shutdown=3)
    )
    web_origin = f"http://{HOST}:{WEB_PORT}"
    web = await asyncio.create_subprocess_exec(
        "node",
        "server.mjs",
        cwd=WEB,
        env={
            **os.environ,
            "NODE_ENV": "development",
            "PORT": str(WEB_PORT),
            "WEB_ORIGIN": web_origin,
            "HARNESS_URL": f"http://{HOST}:{HARNESS_PORT}",
            "HARNESS_AGENT": agent.stem,
            "WEB_DEV_API_KEY": key,
        },
    )
    print(f"Open {web_origin} once the development server starts.", flush=True)
    try:
        serving = asyncio.create_task(server.serve())
        web_exit = asyncio.create_task(web.wait())
        await asyncio.wait((serving, web_exit), return_when=asyncio.FIRST_COMPLETED)
        if web_exit.done():
            server.should_exit = True
        await serving
        if web_exit.done() and web_exit.result():
            raise SystemExit(web_exit.result())
    finally:
        if web.returncode is None:
            web.terminate()
            try:
                await asyncio.wait_for(web.wait(), timeout=5)
            except TimeoutError:
                web.kill()
                await web.wait()
        harness.close()


if __name__ == "__main__":
    # Uvicorn restores and replays captured signals. Use the same cleanup
    # path as Ctrl+C so a SIGTERM also lets the launcher stop its web child.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with (
        TemporaryDirectory(prefix="harness-web-dev-") as folder,
        suppress(KeyboardInterrupt),
    ):
        asyncio.run(serve(Path(folder)))
