"""`just run` (D2, ADR 0065, ADR 0067): run one agent once from the shell.

    just run <agent> '<ask>' [--json] [--tools pkg.module] [--runtime plain|langgraph] [--model <id>] [--thread <id>] [--image <path>]...

The agent comes from the agent files in the current folder's `agents/`
(`Harness.from_dir`). The repository checkout also offers `repo_qa` from
`examples/repo_qa/agents/`. Run stores live in the current folder's `.harness/`.
`--tools` imports a module and collects every `@tool` function in it; give it
once per module. An agent that names a tool no module provides fails closed,
before any model call. `--model` replaces every agent file's model.
`--thread` runs on that thread, continuing its last done run of the same agent
(ADR 0095), on the langgraph runtime, which keeps threads between calls; without
it, every call is a fresh thread. Every run acts for the shell's user in a
local tenant (`shell_context`), so an agent with user-scoped memory (F3)
remembers across calls, as an approval from the shell records `shell:<OS user>`.

Without `--json`, stdout holds only the answer; with it, one result object
(`result`), shaped after Claude Code's `--output-format json` where the spec's
names allow it. A run that isn't done says why on stderr. Without `--json`, a
pause also prints its requests there so the operator can review and answer them
with `just resume`. The exit code is the run's status (`EXIT`); a usage error
is 64, none of them.

`main(argv, model=...)` is the command. The recipe passes no model, so it
builds the provider's port from `--model` or the agent's own file; a caller
such as a test hands its own `ModelPort`, as it would to `Harness`. Cyclopts
parses the options and is imported only here (invariant 1).
"""

import asyncio
import getpass
import importlib
import json
import os
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from uuid import uuid4

from cyclopts import App, Parameter
from cyclopts.exceptions import CycloptsError
from pydantic import JsonValue, TypeAdapter

from agents.agentfile import load_agent_file, resolve
from agents.harness import Harness
from agents.inspector import inspect_thread, render
from agents.tools import FunctionTool
from contract.audit import AuditLine
from contract.leases import Clock
from contract.outbox import Outbox, StoredEvent
from contract.retention import RETENTION_DAYS, due, parse_windows, retain
from contract.run_input import attach_images
from contract.runs import PauseAnswers, PauseChanged
from contract.settings import load_settings
from contract.spend import SpendLimit, is_tenant_allowance
from contract.version import VersionChanged
from kernel.agent import CANCELLED, COST_SPENT, TIMEOUT, DelegationError, FailClosed
from kernel.context import RunContext
from kernel.effects import ApprovalRequest, Choice, Decision, Question, Usage
from kernel.ports import SPEND_STOP, ModelPort, Paused, RunStatus
from ports.model import PydanticAIModel
from runtimes.wiring import Backend

AGENTS = Path("agents")
DATABASE = Path(".harness/harness.sqlite")
EXIT = {"done": 0, "failed": 1, "paused": 2, "stopped": 3}
USAGE_ERROR = 64  # sysexits' EX_USAGE, so a typo never reads as a run's status
# Why a stopped run stopped: the budget that ran out (K11, K2).
REASONS = {
    CANCELLED: CANCELLED,
    TIMEOUT: TIMEOUT,
    COST_SPENT: "cost",
    SPEND_STOP: "spend",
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
    image: tuple[Path, ...] = ()


app = App(
    name="just run",
    help="Run an agent from ./agents once. The checkout also offers repo_qa.",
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
    image: Annotated[tuple[Path, ...], Parameter(negative=())] = (),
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
    image
        Attach a PNG, JPEG, WebP or GIF, once per path (5 MiB total).
    """
    return Options(agent, ask, json, tools, runtime, model, thread, image)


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
        task = attach_images(given.ask, given.image)
    except (OSError, ValueError) as error:
        print(f"just run: {error}", file=sys.stderr)
        return USAGE_ERROR
    try:
        spend = _spend_limits()
        harness = build(given, model, spend=spend)
    except SETUP_ERRORS as error:
        print(f"just run: {error}", file=sys.stderr)
        return EXIT["failed"]
    thread = given.thread or str(uuid4())
    try:
        status = asyncio.run(
            harness.run(given.agent, task, thread=thread, context=shell_context())
        )
    finally:
        harness.close()
    return print_result(status, thread, as_json=given.json)


def print_result(status: RunStatus, thread: str, *, as_json: bool) -> int:
    outcome = result(status, thread)
    if as_json:
        print(json.dumps(outcome))
    elif (answer := outcome["answer"]) is not None:
        print(answer if isinstance(answer, str) else json.dumps(answer))
    if note := why(status, thread):
        print(note, file=sys.stderr)
    if isinstance(status, Paused) and not as_json:
        for request in status.requests:
            print(json.dumps(shown(request)), file=sys.stderr)
    return EXIT[str(outcome["status"])]


def shell_context() -> RunContext:
    """Who a run from the shell acts for: the OS user, in the tenant `local`
    (ADR 0142). Memory scopes (F3) and spend limits (F8) need these ids."""
    try:
        user = getpass.getuser()
    except OSError:  # no login name in this environment
        user = "unknown"
    return RunContext(tenant_id="local", user_id=f"shell:{user}")


def _spend_limits() -> list[SpendLimit]:
    raw = os.environ.get("HARNESS_SPEND")
    return (
        load_settings().spend
        if raw is None
        else TypeAdapter(list[SpendLimit]).validate_json(raw)
    )


def build(
    given: Options,
    model: ModelPort | None,
    *,
    spend: Sequence[SpendLimit] = (),
    stores: tuple[Path | None, str | None] = (None, None),
) -> Harness:
    """The harness over ./agents, with `given`'s tools, model and runtime;
    `stores` (a `home`, or a Postgres `database`) where its stores live,
    `.harness` by default."""
    home, url = stores
    where: dict[str, Path | str] = {} if home is None else {"home": home}
    folder = AGENTS
    repo_qa = Path("examples/repo_qa/agents")
    if (
        given.agent == "repo_qa"
        and not os.path.lexists(folder / "repo_qa.md")
        and (repo_qa / "repo_qa.md").is_file()
    ):
        folder = repo_qa
    files = {p.stem: load_agent_file(p) for p in sorted(folder.glob("*.md"))}
    if given.agent not in files:
        raise ValueError(f"no agent file {folder / given.agent}.md")
    if given.model is not None:
        files = {
            name: file.model_copy(update={"model": given.model})
            for name, file in files.items()
        }
    if model is None:
        file = files[given.agent]
        named = file.model
        if "model" not in file.model_fields_set and not file.brain:
            named = load_settings().model
        if named is None:
            raise ValueError(
                f"{folder / given.agent}.md names no model: add `model:` or pass --model"
            )
        if named.startswith("python:"):
            try:
                factory = resolve(named.removeprefix("python:"))
            except AttributeError as error:
                raise ValueError(f"Unknown model factory {named!r}") from error
            if not callable(factory):
                raise ValueError(f"Model factory {named!r} must be callable")
            model = factory()
        else:
            model = PydanticAIModel(named)
    found = {id(t): t for module in given.tools for t in tools_in(module)}
    return Harness.from_dir(
        folder,
        agents=list(files.values()),
        model=model,
        tools=list(found.values()),
        runtime=given.runtime
        or ("langgraph" if spend or given.thread is not None else "plain"),
        spend=spend,
        database=url,
        **where,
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


@dataclass(frozen=True)
class ResumeOptions:
    thread: str
    json: bool
    tools: tuple[str, ...]
    model: str | None
    fields: dict[str, dict[str, JsonValue]]


resume_app = App(
    name="just resume",
    help="Answer a paused run in ./.harness and continue it.",
    result_action="return_value",
    exit_on_error=False,
    version_flags=(),
)


@resume_app.default
def resume_options(
    thread: str,
    /,
    *,
    approve: Annotated[tuple[str, ...], Parameter(negative=())] = (),
    deny: Annotated[tuple[str, ...], Parameter(negative=())] = (),
    reason: Annotated[tuple[str, ...], Parameter(negative=())] = (),
    answer: Annotated[tuple[tuple[str, str], ...], Parameter(negative=())] = (),
    answers: str | None = None,
    answers_file: Path | None = None,
    json: Annotated[bool, Parameter(negative=())] = False,
    tools: Annotated[tuple[str, ...], Parameter(negative=())] = (),
    model: str | None = None,
    runtime: Literal["langgraph"] = "langgraph",
) -> ResumeOptions:
    """Answer THREAD's open requests.

    Parameters
    ----------
    approve
        Approve a request by id. Repeat for multiple requests.
    deny
        Deny a request by id. Give one --reason per --deny, in the same order.
    answer
        Give a question id and an option id. Repeat for multiple questions.
    answers
        JSON object mapping request ids to answer fields.
    answers_file
        Read the JSON answers object from a file.
    """
    if not thread:
        raise ValueError("thread needs an id")
    if answers is not None or answers_file is not None:
        if (answers is not None and answers_file is not None) or (
            approve or deny or reason or answer
        ):
            raise ValueError("use --answers, --answers-file, or answer flags")
        raw = (
            answers_file.read_text(encoding="utf-8")
            if answers_file is not None
            else answers
        )
        assert raw is not None
        fields = json_loads_answers(raw)
    else:
        if len(deny) != len(reason) or any(not text.strip() for text in reason):
            raise ValueError("give one non-empty --reason per --deny")
        fields = unique_fields(
            [
                *((key, {"approved": True}) for key in approve),
                *(
                    (key, {"approved": False, "message": text})
                    for key, text in zip(deny, reason, strict=True)
                ),
                *((key, {"option_id": option}) for key, option in answer),
            ]
        )
    if not fields:
        raise ValueError("give at least one answer")
    return ResumeOptions(thread, json, tools, model, fields)


def unique_fields[T](pairs: list[tuple[str, T]]) -> dict[str, T]:
    fields: dict[str, T] = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError(f"duplicate key {key!r}")
        fields[key] = value
    return fields


def json_loads_answers(raw: str) -> dict[str, dict[str, JsonValue]]:
    fields = json.loads(raw, object_pairs_hook=unique_fields)
    if not isinstance(fields, dict) or any(
        not isinstance(value, dict) for value in fields.values()
    ):
        raise ValueError("answers must map request ids to objects")
    return fields


def pause_answers(
    pause: StoredEvent, fields: dict[str, dict[str, JsonValue]], who: str
) -> PauseAnswers:
    event = pause.event
    outcome = event.get("outcome")
    if (
        event.get("type") != "RUN_FINISHED"
        or not isinstance(outcome, dict)
        or outcome.get("type") != "interrupt"
        or not isinstance(interrupts := outcome.get("interrupts"), list)
    ):
        raise ValueError("the thread has no paused run")
    open_ids = {
        item["id"]: item
        for item in interrupts
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    answers = PauseAnswers(pause.run_id, pause.seq)
    for key, value in fields.items():
        if key not in open_ids:
            raise ValueError(f"{key!r} is not open in the pause")
        interrupt = open_ids[key]
        metadata = interrupt.get("metadata")
        if not isinstance(metadata, dict):
            raise ValueError(f"{key!r} has no request metadata")
        try:
            answer = read_answer(interrupt.get("reason"), metadata, value, who)
            if is_tenant_allowance(interrupt, answer):
                raise ValueError(
                    "a tenant admin must allow additional tenant spend through the run API"
                )
            answers[key] = answer
        except ValueError as error:
            raise ValueError(f"{key!r}: {error}") from error
    return answers


def read_answer(
    reason: JsonValue,
    metadata: dict[str, JsonValue],
    fields: dict[str, JsonValue],
    who: str,
) -> Decision | Choice:
    from ports.agui import REASON

    if reason == REASON:
        args_hash = metadata["args_hash"]
        if "args_hash" in fields and fields["args_hash"] != args_hash:
            raise ValueError("the arguments hash does not match the approval")
        decision = Decision.model_validate(
            {**fields, "args_hash": args_hash, "approver": who}, strict=True
        )
        if not decision.approved and not (decision.message or "").strip():
            raise ValueError("a denial needs a reason")
        return decision

    choice = Choice.model_validate({**fields, "answerer": who}, strict=True)
    if choice.option_id is None:
        if not (choice.text or "").strip():
            raise ValueError("give an option id or non-empty free text")
    else:
        options = metadata.get("options")
        if not isinstance(options, list) or not any(
            isinstance(option, dict) and option.get("id") == choice.option_id
            for option in options
        ):
            raise ValueError(f"{choice.option_id!r} is not an option of the question")
        if choice.text is not None:
            raise ValueError("give an option id or free text")
    return choice


def resume(argv: Sequence[str] | None = None, *, model: ModelPort | None = None) -> int:
    """Answer a LangGraph pause through the same Host.resume as the HTTP API."""
    try:
        given = resume_app(argv)
        if given is None:
            return 0
        if not DATABASE.is_file():
            raise ValueError("the thread has no paused run")
        backend = Backend(DATABASE)
        events = backend.outbox.thread(given.thread)
        if not events:
            raise ValueError("the thread has no paused run")
        who = f"shell:{getpass.getuser()}"
        answers = pause_answers(events[-1], given.fields, who)
    except CycloptsError:
        return USAGE_ERROR  # Cyclopts has said why on stderr
    except (OSError, ValueError) as error:
        print(f"just resume: {error}", file=sys.stderr)
        return USAGE_ERROR

    try:
        started = backend.recordings.started(answers.run_id)
        if started is None:
            raise RuntimeError(f"no start record for run {answers.run_id!r}")
        harness = build(
            Options(
                started.agent, "", given.json, given.tools, "langgraph", given.model
            ),
            model,
            spend=_spend_limits(),
        )
        try:
            status = asyncio.run(harness.resume(given.thread, answers))
        finally:
            harness.close()
    except PauseChanged as error:
        print(f"just resume: {error}", file=sys.stderr)
        return USAGE_ERROR
    except (*SETUP_ERRORS, VersionChanged) as error:
        print(f"just resume: {error}", file=sys.stderr)
        return EXIT["failed"]

    code = print_result(status, given.thread, as_json=given.json)
    backend.audit.write(
        AuditLine(
            at=time.time(),
            who=who,
            tenant_id=started.context.tenant_id,
            action="just resume",
            thread_id=given.thread,
            run_id=status.run_id,
            outcome=str(code),
            detail={"answers": list(answers)},
        )
    )
    return code


# ---- M2b operations (S8 #51, S9 #128): one function per recipe, as `resume` ----
# Each reads the stores at HARNESS_DATABASE (a postgresql:// URL or a SQLite file),
# or ./.harness/harness.sqlite when it is unset, as `just run` writes them (ADR 0099).


DEFAULT_DATABASE = Path(".harness") / "harness.sqlite"


def database() -> Path | str:
    """The stores the operator commands read: HARNESS_DATABASE, a postgresql://
    URL or a SQLite file, or ./.harness/harness.sqlite (ADR 0099)."""
    named = os.environ.get("HARNESS_DATABASE")
    if not named:
        return DEFAULT_DATABASE
    return named if named.startswith("postgresql://") else Path(named)


def _stores(where: Path | str) -> Backend:
    """`where`'s stores, refusing a SQLite file that isn't there (opening one
    would create it) and a database behind this code's migrations."""
    if isinstance(where, Path) and not where.is_file():
        raise ValueError(f"no database at {where}")
    stores = Backend(where)
    shown = "HARNESS_DATABASE" if isinstance(where, str) else where  # no password
    if not stores.current():  # opening a store would migrate it: a write
        raise ValueError(
            f"the database at {shown} is behind this code: open it with the"
            " harness (just run) first; inspecting never migrates"
        )
    return stores


inspector = App(
    name="just inspect",
    help="Show a thread's runs as a timeline; changes nothing.",
    result_action="return_value",
    exit_on_error=False,
    version_flags=(),
)


@inspector.default
def inspect_options(
    thread: str, /, *, json: Annotated[bool, Parameter(negative=())] = False
) -> tuple[str, bool]:
    """Show THREAD's runs: steps, tool calls, costs, approvals, stamps, trace id
    and every unknown_outcome side effect.

    Parameters
    ----------
    thread
        The thread to inspect.
    json
        Print the inspector's JSON instead of the timeline.
    """
    return thread, json


def inspect(argv: Sequence[str] | None = None) -> int:
    """`just inspect <thread> [--json]` (S8): the thread's timeline from the
    stores at HARNESS_DATABASE; changes nothing. 1 for a database that isn't
    there or a thread with no runs; 64 for a usage error."""
    try:
        given = inspector(argv)
    except CycloptsError:
        return USAGE_ERROR
    if given is None:  # --help
        return 0
    thread, as_json = given
    try:
        report = inspect_thread(_stores(database()), thread)
    except ValueError as error:
        print(f"just inspect: {error}", file=sys.stderr)
        return EXIT["failed"]
    if not report["runs"]:
        print(f"just inspect: thread {thread!r} has no runs", file=sys.stderr)
        return EXIT["failed"]
    print(json.dumps(report) if as_json else render(report))
    return 0


@dataclass(frozen=True)
class ForkOptions:
    thread: str
    from_step: int
    json: bool
    tools: tuple[str, ...]
    runtime: Literal["plain", "langgraph"] | None  # None: the source's
    model: str | None


forker = App(
    name="just fork",
    help="Fork a thread's latest run from step k onto a new thread.",
    result_action="return_value",
    exit_on_error=False,
    version_flags=(),
)


@forker.default
def fork_options(
    thread: str,
    /,
    *,
    from_: Annotated[int, Parameter(name="--from")],
    json: Annotated[bool, Parameter(negative=())] = False,
    tools: Annotated[tuple[str, ...], Parameter(negative=())] = (),
    runtime: Literal["plain", "langgraph"] | None = None,
    model: str | None = None,
) -> ForkOptions:
    """Start a new run on a new thread from THREAD's first k turns.

    Parameters
    ----------
    thread
        The thread whose latest run to fork.
    from_
        k: the root agent's turns to reuse, counted from 1. A paused run's last
        turn moves it to the current code.
    json
        Print one JSON result object instead of the answer.
    tools
        A module whose @tool functions the agents may use; once per module.
    runtime
        The runtime the source ran on: langgraph forks its saved steps, plain
        its recording. Default: the one the thread's latest run used.
    model
        The model every agent calls, replacing its file's.
    """
    return ForkOptions(thread, from_, json, tools, runtime, model)


def fork(argv: Sequence[str] | None = None, *, model: ModelPort | None = None) -> int:
    """`just fork <thread> --from <k> [--json]`, with `just run`'s --tools, --runtime
    and --model: a new run on a new thread from the root agent's first k turns,
    the rest live on the agents in ./agents at HARNESS_CODE_VERSION.
    Exit codes as `just run`'s."""
    try:
        given = forker(argv)
    except CycloptsError:
        return USAGE_ERROR
    if given is None:  # --help
        return 0
    where = database()
    try:
        stores = _stores(where)
        agent = _forked_agent(stores, given.thread)
        runtime = given.runtime or _ran_on(stores, given.thread)
        options = Options(agent, "", given.json, given.tools, runtime, given.model)
        harness = build(
            options, model, spend=_spend_limits(), stores=_harness_stores(where)
        )
    except SETUP_ERRORS as error:
        print(f"just fork: {error}", file=sys.stderr)
        return EXIT["failed"]
    into = str(uuid4())
    try:
        # A command owns its loop, as `main` does; called from a running loop
        # (a caller in async code), it runs the fork on a loop of its own.
        with ThreadPoolExecutor(max_workers=1) as worker:
            fork = harness.fork(given.thread, from_step=given.from_step, into=into)
            status = worker.submit(asyncio.run, fork).result()
    except (ValueError, KeyError) as error:
        print(f"just fork: {error}", file=sys.stderr)
        return EXIT["failed"]
    finally:
        harness.close()
    outcome = result(status, into)
    if given.json:
        print(json.dumps(outcome))
    elif (answer := outcome["answer"]) is not None:
        print(answer if isinstance(answer, str) else json.dumps(answer))
    if note := why(status, into):
        print(note, file=sys.stderr)
    return EXIT[str(outcome["status"])]


def _forked_agent(stores: Backend, thread: str) -> str:
    """The root agent of the thread's latest run, as recorded."""
    events = Outbox(stores.outbox).thread(thread)
    started = stores.recordings.started(events[-1].run_id) if events else None
    if started is None:
        raise ValueError(f"thread {thread!r} has no recorded run to fork")
    return started.agent


def _ran_on(stores: Backend, thread: str) -> Literal["plain", "langgraph"]:
    """The runtime the thread's latest run used: only LangGraphHost keeps a
    stamp log (PlainHost's stamps live in its memory)."""
    return "plain" if stores.stamps.latest(thread) is None else "langgraph"


def _harness_stores(where: Path | str) -> tuple[Path | None, str | None]:
    """The Harness's `home` or `database` for the stores at `where`."""
    if isinstance(where, str):
        return None, where
    if where.name != DEFAULT_DATABASE.name:
        raise ValueError(
            f"HARNESS_DATABASE: a postgresql:// URL or a file named"
            f" {DEFAULT_DATABASE.name}, not {where}"
        )
    return where.parent, None


retention_app = App(
    name="just retention",
    help="Run the retention job once (S9).",
    result_action="return_value",
    exit_on_error=False,
    version_flags=(),
)


@retention_app.default
def retention_options(
    *, dry_run: Annotated[bool, Parameter(negative=())] = False
) -> bool:
    """Delete the contents of every run past its tenant's window, keeping a stub.

    Parameters
    ----------
    dry_run
        List the runs past their window and delete nothing.
    """
    return dry_run


def retention(argv: Sequence[str] | None = None, *, clock: Clock = time.time) -> int:
    """`just retention [--dry-run]`: the retention job once (S9). Windows in days
    per tenant come from HARNESS_RETENTION_DAYS, a JSON object; 30 otherwise.

    Prints one line per run past its window with `--dry-run`, then a count; a bad
    HARNESS_RETENTION_DAYS is a usage error (64)."""
    try:
        dry_run = retention_app(argv)
    except CycloptsError:
        return USAGE_ERROR
    if dry_run is None:  # --help
        return 0
    try:
        raw = os.environ.get(RETENTION_DAYS)
        windows = load_settings().retention_days if raw is None else parse_windows(raw)
    except ValueError as error:
        print(f"just retention: {error}", file=sys.stderr)
        return USAGE_ERROR
    from runtimes.langgraph import LangGraphStores

    stores = LangGraphStores(database())
    now = clock()
    if dry_run:
        runs = due(stores, now=now, windows=windows)
        for run in runs:
            print(
                f"{run.thread_id} {run.run_id} tenant={run.tenant_id}"
                f" ended_at={run.ended_at:.0f}"
            )
        print(f"just retention: {len(runs)} run(s) past their window; nothing deleted")
        return 0
    deleted = retain(stores, now=now, windows=windows)
    print(f"just retention: deleted {deleted} run(s), keeping a stub each")
    return 0


# ---- M3 evals (E3 #227, ADR 0112) ----------------------------------------------


def evals(argv: Sequence[str] | None = None) -> int:
    """`just evals [--agent <name>] [--split dev|held-out|all] [--trials N]
    [--braintrust]`: the agent's cases in `evals/<agent>/cases/` with its scorers
    (`evals/<agent>/scorers.py`), through `run_trials`; prints the report, pass@k
    and pass^k per case and overall, and the cost. `--braintrust` sends the run's
    records with their scores to Braintrust. Exit 0 when it ran, whatever the
    scores; 64 on a usage error."""
    from agents.evals import run_trials
    from contract.evals import Case
    from features.skills import yaml_mapping
    from ports.braintrust import BraintrustExporter
    from ports.otel import OpenTelemetryObserver, otlp_tracer_provider

    command = App(
        name="just evals",
        help="Run eval cases for an example agent.",
        result_action="return_value",
        exit_on_error=False,
        version_flags=(),
    )

    @command.default
    def evaluate(
        *,
        agent: str = "data_agent",
        split: Literal["dev", "held-out", "all"] = "dev",
        trials: int = 1,
        braintrust: Annotated[bool, Parameter(negative=())] = False,
    ) -> int:
        if not agent.isidentifier() or trials < 1:
            raise ValueError("Pass an agent module name and a positive trial count")
        root = Path(__file__).resolve().parents[1]
        cases_dir = root / "evals" / agent / "cases"
        paths = sorted([*cases_dir.glob("*.yaml"), *cases_dir.glob("*.yml")])
        if not paths:
            raise ValueError(f"No YAML cases in {cases_dir}")
        cases = []
        for path in paths:
            case = Case.model_validate(
                yaml_mapping(path.read_text(encoding="utf-8"), document=str(path))
            )
            cases.append(
                case.model_copy(
                    update={
                        "image_files": tuple(
                            path.parent / image for image in case.image_files
                        )
                    }
                )
            )
        scorers = importlib.import_module(f"evals.{agent}.scorers")
        project = root / "examples" / agent
        files = project / "agents"
        model = load_agent_file(files / f"{agent}.md").model or getattr(
            scorers, "MODEL", None
        )
        if model is None:
            raise ValueError(f"{agent} names no model in its agent file or eval suite")
        tools = (
            tools_in(f"examples.{agent}.tools")
            if (project / "tools.py").is_file()
            else []
        )
        sinks = [BraintrustExporter("agent-harness")] if braintrust else []
        provider = (
            otlp_tracer_provider()
            if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
            or os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
            else None
        )
        observer = OpenTelemetryObserver.configured(provider)
        try:
            model_port = PydanticAIModel(model, instrument=provider)
            build_scorers = getattr(scorers, "build_scorers", None)
            graders = (
                scorers.SCORERS if build_scorers is None else build_scorers(model_port)
            )
            with TemporaryDirectory(prefix="harness-eval-cli-") as home:
                harness = Harness.from_dir(
                    files,
                    model=model_port,
                    tools=tools,
                    home=home,
                    observers=() if observer is None else (observer,),
                )
                try:
                    report = asyncio.run(
                        run_trials(
                            harness,
                            cases,
                            graders,
                            agent=agent,
                            trials=trials,
                            split=split,
                            sinks=sinks,
                            fakes=getattr(scorers, "FAKES", {}),
                        )
                    )
                finally:
                    harness.close()
        finally:
            if provider is not None:
                provider.shutdown()
        report.report.print(include_input=False, include_output=False)
        for case in report.cases:
            print(
                f"{case.case_id}  pass@{trials}={case.pass_at_k:.3f}  pass^{trials}={case.pass_hat_k:.3f}"
            )
            if case.error:
                print(f"  {case.error}")
            for trial in case.trials:
                grades = ", ".join(
                    f"{score.grader}={score.value:.3f}" for score in trial.scores
                )
                print(f"  Cost USD {trial.record.usage.cost_usd}  {grades}")
        print(
            f"Overall  pass@{trials}={report.pass_at_k:.3f}  pass^{trials}={report.pass_hat_k:.3f}"
        )
        print(f"Cost USD {report.cost_usd}  Steps {report.steps}")
        return 0

    try:
        return command(argv)
    except (
        CycloptsError,
        OSError,
        ValueError,
        ImportError,
        FailClosed,
        DelegationError,
        RuntimeError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return USAGE_ERROR


if __name__ == "__main__":
    sys.exit(main())
