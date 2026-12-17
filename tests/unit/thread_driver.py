"""Fresh-process driver for thread continuation crash tests (#184, ADR 0095).

python -m tests.unit.thread_driver <folder> <start|resume|replay> [ask|run_id] [database]

One chat agent on a LangGraph harness in `<folder>/home` (or on `database`, a
Postgres URL), always on thread "t". Every model request's messages go to `<folder>/requests.jsonl` before the
model answers `re <ask>`. Prints one JSON line: the run status, a replay's
report, or the error a call raised. `CRASH_AT=<label>` kills the process (exit
9) where a double calls `crash_at(label)`: `continue` inside the brain's
`continue_thread` (the version step's body), `after_llm:/<path>` after a model
call returned, before its step is saved, and `final_writes` once a done run's
output is written, before LangGraph saves the run's last checkpoint.
"""

import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from runtimes.langgraph import _SavesNow
from tests.support import crash_at, final, text

_put_writes = _SavesNow.aput_writes


async def _killed_after_output(self, config, writes, task_id, task_path=""):
    """LangGraph's write of a task's results; killed at `final_writes` right
    after the entrypoint's output, which carries a state to go on from, is saved."""
    await _put_writes(self, config, writes, task_id, task_path)
    if any(isinstance(value, dict) and value.get("carried") for _, value in writes):
        crash_at("final_writes")


class Chat(ToolLoopBrain):
    def continue_thread(self, previous, task, pins):
        crash_at("continue")
        return super().continue_thread(previous, task, pins)


class LoggedModel:
    def __init__(self, folder: Path):
        self.path = folder / "requests.jsonl"

    async def complete(self, request):
        line = {"path": list(request.path), "messages": request.messages}
        with self.path.open("a") as stream:
            stream.write(json.dumps(line) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        result = final(f"re {text(request.messages[-1])}")
        crash_at("after_llm:/" + "/".join(request.path))
        return result


async def main(folder: Path, mode: str, arg: str = "", database: str = "") -> dict:
    h = Harness(
        [Chat("chat", "You chat.", [])],
        model=LoggedModel(folder),
        runtime="langgraph",
        home=folder / "home",
        database=database or None,
    )
    try:
        if mode == "start":
            status = await h.run("chat", arg, thread="t")
        elif mode == "resume":
            status = await h.resume("t", {})
        else:
            report = await h.replay(arg)
            return {"report": report.model_dump(mode="json")}
    except RuntimeError as error:
        return {"error": type(error).__name__, "message": str(error)}
    return {"status": status.model_dump(mode="json")}


if __name__ == "__main__":
    with patch.object(_SavesNow, "aput_writes", _killed_after_output):
        print(json.dumps(asyncio.run(main(Path(sys.argv[1]), *sys.argv[2:]))))
