"""Shared HTTP scenarios and the subprocess entry point for an OSB worker."""

import asyncio
import json
import sys
from pathlib import Path

from ports.postgres import PostgresLeaseStore
from server.worker import Worker
from tests.server import service_harness
from tests.support import ExecutionLog, ScriptedModel, final, response
from tests.workers import FakeClock


def command_script(commands):
    script = {
        (f"llm:{index}",): response(
            calls=[(f"command-{index}", "run_command", {"command": command})]
        )
        for index, command in enumerate(commands)
    }
    script[(f"llm:{len(commands)}",)] = final("commands finished")
    return script


def agent(sandbox: str = "") -> str:
    return (
        "---\ndescription: Runs a scripted command\n"
        f"sandbox:\n  backend: os{sandbox}\n---\nRun the requested command.\n"
    )


def results(events):
    return [e.data["content"] for e in events if e.event == "TOOL_CALL_RESULT"]


async def finish(api, client, thread, run, *, approvals: int = 0):
    for _ in range(approvals):
        paused = await api.wait(client, thread, run, "paused", "done", "failed")
        assert paused["status"] == "paused", paused
        events = await api.stream(client, thread, run)
        [interrupt] = events[-1].data["outcome"]["interrupts"]
        assert interrupt["metadata"]["tool"] == "run_command"
        resumed = await client.post(
            f"/threads/{thread}/runs/{run}/resume",
            json={
                "resume": [
                    {
                        "interruptId": interrupt["id"],
                        "status": "resolved",
                        "payload": {
                            "approved": True,
                            "args_hash": interrupt["metadata"]["args_hash"],
                        },
                    }
                ],
            },
        )
        assert resumed.status_code == 200, resumed.text
    terminal = await api.wait(
        client, thread, run, "paused", "done", "stopped", "failed"
    )
    assert terminal["status"] == "done", terminal
    events = await api.stream(client, thread, run)
    assert events[-1].data["result"]["answer"] == "commands finished"
    return events


async def serve(root: Path, database: str) -> None:
    commands = json.loads((root / "commands.json").read_text())
    files = {"runner": (root / "agents" / "runner.md").read_text()}
    model = ScriptedModel(command_script(commands), ExecutionLog(root / "calls.log"))
    harness = service_harness(root, files, model, database=database)
    try:
        leases = PostgresLeaseStore(database, clock=FakeClock(root / "clock"))
        await Worker(harness.host, leases, code_version="osb", ttl_s=15).serve()
    finally:
        harness.close()


if __name__ == "__main__":
    asyncio.run(serve(Path(sys.argv[1]), sys.argv[2]))
