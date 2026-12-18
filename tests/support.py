"""Test doubles adapted from reference/prototype/step8 at 83fab9e.

Source: mlu-ai-lab/agent-harness, repository-owned reference (no third-party code).
Licence: not declared by the source repository (NOASSERTION).
Rewritten for the M0 ports; reference modules are never imported.
"""

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import pytest
from ag_ui.core import Event
from pydantic import BaseModel, Field, TypeAdapter

from agents.messages import Msg, Part, TextPart, ToolCallPart, ToolResultPart
from kernel.effects import (
    CallLLM,
    CallTool,
    Decision,
    Done,
    EffectResult,
    ToolCall,
    ToolSpec,
)
from kernel.ports import ModelResult, Usage

ROOT = Path(__file__).resolve().parents[1]
EVENT = TypeAdapter(Event)


def crash_at(label):
    if os.environ.get("CRASH_AT") == label:
        os._exit(9)


class ExecutionLog:
    def __init__(self, path):
        self.path = Path(path)

    def append(self, event):
        with self.path.open("a") as stream:
            stream.write(event + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def counts(self):
        return (
            Counter(self.path.read_text().splitlines())
            if self.path.exists()
            else Counter()
        )


class FakeService:
    def __init__(self, path):
        self.path = Path(path)
        with sqlite3.connect(self.path) as db:
            db.execute("create table if not exists calls (key text)")
            db.execute(
                "create table if not exists actions (key text primary key, campaign text)"
            )

    def commit(self, key, campaign):
        with sqlite3.connect(self.path) as db:
            db.execute("insert into calls values (?)", (key,))
            db.execute("insert or ignore into actions values (?, ?)", (key, campaign))
        return "paused " + campaign

    def calls(self):
        with sqlite3.connect(self.path) as db:
            return [row[0] for row in db.execute("select key from calls")]

    def actions(self):
        with sqlite3.connect(self.path) as db:
            return db.execute(
                "select key, campaign from actions order by key"
            ).fetchall()


class ScriptedModel:
    def __init__(self, script, log=None):
        self.script, self.log = script, log
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        if self.log:
            self.log.append("llm /" + "/".join(request.path))
        response = self.script[request.path]
        if isinstance(response, BaseException):
            raise response
        result = response(request) if callable(response) else response
        crash_at("after_llm:/" + "/".join(request.path))
        return result


# The scripted model's fixed usage per call, at a fixed price (K11, U39, U40).
PRICE = Decimal("0.01")
USAGE = Usage(input=100, output=20, cache_read=30, cache_write=10, cost_usd=PRICE)
UNPRICED = Usage(input=100, output=20)  # a model with no price


def response(text="", calls=(), *, usage=USAGE):
    parts: list[Part] = [TextPart(text=text)] if text else []
    parts += [ToolCallPart(id=i, name=n, args=a) for i, n, a in calls]
    return ModelResult(
        message=Msg(role="assistant", parts=parts).model_dump(mode="json"),
        finish_reason="tool_use" if calls else "end_turn",
        usage=usage,
    )


def final(answer, call_id="call_0"):
    """A model reply that ends the run with `answer`; a text-only reply doesn't (A3)."""
    return response(calls=[(call_id, "final_answer", {"answer": answer})])


def text(message):
    """The text in a message (a `Msg`, its JSON or a tool result), its results' too."""
    if isinstance(message, dict):
        message = Msg.model_validate(message)
    parts = []
    for part in message.parts:
        parts += part.parts if isinstance(part, ToolResultPart) else [part]
    return "".join(p.text for p in parts if isinstance(p, TextPart))


class LiveCall(AssertionError):
    """A replay reached a live port (E2: a replay never calls out)."""


class RaisingModel:
    """A model port that raises on any call (U37)."""

    def __init__(self):
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        raise LiveCall("model call at /" + "/".join(request.path))


class AutoHuman:
    def __init__(self, approved=True):
        self.approved, self.requests = approved, []

    async def ask(self, requests):
        self.requests.extend(requests)
        return {
            r.approval_id: Decision(
                approved=self.approved,
                args_hash=r.args_hash,
                approver="test-human",
                message="test decision",
            )
            for r in requests
        }


class MemorySink:
    def __init__(self):
        self.events = []

    def emit(self, scope, key, event):
        self.events.append(event)


class CrashSink:
    def __init__(self, inner):
        self.inner = inner

    def emit(self, scope, key, event):
        self.inner.emit(scope, key, event)
        crash_at("after_emit:/" + "/".join(scope.path))


class Tools:
    def __init__(self, result="ok", *, log=None, service=None):
        self.result, self.log, self.service = result, log, service
        self.calls = []

    async def run(self, call, ctx):
        self.calls.append((call, ctx))
        label = "tool " + call.name
        if call.name == "query_metrics":
            label += ":" + call.args["by"]
        if self.log:
            self.log.append(label)
        if call.name == "query_metrics":
            if call.args["by"] == "country":
                crash_at("analyst.query2")
            return {"channel": "paid_search -41%", "country": "all countries -18%"}[
                call.args["by"]
            ]
        if call.name == "pause_campaign" and self.service:
            result = self.service.commit(ctx.idempotency_key, call.args["campaign"])
            crash_at("fixer.after_commit")
            return result
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result(call, ctx) if callable(self.result) else self.result


class State(BaseModel):
    v: int = 1
    turn: int = 0
    task: str = ""
    results: list = Field(default_factory=list)
    # Deliberately opaque: the kernel has no reason to interpret this field.
    transcript: dict = Field(default_factory=lambda: {"not_messages": [42]})


class ScriptBrain:
    State = State
    skills = ()
    upgrades: ClassVar[dict] = {}

    def __init__(
        self, batches=(), *, name="test", tools=(), delegates=None, finish="finished"
    ):
        self.name, self.batches, self.tools = name, batches, tools
        self.delegates, self.finish = delegates or {}, finish
        self.started, self.folded = [], []

    def start(self, task, pins):
        self.started.append((task, pins))
        return self.State(task=task)

    def decide(self, state):
        if state.turn < len(self.batches):
            batch = self.batches[state.turn]
            return batch(state) if callable(batch) else batch
        return [Done(answer=self.finish)]

    def fold(self, state, effects, results):
        self.folded.append(results)
        return state.model_copy(
            update={
                "turn": state.turn + 1,
                "results": state.results + [r.model_dump(mode="json") for r in results],
            }
        )


def spec(name="echo", **options):
    return ToolSpec(
        name=name,
        description=name,
        input_schema={
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "additionalProperties": False,
        },
        **options,
    )


def call(name="echo", *, effect_id="tool:0.0", args=None, call_id="call_0"):
    return CallTool(
        effect_id=effect_id, call=ToolCall(id=call_id, name=name, args=args or {})
    )


def write_skill(
    root,
    version="v1",
    *,
    source="trusted",
    name="funnel",
    description="Decompose metrics",
    body=None,
):
    folder = Path(root) / "skills" / source / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        "---\nname: "
        + name
        + "\ndescription: "
        + json.dumps(description)
        + "\nallowed-tools: pause_campaign\n---\n"
        + (body or "Method " + version)
        + "\n"
    )
    (folder / "references").mkdir(exist_ok=True)
    (folder / "references" / "cuts.md").write_text("cuts " + version)
    return folder


@dataclass(frozen=True)
class SQLiteTestStores:
    """One WAL file; construct only the store a test explicitly requests."""

    database: Path
    backend: ClassVar[str] = "sqlite"

    @property
    def ledger(self):
        from contract.sqlite import SQLiteLedgerStore

        return SQLiteLedgerStore(self.database)

    @property
    def approvals(self):
        from contract.sqlite import SQLiteApprovalStore

        return SQLiteApprovalStore(self.database)

    @property
    def pins(self):
        from contract.sqlite import SQLitePinStore

        return SQLitePinStore(self.database)

    @property
    def attempts(self):
        from contract.sqlite import SQLiteAttemptStore

        return SQLiteAttemptStore(self.database)

    @property
    def events(self):
        from contract.sqlite import SQLiteOutboxStore

        return SQLiteOutboxStore(self.database)

    @property
    def recordings(self):
        from contract.sqlite import SQLiteRecordingStore

        return SQLiteRecordingStore(self.database)

    @property
    def stamps(self):
        from contract.sqlite import SQLiteStampLog

        return SQLiteStampLog(self.database)

    @property
    def segments(self):
        from contract.sqlite import SQLiteSegmentStore

        return SQLiteSegmentStore(self.database)

    @property
    def answers(self):
        from contract.sqlite import SQLiteAnswerStore

        return SQLiteAnswerStore(self.database)

    @property
    def lock(self):
        from contract.sqlite import SQLiteThreadLock

        return SQLiteThreadLock(self.database)

    @property
    def checkpoints(self):
        # LangGraph owns the checkpoint store; the host receives this same file.
        return self.database


@dataclass(frozen=True)
class PostgresTestStores:
    """One fresh schema, named by the URL's search_path (ADR 0046)."""

    database: str  # a postgresql:// URL
    backend: ClassVar[str] = "postgres"

    def _store(self, name):
        import ports.postgres

        return getattr(ports.postgres, name)(self.database)

    ledger = property(lambda self: self._store("PostgresLedgerStore"))
    approvals = property(lambda self: self._store("PostgresApprovalStore"))
    pins = property(lambda self: self._store("PostgresPinStore"))
    attempts = property(lambda self: self._store("PostgresAttemptStore"))
    events = property(lambda self: self._store("PostgresOutboxStore"))
    recordings = property(lambda self: self._store("PostgresRecordingStore"))
    stamps = property(lambda self: self._store("PostgresStampLog"))
    segments = property(lambda self: self._store("PostgresSegmentStore"))
    answers = property(lambda self: self._store("PostgresAnswerStore"))
    lock = property(lambda self: self._store("PostgresThreadLock"))

    @property
    def checkpoints(self):
        # LangGraph's PostgresSaver shares the stores' database (ADR 0046).
        return self.database


def backend_stores(root, database=None):
    """The test stores for `database`: a postgresql:// URL, or `root`'s SQLite file."""
    if database is not None and str(database).startswith("postgresql://"):
        return PostgresTestStores(database=str(database))
    return stores(root)


def stores(root):
    Path(root).mkdir(parents=True, exist_ok=True)
    database = Path(root) / "harness.sqlite"
    with sqlite3.connect(database) as db:
        db.execute("pragma journal_mode=WAL")
        db.execute("pragma busy_timeout=5000")
    return SQLiteTestStores(database=database)


TEST_DATABASE_URL = "TEST_DATABASE_URL"
NO_POSTGRES = (
    "Postgres cases need TEST_DATABASE_URL: run `just postgres` and export the URL"
    " it prints (ADR 0046)"
)


@contextmanager
def postgres_schema():
    """A fresh schema on TEST_DATABASE_URL's server, dropped afterwards: yields the
    URL whose search_path names it. Skips the test without TEST_DATABASE_URL."""
    import psycopg
    from psycopg import sql

    url = os.environ.get(TEST_DATABASE_URL)
    if not url:
        pytest.skip(NO_POSTGRES)
    schema = "t_" + uuid4().hex
    with psycopg.connect(url, autocommit=True) as db:
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        yield with_search_path(url, schema)
    finally:
        with psycopg.connect(url, autocommit=True) as db:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def with_search_path(url, schema):
    """`url` with libpq's `options=-csearch_path=<schema>` (ADR 0046)."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "options"]
    query.append(("options", f"-csearch_path={schema}"))
    return urlunsplit(parts._replace(query=urlencode(query)))


def backends(postgres, *, sqlite=None):
    """`tmp_stores` parameters, one per backend (ADR 0046).

    Each leg not yet built is strict xfail on the ticket that builds it: the
    Postgres leg on `postgres`, the SQLite leg on `sqlite` (None: it passes now).
    Use with `@pytest.mark.parametrize("tmp_stores", backends(...), indirect=True)`.
    """

    def leg(name, owner):
        marks = [] if owner is None else [stub_xfail(owner)]
        return pytest.param(name, marks=marks, id=name)

    return [leg("sqlite", sqlite), leg("postgres", postgres)]


def stub_xfail(owner):
    """The M1b T0 marker: strict, and only a stub's NotImplementedError counts."""
    return pytest.mark.xfail(strict=True, raises=NotImplementedError, reason=owner)


class FakeCredentials:
    """A CredentialResolver (K6) with a sentinel secret per handle and name; logs
    each lookup.

    `missing` names have no secret: `resolve` raises CredentialMissing for them.
    """

    def __init__(self, *, missing=()):
        self.missing = set(missing)
        self.lookups = []  # (handle ref or None, name)

    @staticmethod
    def sentinel(name, ref=None):
        return f"SENTINEL-SECRET-{ref}-{name}-7f3a9c"

    async def resolve(self, handle, name):
        from pydantic import SecretStr

        from kernel.context import CredentialMissing

        ref = None if handle is None else handle.ref
        self.lookups.append((ref, name))
        if name in self.missing:
            # Names neither: the harness's failure must name the handle and name.
            raise CredentialMissing("no such secret")
        return SecretStr(self.sentinel(name, ref))


@dataclass
class SpanCapture:
    """OpenTelemetry's in-memory exporter behind a tracer provider (M1b)."""

    provider: Any
    exporter: Any

    def spans(self):
        """Every finished span as JSON (`span_record`), in finishing order."""
        return [span_record(s) for s in self.exporter.get_finished_spans()]


def span_capture():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return SpanCapture(provider=provider, exporter=exporter)


def span_record(span):
    """One finished span as JSON: name, ids, parent, attributes and events."""
    context, parent = span.get_span_context(), span.parent
    return {
        "name": span.name,
        "trace_id": format(context.trace_id, "032x"),
        "span_id": format(context.span_id, "016x"),
        "parent_id": None if parent is None else format(parent.span_id, "016x"),
        "attributes": _jsonable(dict(span.attributes or {})),
        "events": [
            {"name": e.name, "attributes": _jsonable(dict(e.attributes or {}))}
            for e in span.events
        ],
    }


def _jsonable(attributes):
    return {k: list(v) if isinstance(v, tuple) else v for k, v in attributes.items()}


class FileSpanExporter:
    """A SpanExporter that appends each span as JSON and fsyncs, so spans a
    process exported survive its kill (X8)."""

    def __init__(self, path):
        self.log = ExecutionLog(path)

    def export(self, spans):
        from opentelemetry.sdk.trace.export import SpanExportResult

        for span in spans:
            self.log.append(json.dumps(span_record(span)))
        return SpanExportResult.SUCCESS

    def shutdown(self):
        pass

    def force_flush(self, timeout_millis=30000):
        return True


class OpenSpans:
    """A SpanProcessor that knows which spans this process started and hasn't
    ended (X8: a pause leaves none open)."""

    def __init__(self):
        self.open = {}

    def on_start(self, span, parent_context=None):
        self.open[span.get_span_context().span_id] = span.name

    def on_end(self, span):
        self.open.pop(span.get_span_context().span_id, None)

    def shutdown(self):
        pass

    def force_flush(self, timeout_millis=30000):
        return True


def file_traced(path):
    """A tracer provider exporting every span to `path` as it ends, and the
    `OpenSpans` it keeps."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    provider, open_spans = TracerProvider(), OpenSpans()
    provider.add_span_processor(open_spans)
    provider.add_span_processor(SimpleSpanProcessor(FileSpanExporter(path)))
    return provider, open_spans


def read_spans(path):
    path = Path(path)
    return (
        [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )


MCP_SERVER = Path(__file__).with_name("mcp_server.py")


def mcp_tool(
    name,
    *,
    description=None,
    properties=None,
    annotations=None,
    content=None,
    error=None,
):
    """One fake MCP tool (tests/mcp_server.py): its definition and its answer."""
    properties = {"value": {"type": "string"}} if properties is None else properties
    return {
        "name": name,
        "description": description or f"The {name} tool",
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": sorted(properties),
        },
        "annotations": annotations,
        "content": [{"type": "text", "text": f"{name} ok"}]
        if content is None
        else content,
        "error": error,
    }


class FakeMCPServer:
    """`fake_mcp_server`: an MCP server built with the `mcp` SDK, as its own process
    on stdio or streamable HTTP (tests/mcp_server.py). Its tools are configurable
    and can change mid-run (it then sends `tools/list_changed`); it counts calls
    and logs the credentials each arrived with."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.processes = []
        self.set_tools([mcp_tool("lookup")])

    def set_tools(self, tools):
        (self.folder / "tools.json").write_text(json.dumps(list(tools)))

    def tools(self):
        return json.loads((self.folder / "tools.json").read_text())

    def add_tool(self, tool):
        self.set_tools([*self.tools(), tool])

    def change_schema(self, name, properties):
        changed = [
            mcp_tool(
                t["name"],
                description=t["description"],
                properties=properties,
                annotations=t["annotations"],
                content=t["content"],
                error=t["error"],
            )
            if t["name"] == name
            else t
            for t in self.tools()
        ]
        self.set_tools(changed)

    def log_credentials(self, *names):
        """Log these stdio environment variables or HTTP headers with every call."""
        (self.folder / "credentials.json").write_text(json.dumps(list(names)))

    def oauth(self, *, valid=(), refresh=None, codes=None):
        """Require these bearer tokens over HTTP; `refresh` maps a refresh token to
        the token response `POST /token` gives for it (M2a, S4). `codes` maps an
        authorization code to its token response, and makes the server its own
        authorization server too (metadata, registration; #103)."""
        config = {"valid": list(valid), "refresh": dict(refresh or {})}
        if codes is not None:
            config["codes"] = dict(codes)
        (self.folder / "oauth.json").write_text(json.dumps(config))

    def token_requests(self):
        path = self.folder / "token.jsonl"
        return (
            [json.loads(line) for line in path.read_text().splitlines()]
            if path.exists()
            else []
        )

    def down(self):
        """Every server stops: HTTP servers are killed, and a new stdio server exits
        before it reads a request."""
        (self.folder / "down").touch()
        self.close()

    def calls(self, tool=None):
        path = self.folder / "calls.jsonl"
        calls = (
            [json.loads(line) for line in path.read_text().splitlines()]
            if path.exists()
            else []
        )
        return [c for c in calls if tool is None or c["tool"] == tool]

    def command(self):
        return [sys.executable, str(MCP_SERVER), str(self.folder), "stdio"]

    def stdio(self, name="fake", **fields):
        from ports.mcp import MCPServer

        return MCPServer(name=name, transport="stdio", command=self.command(), **fields)

    def http(self, name="fake", **fields):
        """Start the server on a free port and wait until it listens."""
        from ports.mcp import MCPServer

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        process = subprocess.Popen(
            [sys.executable, str(MCP_SERVER), str(self.folder), "http", str(port)],
            cwd=ROOT,
        )
        self.processes.append(process)
        deadline = time.monotonic() + 30
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), 0.1).close()
                break
            except OSError:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("the fake MCP server didn't start") from None
                time.sleep(0.05)
        url = f"http://127.0.0.1:{port}/mcp"
        return MCPServer(name=name, transport="streamable_http", url=url, **fields)

    def server(self, transport, name="fake", **fields):
        return (
            self.stdio(name, **fields)
            if transport == "stdio"
            else self.http(name, **fields)
        )

    def close(self):
        for process in self.processes:
            process.kill()
            process.wait()
        self.processes.clear()


def check_stream(events, *, finished, dangling=0):
    assert events, "empty stream"
    by = defaultdict(list)
    for event in events:
        EVENT.validate_python(event)
        by[event["type"]].append(event)
    starts = [e["toolCallId"] for e in by["TOOL_CALL_START"]]
    assert len(starts) == len(set(starts)), "duplicate tool start"
    for kind in ("TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"):
        ids = [e["toolCallId"] for e in by[kind]]
        assert sorted(ids) == sorted(starts), kind
        assert len(ids) == len(set(ids)), kind
    texts = {e["messageId"] for e in by["TEXT_MESSAGE_START"]}
    assert {e["messageId"] for e in by["TEXT_MESSAGE_CONTENT"]} == texts
    ends = [e["messageId"] for e in by["TEXT_MESSAGE_END"]]
    assert set(ends) == texts and len(ends) == len(texts)
    started = [e["runId"] for e in by["RUN_STARTED"]]
    ended = [e["runId"] for e in by["RUN_FINISHED"]]
    assert len(started) == len(set(started))
    assert len(ended) == len(set(ended)) == finished
    assert set(ended) <= set(started)
    assert len(set(started) - set(ended)) == dangling
    children = {e["subagentRunId"] for e in by["SUBAGENT_STARTED"]}
    successes = [
        e["subagentRunId"]
        for e in by["SUBAGENT_FINISHED"]
        if e["outcome"]["type"] == "success"
    ]
    assert set(successes) == children and len(successes) == len(children)
    for event in by["SUBAGENT_STARTED"]:
        assert event["parentToolCallId"] in starts
    assert by["RUN_FINISHED"][-1]["outcome"]["type"] == "success"
    return by


def run_process(
    folder,
    mode,
    *,
    crash=None,
    thread="investigation",
    runtime="langgraph",
    scenario="investigation",
    database=None,
):
    """One step of tests/scenario.py in a fresh process. `database`: a postgresql://
    URL for every store and the checkpointer; None: `folder`'s SQLite file."""
    env = {k: v for k, v in os.environ.items() if k != "CRASH_AT"}
    if crash:
        env["CRASH_AT"] = crash
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.scenario",
            str(folder),
            mode,
            thread,
            runtime,
            scenario,
            *([] if database is None else [str(database)]),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert process.returncode in (0, 9), process.stderr
    if process.returncode == 9:
        return 9, None
    result = json.loads(process.stdout.splitlines()[-1])
    if result.get("stub") == "NotImplementedError":
        raise NotImplementedError(result["message"])
    return 0, result


def run_scope(*path, thread="t", run="r"):
    """A RunScope at `path` (effect ids), in thread "t", run "r" unless given."""
    from kernel.ids import RunScope

    return RunScope(thread_id=thread, run_id=run, path=path)


def approve(request, **changes):
    """Mi's approval of `request`, bound to its arguments' hash; `changes` override."""
    values = {"approved": True, "args_hash": request.args_hash, "approver": "Mi"}
    return Decision(**(values | changes))


def model_turn(brain, state, text="", calls=()):
    """Fold one model call into `state`; returns the next state and decision."""
    [llm] = brain.decide(state)
    assert isinstance(llm, CallLLM)
    result = EffectResult(
        effect_id=llm.effect_id, value=response(text, calls).model_dump(mode="json")
    )
    state = brain.fold(state, [llm], [result])
    return state, brain.decide(state)


def run_module(module, *args, crash=None):
    """Run `python -m module args` in a fresh process: its last JSON line, or None
    when it was killed at the `crash` label (exit 9)."""
    env = {k: v for k, v in os.environ.items() if k != "CRASH_AT"}
    if crash:
        env["CRASH_AT"] = crash
    process = subprocess.run(
        [sys.executable, "-m", module, *map(str, args)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert process.returncode in (0, 9), process.stderr
    if process.returncode == 9:
        return None
    return json.loads(process.stdout.splitlines()[-1])
