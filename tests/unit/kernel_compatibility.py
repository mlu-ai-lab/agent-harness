"""Pinned #315 scenarios and native row capture for both checkpoint stores."""

import asyncio
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import psycopg
from psycopg import sql

from agents.toolloop import ToolLoopBrain
from contract.approvals import ApprovalsExtension
from contract.ledger import LedgerExtension
from contract.outbox import Outbox
from features.spend import SpendLimits
from kernel.effects import ApprovalRequest, Choice
from kernel.ports import Paused
from ports.agui import AgUiSink
from ports.jsonschema import JsonSchemaValidator
from ports.replay import Recorder
from runtimes.langgraph import _saver
from runtimes.wiring import Backend
from tests.harness import host
from tests.spend_limits_scenario import ALICE, LIMIT, TALLY, script
from tests.support import (
    CrashSink,
    ExecutionLog,
    ScriptedModel,
    Tools,
    approve,
    final,
    postgres_schema,
    response,
    run_module,
    spec,
)
from tests.unit.lost_call_driver import SCRIPT, TURNS, ShowingBrain

FIXTURES = Path(__file__).with_name("kernel_compatibility_fixtures")
BASE = "0a797122"
SCENARIOS = ("approval", "kept_charge", "spend")
THREAD = "compat"
WINDOW_TIME = 1_800_000_000.0


def open_db(database):
    return (
        sqlite3.connect(database)
        if isinstance(database, Path)
        else psycopg.connect(database)
    )


def sqlite_value(value):
    return {"hex": value.hex()} if isinstance(value, bytes) else value


def rows(database):
    """Retain backend-native checkpoint bytes, task ids, and row payloads."""
    with closing(open_db(database)) as db:
        if isinstance(db, sqlite3.Connection):
            tables = db.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name"
            )
            for (name,) in tables:
                if name == "harness_migrations":
                    continue
                result = db.execute(f'SELECT * FROM "{name}" ORDER BY rowid')
                columns = [column[0] for column in result.description]
                for row in result:
                    yield name, dict(zip(columns, map(sqlite_value, row), strict=True))
        else:
            for (name,) in db.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
                " ORDER BY tablename"
            ):
                if name in {"harness_migrations", "checkpoint_migrations"}:
                    continue
                query = sql.SQL("SELECT to_jsonb(t) FROM {} t ORDER BY ctid").format(
                    sql.Identifier(name)
                )
                for (row,) in db.execute(query):
                    yield name, row


def restore(database, fixture, *, without_stamps=False):
    with fixture.open() as stream, closing(open_db(database)) as db, db:
        metadata = json.loads(next(stream))
        assert metadata["base"] == BASE
        if isinstance(db, sqlite3.Connection):
            for line in stream:
                table, row = json.loads(line)
                if without_stamps and table in {
                    "langgraph_stamps",
                    "langgraph_runs",
                }:
                    continue
                # The fixture is trusted test data. Values still go through parameters.
                columns = ", ".join(f'"{column}"' for column in row)
                parameters = ", ".join("?" for _ in row)
                db.execute(
                    f'INSERT INTO "{table}" ({columns}) VALUES ({parameters})',
                    tuple(
                        bytes.fromhex(value["hex"])
                        if isinstance(value, dict)
                        else value
                        for value in row.values()
                    ),
                )
            return metadata
        for line in stream:
            table, row = json.loads(line)
            if without_stamps and table in {"langgraph_stamps", "langgraph_runs"}:
                continue
            query = sql.SQL(
                "INSERT INTO {table} ({columns}) OVERRIDING SYSTEM VALUE"
                " SELECT {columns} FROM jsonb_populate_record(NULL::{table}, %s::jsonb)"
            ).format(
                table=sql.Identifier(table),
                columns=sql.SQL(", ").join(map(sql.Identifier, row)),
            )
            db.execute(query, (json.dumps(row),))
        for table, column in db.execute(
            "SELECT table_name, column_name FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND is_identity = 'YES'"
        ):
            maximum = db.execute(
                sql.SQL("SELECT max({}) FROM {}").format(
                    sql.Identifier(column), sql.Identifier(table)
                )
            ).fetchone()
            if maximum is not None and maximum[0] is not None:
                db.execute(
                    "SELECT setval(pg_get_serial_sequence(%s, %s), %s)",
                    (sql.Identifier(table).as_string(db), column, maximum[0]),
                )
        return metadata


def build(database, folder, scenario, *, spend_enabled):
    backend = Backend(database)
    log = ExecutionLog(folder / "executions.log")
    guard = None
    if scenario == "approval":
        tools = [
            spec("echo"),
            spec("check"),
            spec(
                "publish",
                risk="write",
                requires_approval=True,
                approval_ttl_s=315_360_000,
            ),
        ]
        brain = ToolLoopBrain("lead", "Publish only with approval.", tools)
        model_script = {
            ("llm:0",): response(
                calls=[
                    ("echo", "echo", {"value": "draft"}),
                    ("check", "check", {"value": "review"}),
                    ("publish", "publish", {"value": "approved copy"}),
                ]
            ),
            ("llm:1",): final("Published."),
        }
    elif scenario == "kept_charge":
        brain = ShowingBrain(TURNS, tools=[spec("record", risk="write")])
        model_script = SCRIPT
    else:
        brain = ToolLoopBrain("lead", "Tally.", [TALLY])
        model_script = script()
        # Keep the old pause in the same UTC window on every later readback.
        guard = SpendLimits([LIMIT], backend.spend, clock=lambda: WINDOW_TIME)
    runtime = host(
        folder,
        [brain],
        runtime="langgraph",
        model=ScriptedModel(model_script, log),
        tools=Tools(log=log),
        sink=CrashSink(AgUiSink(Outbox(backend.outbox))),
        observers=[Recorder(backend.recordings)],
        extensions=[
            LedgerExtension(backend.ledger),
            ApprovalsExtension(backend.approvals),
        ],
        validator=JsonSchemaValidator(),
        attempts=backend.attempts,
        database=database,
        spend=guard if spend_enabled else None,
    )
    return runtime, backend, guard, log, brain.name


def event_keys(database):
    with closing(open_db(database)) as db:
        return [key for (key,) in db.execute("SELECT key FROM outbox ORDER BY seq")]


async def readback(runtime, backend, guard, log):
    latest = backend.stamps.latest(THREAD)
    assert latest is not None
    run_id, _ = latest
    recorded = backend.recordings
    started = recorded.started(run_id)
    assert started is not None
    return {
        "profile": started.model_dump(mode="json"),
        "stamps": [
            [list(path), [stamp.model_dump(mode="json") for stamp in stamps]]
            for path, stamps in sorted((await runtime.stamps(THREAD)).items())
        ],
        "recordings": [
            row.model_dump(mode="json")
            for row in sorted(
                recorded.run(run_id), key=lambda entry: (entry.path, entry.attempt)
            )
        ],
        "decisions": [
            row.model_dump(mode="json") for row in recorded.decisions(run_id)
        ],
        "event_keys": event_keys(backend.database),
        "calls": dict(log.counts()),
        "execution_order": log.path.read_text().splitlines()
        if log.path.exists()
        else [],
        "spent": str(await guard.spent(ALICE, "user:day")) if guard else None,
    }


async def step(database, folder, scenario, mode, paused_wire=None):
    runtime, backend, guard, log, name = build(
        database, folder, scenario, spend_enabled=mode != "no_spend"
    )
    if mode == "init":
        # Open the stores used by the runtime on start/resume before loading native rows.
        _ = backend.inbox, backend.segments, backend.answers, backend.threads
        with _saver(backend.database) as saver:
            saver.get_tuple(
                {"configurable": {"thread_id": THREAD, "checkpoint_ns": ""}}
            )
        return {}
    if mode == "inspect":
        return await readback(runtime, backend, guard, log)
    if mode == "start":
        status = await runtime.start(
            THREAD,
            name,
            "Compatibility test.",
            context=ALICE if scenario == "spend" else None,
            max_cost_usd=0.05 if scenario == "kept_charge" else None,
        )
        return status.model_dump(mode="json")
    answers = {}
    if paused_wire is not None:
        [request] = Paused.model_validate_json(paused_wire).requests
        if isinstance(request, ApprovalRequest):
            answers[request.approval_id] = approve(request)
        else:
            answers[request.question_id] = Choice(option_id="allow", answerer="test")
    if mode in {"refuse", "accept", "no_spend"}:
        try:
            await runtime.resume(THREAD, answers, accept_new_version=mode == "accept")
        except RuntimeError as error:
            return {"error": str(error), "calls": dict(log.counts())}
        raise AssertionError("Resume unexpectedly accepted missing capability")
    status = await runtime.resume(THREAD, answers)
    return {
        "status": status.model_dump(mode="json"),
        **await readback(runtime, backend, guard, log),
    }


def capture(database, folder, scenario, backend_name):
    folder.mkdir()
    driver = "tests.unit.kernel_compatibility"
    args = (database, folder, scenario)
    paused = None
    if scenario == "kept_charge":
        assert run_module(driver, *args, "start", crash="after_llm:/llm:2") is None
        assert run_module(driver, *args, "resume", crash="after_emit:/llm:2") is None
    else:
        paused = run_module(driver, *args, "start")
        assert paused is not None and len(paused["requests"]) == 1
    log = folder / "executions.log"
    paid = {
        key: count
        for key, count in ExecutionLog(log).counts().items()
        if key.startswith("llm ")
    }
    log.unlink()  # Observe only additional calls at readback.
    before = run_module(driver, *args, "inspect")
    captured = list(rows(database))
    after = run_module(driver, *args, "resume", json.dumps(paused))
    assert after is not None and after["status"]["result"]["status"] == "done"
    fixture = FIXTURES / f"{scenario}.{backend_name}.jsonl"
    with fixture.open("w") as output:
        for row in [
            {
                "base": BASE,
                "paused": paused,
                "paid_before": paid,
                "before": before,
                "after": after,
            },
            *captured,
        ]:
            print(json.dumps(row, sort_keys=True, separators=(",", ":")), file=output)


if __name__ == "__main__":
    if sys.argv[1] == "capture":
        destination = Path(sys.argv[2])
        FIXTURES.mkdir(exist_ok=True)
        for case in SCENARIOS:
            target = destination / f"{case}-sqlite"
            capture(target / "harness.sqlite", target, case, "sqlite")
            with postgres_schema() as url:
                capture(url, destination / f"{case}-postgres", case, "postgres")
    else:
        os.environ.pop("HARNESS_CODE_VERSION", None)
        db, folder, scenario, mode, *paused_wire = sys.argv[1:]
        database = db if db.startswith("postgresql://") else Path(db)
        paused = paused_wire[0] if paused_wire and paused_wire[0] != "null" else None
        print(
            json.dumps(
                asyncio.run(step(database, Path(folder), scenario, mode, paused))
            )
        )
