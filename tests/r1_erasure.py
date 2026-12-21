"""Bind the erasure acceptance tests to real stores and a synthetic trace sink."""

import asyncio
import json
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import time

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)

from agents.harness import Harness
from contract.erasure import EraseStore, contains_code
from contract.evals import Case, Environment, SavedEvalCase
from contract.memory import scope_key
from kernel.context import RunContext
from ports.harness import HarnessMemory
from ports.otel import OpenTelemetryObserver
from runtimes.langgraph import LangGraphStores
from server.app import create_app
from server.erase_cli import erase
from tests.r1 import PRIMARY, Reader, ReaderSource, Run, lookup_model
from tests.r1_destinations import DeploymentAuth
from tests.r1_masking import TENANT, masking_server
from tests.server import API, FINAL, agent_folder
from tests.support import ScriptedModel, final, span_record


class TraceBackend(SpanExporter):
    """The external trace endpoint double. Keep its state across a test restart."""

    def __init__(self, path):
        self.path = path

    def _read(self):
        return (
            json.loads(self.path.read_text())
            if self.path.exists()
            else {"traces": {}, "removed": {}}
        )

    def _write(self, state):
        staged = self.path.with_suffix(".next")
        staged.write_text(json.dumps(state))
        staged.replace(self.path)

    def export(self, spans):
        state = self._read()
        for span in spans:
            payload = span_record(span)
            state["traces"].setdefault(payload["trace_id"], []).append(payload)
        self._write(state)
        return SpanExportResult.SUCCESS

    def matching(self, code):
        return [
            trace
            for trace in self._read()["traces"].values()
            if contains_code(trace, code)
        ]

    def erase_by_code(self, tenant, code):
        assert tenant == TENANT
        state = self._read()
        matching = [
            key for key, trace in state["traces"].items() if contains_code(trace, code)
        ]
        for key in matching:
            del state["traces"][key]
        state["removed"][code] = state["removed"].get(code, 0) + len(matching)
        self._write(state)
        return state["removed"][code]


def trace_adapter(root):
    backend = TraceBackend(root / "trace-fixture.json")
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(backend))
    return OpenTelemetryObserver(provider, content=True, erasure=backend), backend


class AdminAuth(DeploymentAuth):
    def authenticate(self, headers):
        caller = super().authenticate(headers)
        if caller.user_id == "admin":
            return caller.model_copy(update={"deployment_role": "admin"})
        return caller


def memory_scope(tenant=TENANT):
    return scope_key(RunContext(tenant_id=tenant, memory_scope="tenant"), "lead")


class RetentionServer:
    def __init__(self, api, sink, trace_backend):
        self.api, self.sink, self.trace_backend = api, sink, trace_backend
        self.stores = LangGraphStores(api.database, pool=api.harness.pool)
        self.memory = []

    async def sign_in(self, identity):
        return self.api.client(identity, TENANT)

    async def _refresh_memory(self):
        self.memory = await self.api.harness.memory.recall(memory_scope(), "")

    async def run(self, caller, *, task="Look up a synthetic reader"):
        thread, run_id, _ = await self.api.start(caller, "lead", task)
        await self.api.wait(caller, thread, run_id, *FINAL)
        await self._refresh_memory()
        return Run(thread, run_id, self.api.harness.record(run_id).answer)

    async def settings(self, caller):
        from tests.r1 import Settings

        response = await caller.get("/settings")
        response.raise_for_status()
        data = response.json()
        return Settings(data["real_data"], data["retention_days"], {})

    async def erase(self, caller, identifier):
        response = await caller.post("/erasure", json={"identifier": identifier})
        await self._refresh_memory()
        return response

    async def erase_command(self, admin, identifier):
        receipt = await erase(admin, identifier)
        await self._refresh_memory()
        return receipt.model_dump()

    def observe(self, run):
        return {
            "memory": self.memory,
            "run_records": self.record(run),
            "recordings": self.stores.recordings.run(run.run_id),
            "sessions": self.stores.outbox.thread(run.thread_id, 0, tenant_id=TENANT),
            "traces": self.trace_backend.matching(run.answer),
        }

    def audit(self):
        return self.sink.read(self.sink.path)

    async def retention(self):
        response = await (await self.sign_in("admin")).post("/retention")
        response.raise_for_status()

    def record(self, run):
        try:
            return self.api.harness.record(run.run_id)
        except ValueError:
            return None

    def retention_stub(self, run):
        return self.stores.retention.get(run.thread_id, run.run_id)

    async def save_eval_case(self, admin, run):
        response = await admin.post(
            f"/threads/{run.thread_id}/runs/{run.run_id}/eval-case"
        )
        response.raise_for_status()
        return response.json()["case_id"]

    def eval_case(self, case_id):
        return self.api.harness.saved_eval_case(TENANT, case_id)


@asynccontextmanager
async def retention_server(root, *, model, source, clock, retention_days):
    trace, backend = trace_adapter(root)
    model = model or (
        lookup_model() if source else ScriptedModel({("llm:0",): final("Complete")})
    )
    clock = clock or time

    def app(harness):
        return create_app(harness, auth=AdminAuth(), retention_clock=clock)

    with pytest.MonkeyPatch.context() as env:
        env.delenv("HARNESS_RETENTION_DAYS", raising=False)
        env.delenv("HARNESS_REAL_DATA_RETENTION_DAYS", raising=False)
        if retention_days is not None:
            env.setenv("HARNESS_REAL_DATA_RETENTION_DAYS", str(retention_days))
        try:
            async with masking_server(
                root,
                model=model,
                source=source or ReaderSource(PRIMARY),
                other_source=None,
                tool_fields=("reader_id",),
                source_fields=("reader_id",),
                secret_store=None,
                key_path="synthetic-source",
                observer=trace,
                build_app=app,
                erasure_stores={"traces": trace},
            ) as server:
                yield RetentionServer(server.api, server.sink, backend)
        finally:
            trace.provider.shutdown()


@dataclass
class Store:
    seed: Callable[[Reader], None]
    read: Callable[[str], Sequence[object]]
    binding: EraseStore

    def erase_by_code(self, code):
        return self.binding.erase_by_code(TENANT, code)


@contextmanager
def erasure_stores(database, root):
    stores = LangGraphStores(database)
    bindings = stores.erase_stores()
    trace, exported = trace_adapter(root)
    memory = HarnessMemory(database)
    ids = root / "fixtures.json"
    manifest = json.loads(ids.read_text()) if ids.exists() else {}

    async def seed_run(reader):
        if reader.code in manifest:
            return
        text = f"{reader.code} {reader.note}"
        with pytest.MonkeyPatch.context() as env:
            config = root / "contract.toml"
            config.touch()
            env.setenv("HARNESS_CONFIG", str(config))
            env.setenv("HARNESS_REAL_DATA", "false")
            harness = Harness.from_dir(
                agent_folder(
                    root,
                    {
                        "lead": "---\ndescription: Synthetic reader\n---\nRepeat the fixture."
                    },
                ),
                runtime="langgraph",
                home=database.parent if isinstance(database, Path) else root,
                database=database if isinstance(database, str) else None,
                model=ScriptedModel({("llm:0",): final(text)}),
                observers=[trace],
            )
            try:
                api = API(harness, create_app(harness, auth=AdminAuth()), oidc=None)
                client = api.client("admin", TENANT)
                thread, run, _ = await api.start(client, "lead", text)
                await api.wait(client, thread, run, *FINAL)
                record = harness.record(run)
                case = SavedEvalCase(
                    case=Case(
                        case_id=run, task=text, expected=text, environment=Environment()
                    ),
                    record=record,
                )
                stores.erasure.save_eval(TENANT, run, case.model_dump_json())
                manifest[reader.code] = [thread, run]
                ids.write_text(json.dumps(manifest))
            finally:
                await api.close()
                await api.app.state.runs.close()
                harness.close()

    def seed(reader):
        asyncio.run(seed_run(reader))

    def remember(reader):
        asyncio.run(
            memory.remember(
                memory_scope(),
                f"{reader.code} {reader.note}",
                idempotency_key=reader.code,
            )
        )

    def memories(code):
        return [
            hit
            for hit in asyncio.run(memory.recall(memory_scope(), ""))
            if contains_code(hit.text, code)
        ]

    def record(code):
        entry = stores.recordings.started(manifest[code][1])
        return [] if entry is None else [entry]

    def recordings(code):
        return stores.recordings.run(manifest[code][1])

    def session(code):
        thread = manifest[code][0]
        events = stores.outbox.thread(thread, 0, tenant_id=TENANT)
        return [events] if events else []

    def eval_case(code):
        payload = stores.erasure.eval_case(TENANT, manifest[code][1])
        return [] if payload is None else [SavedEvalCase.model_validate_json(payload)]

    try:
        yield {
            "memory": Store(remember, memories, bindings["memory"]),
            "run_records": Store(seed, record, bindings["run_records"]),
            "recordings": Store(seed, recordings, bindings["recordings"]),
            "sessions": Store(seed, session, bindings["sessions"]),
            "eval_cases": Store(seed, eval_case, bindings["eval_cases"]),
            "traces": Store(seed, exported.matching, trace),
        }
    finally:
        trace.provider.shutdown()
