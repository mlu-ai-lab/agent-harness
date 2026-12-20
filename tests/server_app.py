"""The M2a journey's server (#174): one scripted scenario, in this process (A2) or
under uvicorn in its own (J4, kills).

    python -m tests.server_app <folder> <scenario> <port> [postgresql://...]

Scenario `journey`: the agent `lead` looks a metric up, holds in `hold` until
the test opens its gate, then publishes (an approval-gated write) and answers.
Every model request's text is appended to `<folder>/model.jsonl` and every
model and tool execution to `<folder>/executions.log`, so a test in another
process sees what the model was shown and what ran. In its own process the gate
is a file: `hold` finishes once `<folder>/open` exists.

Auth: `HARNESS_TEST_OIDC` (an `OIDCConfig` as JSON, from `fake_oidc`) makes the
server verify real tokens; without it the server trusts the test headers.
"""

import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from agents.tools import tool
from tests.server import HeaderAuth, service_harness
from tests.support import ExecutionLog, ScriptedModel, final, response, text

LEAD = """---
description: Publishes a metrics report
tools: [lookup, hold, publish]
---
You look the metrics up, then publish a short report.
"""
FILES = {"lead": LEAD}
STEER = "Mention the churn figure too."
FOLLOW_UP = "Now also email it."


def journey_script():
    return {
        ("llm:0",): response(calls=[("c0", "lookup", {"metric": "signups"})]),
        ("llm:1",): response(calls=[("c1", "hold", {"step": "draft"})]),
        ("llm:2",): response(calls=[("c2", "publish", {"text": "signups +4%"})]),
        ("llm:3",): final("published"),
        ("llm:4",): final("published, follow-up done"),
    }


class SeenModel(ScriptedModel):
    """A ScriptedModel that also logs what each request showed the model."""

    def __init__(self, script, folder: Path):
        super().__init__(script, ExecutionLog(Path(folder) / "executions.log"))
        self.seen = Path(folder) / "model.jsonl"

    async def complete(self, request):
        shown = "\n".join(text(m) for m in request.messages)
        with self.seen.open("a") as stream:
            stream.write(json.dumps({"path": list(request.path), "text": shown}) + "\n")
        return await super().complete(request)


def journey_tools(folder: Path, hold: Callable[[], Awaitable[None]]):
    log = ExecutionLog(Path(folder) / "executions.log")

    @tool
    def lookup(metric: str) -> str:
        """Look a metric up."""
        log.append(f"tool lookup:{metric}")
        return f"{metric} +4%"

    @tool(name="hold")
    async def hold_tool(step: str) -> str:
        """Prepare a step."""
        log.append(f"tool hold:{step}")
        await hold()
        return f"{step} ready"

    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish a report."""
        log.append(f"tool publish:{text}")
        return "published"

    return [lookup, hold_tool, publish]


def file_gate(folder: Path) -> Callable[[], Awaitable[None]]:
    async def hold() -> None:
        while not (Path(folder) / "open").exists():
            await asyncio.sleep(0.05)

    return hold


def seen(folder: Path) -> list[dict]:
    path = Path(folder) / "model.jsonl"
    return (
        [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )


def journey_harness(
    folder: Path,
    *,
    database=None,
    hold: Callable[[], Awaitable[None]] | None = None,
    **options,
):
    """The journey's Harness; `hold` holds each `hold` call (else the file gate)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    hold = hold or file_gate(folder)
    return service_harness(
        folder,
        FILES,
        SeenModel(journey_script(), folder),
        tools=journey_tools(folder, hold),
        database=database,
        **options,
    )


def auth_from_env():
    from server.auth import Authenticator, OIDCConfig, OIDCVerifier

    config = os.environ.get("HARNESS_TEST_OIDC")
    if not config:
        return HeaderAuth()
    return Authenticator(oidc=OIDCVerifier(OIDCConfig.model_validate_json(config)))


def main(argv: list[str]) -> None:
    import uvicorn

    from server.app import create_app

    folder, scenario, port = Path(argv[0]), argv[1], int(argv[2])
    database = argv[3] if len(argv) > 3 else None
    if scenario == "f1":
        from fastapi.responses import JSONResponse

        from server.client_tools import ClientToolsPendingImplementation
        from tests.f1_server import f1_harness
        from tests.workers import FakeClock

        app = create_app(
            f1_harness(folder, database),
            auth=auth_from_env(),
            client_tool_clock=FakeClock(Path(os.environ["F1_CLOCK"])),
        )

        @app.exception_handler(ClientToolsPendingImplementation)
        async def report_f1_stub(request, error):
            # Preserve the typed stub across this test server's process boundary.
            return JSONResponse({"f1_stub": str(error)}, status_code=501)
    elif scenario == "journey":
        app = create_app(
            journey_harness(folder, database=database), auth=auth_from_env()
        )
    else:
        raise SystemExit(f"unknown scenario {scenario!r}")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main(sys.argv[1:])
