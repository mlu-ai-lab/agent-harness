"""`just run` (D2, ADR 0065, ADR 0067): run one agent once from the shell.

    just run <agent> '<ask>' [--json] [--tools pkg.module] [--runtime plain|langgraph] [--model <id>] [--thread <id>]

The agent comes from the agent files in the current folder's `agents/`
(`Harness.from_dir`), and the run's stores live in `.harness/` beside it.
`--tools` imports a module and collects every `@tool` function in it; give it
once per module. An agent that names a tool no module provides fails closed,
before any model call. `--model` replaces every agent file's model.
`--thread` runs on that thread, continuing its last done run of the same agent
(ADR 0095), on the langgraph runtime, which keeps threads between calls; without
it, every call is a fresh thread.

Without `--json`, stdout holds only the answer; with it, one result object
(`result`), shaped after Claude Code's `--output-format json` where the spec's
names allow it. Either way a run that isn't done says why on stderr. The exit code is the run's status (`EXIT`); a usage error is 64, none of
them.

`main(argv, model=...)` is the command. The recipe passes no model, so it
builds the provider's port from `--model` or the agent's own file; a caller
such as a test hands its own `ModelPort`, as it would to `Harness`. Cyclopts
parses the options and is imported only here (invariant 1).
"""

import asyncio
import importlib
import json
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from cyclopts import App, Parameter
from cyclopts.exceptions import CycloptsError
from pydantic import JsonValue

from agents.agentfile import load_agent_file
from agents.harness import Harness
from agents.tools import FunctionTool
from contract.leases import Clock
from kernel.agent import COST_SPENT, DelegationError, FailClosed
from kernel.effects import ApprovalRequest, Question, Usage
from kernel.ports import ModelPort, Paused, RunStatus
from ports.model import PydanticAIModel

AGENTS = Path("agents")
EXIT = {"done": 0, "failed": 1, "paused": 2, "stopped": 3}
USAGE_ERROR = 64  # sysexits' EX_USAGE, so a typo never reads as a run's status
# Why a stopped run stopped: the budget that ran out (K11, K2).
REASONS = {
    COST_SPENT: "cost",
    "max_steps reached": "steps",
    "run step budget spent": "steps",
}
# What can go wrong before the run starts: a missing tool or agent, a bad agent
# file, a --tools module that doesn't import, a model the provider can't build.
SETUP_ERRORS = (ValueError, ImportError, FailClosed, DelegationError, RuntimeError)


@dataclass(frozen=True)
class Options:
    agent: str
    ask: str
    json: bool
    tools: tuple[str, ...]
    runtime: Literal["plain", "langgraph"] | None  # None: langgraph with a thread
    model: str | None
    thread: str | None = None


app = App(
    name="just run",
    help="Run an agent from ./agents once.",
    result_action="return_value",
    exit_on_error=False,
    version_flags=(),
)


@app.default
def options(
    agent: str,
    ask: str,
    /,
    *,
    json: Annotated[bool, Parameter(negative=())] = False,
    tools: Annotated[tuple[str, ...], Parameter(negative=())] = (),
    runtime: Literal["plain", "langgraph"] | None = None,
    model: str | None = None,
    thread: str | None = None,
) -> Options:
    """Run AGENT on ASK once.

    Parameters
    ----------
    agent
        The agent file's name in ./agents.
    ask
        The task.
    json
        Print one JSON result object instead of the answer.
    tools
        A module whose @tool functions the agents may use; once per module.
    runtime
        A paused run needs langgraph: the plain runtime never pauses. Default:
        langgraph with --thread, plain otherwise.
    model
        The model every agent calls, replacing its file's.
    thread
        The thread to run on: a run continues the thread's last done run of
        the same agent. Needs langgraph, which keeps the thread between calls.
        Default: a fresh thread.
    """
    return Options(agent, ask, json, tools, runtime, model, thread)


def main(argv: Sequence[str] | None = None, *, model: ModelPort | None = None) -> int:
    """Run the command on `argv` (the process's arguments when None); returns
    the exit code."""
    try:
        given = app(argv)
    except CycloptsError:
        return USAGE_ERROR  # Cyclopts has said why on stderr
    if given is None:  # --help
        return 0
    if given.thread == "":
        print("just run: --thread needs an id", file=sys.stderr)
        return USAGE_ERROR
    if given.thread is not None and given.runtime == "plain":
        print(
            "just run: --thread needs the langgraph runtime: the plain runtime"
            " keeps nothing between calls",
            file=sys.stderr,
        )
        return USAGE_ERROR
    try:
        harness = build(given, model)
    except SETUP_ERRORS as error:
        print(f"just run: {error}", file=sys.stderr)
        return EXIT["failed"]
    thread = given.thread or str(uuid4())
    status = asyncio.run(harness.run(given.agent, given.ask, thread=thread))
    outcome = result(status, thread)
    if given.json:
        print(json.dumps(outcome))
    elif (answer := outcome["answer"]) is not None:
        print(answer if isinstance(answer, str) else json.dumps(answer))
    if note := why(status, thread):
        print(note, file=sys.stderr)
    return EXIT[str(outcome["status"])]


def build(given: Options, model: ModelPort | None) -> Harness:
    """The harness over ./agents, with `given`'s tools, model and runtime."""
    files = {p.stem: load_agent_file(p) for p in sorted(AGENTS.glob("*.md"))}
    if given.agent not in files:
        raise ValueError(f"no agent file {AGENTS / given.agent}.md")
    if given.model is not None:
        files = {
            name: file.model_copy(update={"model": given.model})
            for name, file in files.items()
        }
    if model is None:
        named = files[given.agent].model
        if named is None:
            raise ValueError(
                f"{AGENTS / given.agent}.md names no model: add `model:` or pass --model"
            )
        model = PydanticAIModel(named)
    found = {id(t): t for module in given.tools for t in tools_in(module)}
    return Harness.from_dir(
        AGENTS,
        agents=list(files.values()),
        model=model,
        tools=list(found.values()),
        runtime=given.runtime or ("plain" if given.thread is None else "langgraph"),
    )


def tools_in(module: str) -> list[FunctionTool]:
    """Every `@tool` function in `module`, importing it."""
    names = vars(importlib.import_module(module))
    return [value for value in names.values() if isinstance(value, FunctionTool)]


def result(status: RunStatus, thread: str) -> dict[str, JsonValue]:
    """The run as `--json` prints it."""
    if isinstance(status, Paused):
        state, answer, reason, usage = "paused", None, None, status.usage
    else:
        run = status.result
        state, answer, usage = run.status, run.answer, run.usage
        reason = REASONS.get(run.error or "") if state == "stopped" else None
    outcome: dict[str, JsonValue] = {
        "type": "result",
        "status": state,
        "is_error": state in ("failed", "stopped"),
        "reason": reason,
        "answer": answer,
        "cost": cost(usage),
        "run_id": status.run_id,
        "thread_id": thread,
    }
    if isinstance(status, Paused):
        outcome["requests"] = [shown(request) for request in status.requests]
    return outcome


def shown(request: ApprovalRequest | Question) -> dict[str, JsonValue]:
    """What answering `request` needs: its id and what it asks (F9 for questions)."""
    if isinstance(request, Question):
        return request.model_dump(mode="json", exclude={"scope"})
    fields = {"approval_id", "tool", "args", "args_hash"}
    return request.model_dump(mode="json", include=fields)


def cost(usage: Usage) -> float | None:
    """What `usage` cost in US dollars: 0 for no calls, None for a model with no price."""
    if usage == Usage():
        return 0.0
    return None if usage.cost_usd is None else float(usage.cost_usd)


def why(status: RunStatus, thread: str) -> str | None:
    """Why a run isn't done, for stderr; None when it is."""
    if isinstance(status, Paused):
        asks = sum(isinstance(r, Question) for r in status.requests)
        counts = [
            f"{n} {kind}(s)"
            for n, kind in (
                (asks, "question"),
                (len(status.requests) - asks, "approval"),
            )
            if n
        ]
        return (
            f"paused: {' and '.join(counts)} pending"
            f" (thread {thread}, run {status.run_id})"
        )
    run = status.result
    return None if run.status == "done" else f"{run.status}: {run.error}"


def resume(argv: Sequence[str] | None = None, *, model: ModelPort | None = None) -> int:
    """`just resume` (D3, #147, ADR 0082): answer a paused run from the shell.

        just resume <thread> [--approve <id>]... [--deny <id> --reason <text>]...
            [--answer <id> <choice>]... [--answers <json> | --answers-file <path>]
            [--json] [--tools pkg.module] [--model <id>] [--runtime langgraph]

    Calls `Host.resume` on the LangGraph host over ./.harness/ and ./agents, as
    `just run --runtime langgraph` left them: the call the HTTP resume route makes.
    `--answers` maps ids to a Decision's or a Choice's fields. The approver or
    answerer recorded is `shell:<OS user>`. An id not open in the pause, a deny
    without a reason, a choice the question doesn't offer and `--runtime plain`
    exit 64 with nothing applied. Otherwise the exit code and `--json` are `just
    run`'s: 0 done, 1 failed, 2 paused again, 3 stopped.
    """
    raise NotImplementedError("#147: just resume (D3)")


# ---- M2b operations (S8 #51, S9 #128): one function per recipe, as `resume` ----
# Each reads the stores at HARNESS_DATABASE (a postgresql:// URL or a SQLite file),
# or ./.harness/harness.sqlite when it is unset, as `just run` writes them (ADR 0099).


def inspect(argv: Sequence[str] | None = None) -> int:
    """`just inspect <thread> [--json]`: the thread's timeline; changes nothing."""
    raise NotImplementedError("#51: just inspect (S8)")


def fork(argv: Sequence[str] | None = None, *, model: ModelPort | None = None) -> int:
    """`just fork <thread> --from <k> [--json]`, with `just run`'s --tools, --runtime
    and --model: a new run on a new thread from the root agent's first k turns,
    the rest live on the agents in ./agents. The fork is stamped with
    HARNESS_CODE_VERSION when it is set (#56). Exit codes as `just run`'s."""
    raise NotImplementedError("#51: just fork (S8)")


def retention(argv: Sequence[str] | None = None, *, clock: Clock = time.time) -> int:
    """`just retention [--dry-run]`: the retention job once (S9). Windows in days
    per tenant come from HARNESS_RETENTION_DAYS, a JSON object; 30 otherwise."""
    raise NotImplementedError("#128: just retention (S9)")


# ---- M3 evals (E3 #227, ADR 0112) ----------------------------------------------


def evals(argv: Sequence[str] | None = None) -> int:
    """`just evals [--agent <name>] [--split dev|held-out|all] [--trials N]
    [--braintrust]`: the agent's cases in `evals/<agent>/cases/` with its scorers
    (`evals/<agent>/scorers.py`), through `run_trials`; prints the report, pass@k
    and pass^k per case and overall, and the cost. `--braintrust` sends the run's
    records with their scores to Braintrust. Exit 0 when it ran, whatever the
    scores; 64 on a usage error."""
    raise NotImplementedError("#227: just evals (E3)")


if __name__ == "__main__":
    sys.exit(main())
