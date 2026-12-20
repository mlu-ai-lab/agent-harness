"""Run both sides of the web app against a scripted model on loopback."""

import asyncio
import os
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from agents.harness import Harness
from agents.toolloop import FINAL_ANSWER
from contract.messages import Msg, TextPart, ToolCallPart
from kernel.ports import ModelRequest, ModelResult
from server.app import create_app
from server.auth import Authenticator, api_keys

WEB = Path(__file__).resolve().parents[1] / "clients" / "web"
HOST = "127.0.0.1"
WEB_PORT = 3000
HARNESS_PORT = 8123
REPLY = "This is a scripted local reply."


class DemoModel:
    async def complete(self, request: ModelRequest) -> ModelResult:
        message = Msg(
            role="assistant",
            parts=[
                TextPart(text=REPLY),
                ToolCallPart(id="demo", name=FINAL_ANSWER, args={"answer": REPLY}),
            ],
        )
        return ModelResult(message=message.model_dump(mode="json"))


async def serve(home: Path) -> None:
    agent = home / "lead.md"
    agent.write_text("---\ndescription: Local web demo\n---\nRespond to chat.\n")
    harness = Harness([agent], model=DemoModel(), home=home, runtime="langgraph")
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
    with (
        TemporaryDirectory(prefix="harness-web-dev-") as folder,
        suppress(KeyboardInterrupt),
    ):
        asyncio.run(serve(Path(folder)))
