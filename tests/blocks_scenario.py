"""The building blocks' crash scenarios (X12–X17), one step per fresh process.

    python -m tests.blocks_scenario <folder> <scenario> <mode>

Scenarios: sandbox (X12, X13), workspace (X14), summary (X15), memory-builtin
and memory-mem0 (X16), questions (X17). Modes: start, resume, approve (answer
every open request) and lose (the sandbox vanishes, as in a reboot). Each run is
on LangGraph through the Harness and agent files, with every model call logged
to <folder>/executions.log. Kills come from `CRASH_AT` in test doubles only: the
scripted model (`after_llm:/<path>`), the fake sandbox (`sandbox:<command>`),
`CrashObserver` (`before_tool:<name>`, `after_tool:<name>`,
`after_saved:<path>`) and `CrashingMemory` (`after_remember`).
"""

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

from agents.harness import Harness
from agents.tools import tool
from kernel.context import RunContext
from kernel.effects import CallLLM, CallTool, Choice, Question
from kernel.ports import Paused
from tests.blocks import (
    FakeSandboxBackend,
    LongRuns,
    agent_files,
    mem0_config,
    mem0_offline,
    seen,
)
from tests.support import ExecutionLog, ScriptedModel, crash_at, final, response

THREAD = "x"
ALICE = RunContext(user_id="alice", tenant_id="acme", memory_scope="user")
PROJECT = Path(__file__).parent / "contract" / "harness" / "workspace"
SANDBOX_ANSWER = "three commands"


class CrashObserver:
    """Kills the process at a labelled point inside a step (invariant 18: it only
    watches; os._exit is not an exception it raises into the run)."""

    def __init__(self):
        self.finished: tuple[str, ...] | None = None

    def run_started(self, run):
        pass

    def run_finished(self, run, outcome):
        pass

    def effect_started(self, ctx, effect):
        if self.finished is not None:
            crash_at("after_saved:" + "/".join(self.finished))
        if isinstance(effect, CallTool):
            crash_at("before_tool:" + effect.call.name)

    def effect_finished(self, ctx, effect, result, usage):
        if isinstance(effect, CallTool):
            crash_at("after_tool:" + effect.call.name)
        self.finished = tuple(ctx.path) if isinstance(effect, CallLLM) else None

    def human_requested(self, ctx, request):
        pass

    def human_resolved(self, ctx, request, decision):
        pass


class CrashingMemory:
    """A MemoryProvider that dies right after a remember commits; logs its keys."""

    def __init__(self, inner, log: Path):
        self.inner, self.pinned, self.log = inner, inner.pinned, log

    async def recall(self, scope, query, *, limit=5):
        return await self.inner.recall(scope, query, limit=limit)

    async def remember(self, scope, text, *, idempotency_key):
        key = await self.inner.remember(scope, text, idempotency_key=idempotency_key)
        with self.log.open("a") as stream:
            stream.write(idempotency_key + "\n")
        crash_at("after_remember")
        return key

    async def forget(self, scope, key, *, idempotency_key):
        return await self.inner.forget(scope, key, idempotency_key=idempotency_key)


def make_publish(log: ExecutionLog):
    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish a text."""
        log.append("tool publish")
        return "published"

    return publish


def command(call_id, text):
    return (call_id, "run_command", {"command": text})


def sandbox_setup(folder):
    files = {
        "runner": "---\ndescription: Runs commands\nsandbox: {}\n---\nYou run commands.\n"
    }
    script = {
        ("llm:0",): response(calls=[command("call_0", "echo one")]),
        ("llm:1",): response(calls=[command("call_1", "echo two")]),
        ("llm:2",): response(calls=[command("call_2", "echo three")]),
        ("llm:3",): final(SANDBOX_ANSWER),
    }
    return (
        files,
        script,
        {"sandbox": FakeSandboxBackend(folder / "sandboxes")},
        "runner",
    )


def workspace_setup(folder):
    project = folder / "project"
    if not project.exists():
        shutil.copytree(PROJECT, project)
    files = {
        "coder": (
            f"---\ndescription: Edits\nsandbox: {{}}\nworkspace: {project}\n---\nYou edit.\n"
        )
    }
    edit = {
        "path": "src/app.py",
        "old_text": "return a - b",
        "new_text": "return b - a",
    }
    script = {
        ("llm:0",): response(calls=[("call_0", "edit_file", edit)]),
        ("llm:1",): response(calls=[("call_0", "apply_changes", {})]),
        ("llm:2",): final("applied"),
    }
    return files, script, {"sandbox": FakeSandboxBackend(folder / "sandboxes")}, "coder"


SUMMARIES = {n: f"SUMMARY-{n}: modules read so far." for n in range(12)}


def summary_setup(folder):
    run = LongRuns(folder).coding
    text = run.agent_file.replace(
        "---\n", "---\ncompaction: {threshold_tokens: 6000, keep_tokens: 2500}\n", 1
    )
    return {run.agent: text}, run.script(SUMMARIES), {"tools": run.tools}, run.agent


def memory_setup(folder, provider):
    files = {
        "keeper": "---\ndescription: Remembers\nmemory: {scope: user}\n---\nYou remember.\n"
    }
    script = {
        ("llm:0",): response(
            calls=[("call_0", "remember", {"text": "Alice likes green tea"})]
        ),
        ("llm:1",): final("remembered"),
    }
    return (
        files,
        script,
        {"memory": CrashingMemory(provider, folder / "keys.log")},
        "keeper",
    )


def builtin_memory(folder):
    from ports.harness import HarnessMemory

    return memory_setup(folder, HarnessMemory(folder / "memory.sqlite"))


def mem0_memory(folder):
    mem0_offline()
    from ports.mem0 import Mem0Memory

    return memory_setup(folder, Mem0Memory(mem0_config(folder / "mem0")))


def questions_setup(folder):
    files = {
        "lead": (
            "---\ndescription: Plans\ntools: [publish]\nask_user: true\n---\nYou plan.\n"
        )
    }
    script = {
        ("llm:0",): response(
            calls=[
                ("call_0", "ask_user", {"question": "Which day?"}),
                ("call_1", "publish", {"text": "plan"}),
            ]
        ),
        ("llm:1",): final("planned"),
    }
    return files, script, {}, "lead"


SCENARIOS = {
    "sandbox": sandbox_setup,
    "workspace": workspace_setup,
    "summary": summary_setup,
    "memory-builtin": builtin_memory,
    "memory-mem0": mem0_memory,
    "questions": questions_setup,
}
TASKS = {
    "sandbox": "Run three commands.",
    "workspace": "Swap sub's operands.",
    "summary": LongRuns(Path()).coding.task,
    "memory-builtin": "Remember my tea.",
    "memory-mem0": "Remember my tea.",
    "questions": "Plan the launch.",
}


def answers(paused):
    """A free-text answer to each question and an approval for each call."""
    given = {}
    for request in paused.requests:
        if isinstance(request, Question):
            given[request.question_id] = Choice(text="Tuesday", answerer="Mi")
        else:
            given[request.approval_id] = Harness.approve(request, "Mi")
    return given


async def step(folder: Path, scenario: str, mode: str):
    folder.mkdir(parents=True, exist_ok=True)
    if mode == "lose":
        backend = FakeSandboxBackend(folder / "sandboxes")
        [name] = backend.names()
        backend.lose(name)
        return {"lost": name}
    log = ExecutionLog(folder / "executions.log")
    files, script, options, agent = SCENARIOS[scenario](folder)
    tools = [*options.pop("tools", []), make_publish(log)]
    model = ScriptedModel(script, log)
    harness = Harness.from_dir(
        agent_files(folder, files),
        model=model,
        tools=tools,
        runtime="langgraph",
        home=folder / "home",
        observers=[CrashObserver()],
        **options,
    )
    saved = folder / "status.json"
    context = ALICE if scenario.startswith("memory") else None
    if mode == "start":
        task = TASKS[scenario]
        status = await harness.run(agent, task, thread=THREAD, context=context)
    elif mode == "approve":
        paused = Paused.model_validate_json(saved.read_text())
        status = await harness.resume(THREAD, answers(paused))
    else:
        status = await harness.resume(THREAD, {})
    saved.write_text(status.model_dump_json())
    return {
        "status": status.model_dump(mode="json"),
        "views": [seen(r) for r in model.requests],
        "paths": [list(r.path) for r in model.requests],
    }


if __name__ == "__main__":
    os.environ.setdefault("MEM0_TELEMETRY", "False")
    try:
        print(json.dumps(asyncio.run(step(Path(sys.argv[1]), *sys.argv[2:]))))
    except NotImplementedError as error:
        print(json.dumps({"stub": "NotImplementedError", "message": str(error)}))
