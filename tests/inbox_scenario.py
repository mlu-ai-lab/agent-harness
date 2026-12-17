"""X18's scenario (M2a, #177): input and a cancel around real process kills.

    python -m tests.inbox_scenario <folder> <case> <start|resume> [postgresql://...]

The agent `lead` calls one tool, then answers. The tool stands for another
sender: the first time it runs (a marker file says whether it has), it saves a
steer (`steer` cases) or a cancel (`cancel` cases) through the public Host API,
then the process may be killed at a `CRASH_AT` label:

- `x18.after_steer`: right after the steer was saved, before any step boundary read it;
- `before_llm:/llm:1`: as the next model call starts, after the boundary's read
  step saved its result (the model logs nothing before this label);
- `x18.after_cancel`: right after the cancel was saved, during the tool call.

Cases: `steer` (a read tool), `cancel` (a non-idempotent write) and
`cancel-idempotent` (an idempotent write). Each tool execution is appended to
`executions.log` with its idempotency key; each model request's text to
`model.jsonl`. The last stdout line is the step's JSON result.
"""

import asyncio
import json
import sys
from pathlib import Path

from agents.tools import tool
from kernel.ports import Finished, ToolContext
from tests.server import service_harness
from tests.support import ExecutionLog, ScriptedModel, crash_at, final, response, text

THREAD = "x18"
STEER = "STEER-x18-4d1e: add the churn figure"
LEAD = """---
description: Prepares a report
tools: [{tool}]
---
You prepare a report.
"""
TOOLS = {"steer": "gather", "cancel": "send", "cancel-idempotent": "send_again"}


class KilledModel(ScriptedModel):
    """Logs each request's text; `before_llm:/<path>` kills before anything is logged."""

    def __init__(self, script, folder: Path):
        super().__init__(script, ExecutionLog(folder / "executions.log"))
        self.folder = folder

    async def complete(self, request):
        crash_at("before_llm:/" + "/".join(request.path))
        shown = "\n".join(text(m) for m in request.messages)
        with (self.folder / "model.jsonl").open("a") as stream:
            stream.write(json.dumps({"path": list(request.path), "text": shown}) + "\n")
        return await super().complete(request)


def build(folder: Path, case: str, database: str | None):
    log = ExecutionLog(folder / "executions.log")
    marker = folder / "sent"
    harness = None

    async def once(action):
        if not marker.exists():
            try:
                await action()
            except NotImplementedError as error:
                # A tool step reports what its tool raised as the tool's failure:
                # keep the stub's reason for the step's result.
                (folder / "stub").write_text(str(error))
                raise
            marker.touch()
            crash_at("x18.after_" + ("steer" if case == "steer" else "cancel"))

    @tool
    async def gather(topic: str, ctx: ToolContext) -> str:
        """Gather figures."""
        log.append(f"tool gather {ctx.idempotency_key}")
        await once(lambda: harness.host.send_input(THREAD, STEER, kind="steer"))
        return f"{topic}: signups +4%"

    @tool(risk="write")
    async def send(topic: str, ctx: ToolContext) -> str:
        """Send a report."""
        log.append(f"tool send {ctx.idempotency_key}")
        await once(lambda: harness.host.cancel(THREAD))
        return "sent"

    @tool(risk="write", idempotent=True)
    async def send_again(topic: str, ctx: ToolContext) -> str:
        """Send a report; the receiver dedupes by key."""
        log.append(f"tool send_again {ctx.idempotency_key}")
        await once(lambda: harness.host.cancel(THREAD))
        return "sent"

    name = TOOLS[case]
    script = {
        ("llm:0",): response(calls=[("c0", name, {"topic": "signups"})]),
        ("llm:1",): final("report ready"),
    }
    harness = service_harness(
        folder,
        {"lead": LEAD.format(tool=name)},
        KilledModel(script, folder),
        tools=[gather, send, send_again],
        database=database,
    )
    return harness


async def step(folder: Path, case: str, mode: str, database: str | None = None):
    harness = build(folder, case, database)
    if mode == "start":
        status = await harness.run("lead", "Prepare the report", thread=THREAD)
    else:
        status = await harness.resume(THREAD, {})
    out = {"status": status.model_dump(mode="json")}
    if isinstance(status, Finished):
        out["side_effects"] = [
            e.model_dump(mode="json") for e in status.result.side_effects
        ]
    return out


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    try:
        result = asyncio.run(step(folder, *sys.argv[2:]))
    except NotImplementedError as error:
        result = {"stub": "NotImplementedError", "message": str(error)}
    if (folder / "stub").exists():
        result = {
            "stub": "NotImplementedError",
            "message": (folder / "stub").read_text(),
        }
    print(json.dumps(result))
