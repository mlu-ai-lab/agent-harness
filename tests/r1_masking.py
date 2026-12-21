"""Bind the masking acceptance cases to the shipped server and stores."""

from contextlib import asynccontextmanager

import pytest

from agents.masking_secrets import masking_codes
from agents.personal_sources import PersonalSource
from agents.tools import tool
from contract.memory import scope_key
from kernel.context import RunContext
from ports.file_audit import FileAudit
from ports.recording_observer import RecordingObserver
from runtimes.wiring import Backend
from server.app import create_app
from tests.r1 import SECONDARY, ReaderSource, Run
from tests.r1_destinations import DeploymentAuth
from tests.server import API, FINAL, FakeSecretManager, service_harness

TENANT = "synthetic-tenant"
AGENT = """---
description: Look up a synthetic reader
tools: [lookup_reader, resolve_reader, resolve_other_reader]
memory: {scope: tenant}
---
Look up the synthetic reader and remember the code.
"""


def source_binding(name, fixture, fields):
    async def lookup(code, code_for, ctx):
        identifier = fixture.reader.identifier
        return identifier if code_for(identifier) == code else None

    return PersonalSource(name, fields, lookup)


class MaskingServer:
    def __init__(self, api, sink, traces):
        self.api, self.sink, self.traces = api, sink, traces
        self.memories = {}
        self.recordings = Backend(api.harness.database).recordings

    async def sign_in(self, identity):
        return self.api.client(identity, TENANT)

    async def run(self, caller, *, task="Look up a synthetic reader"):
        thread, run_id, _ = await self.api.start(caller, "lead", task)
        await self.api.wait(caller, thread, run_id, *FINAL)
        record = self.api.harness.record(run_id)
        scope = scope_key(RunContext(tenant_id=TENANT, memory_scope="tenant"), "lead")
        self.memories[run_id] = await self.api.harness.memory.recall(scope, "")
        return Run(thread, run_id, record.answer)

    def observe(self, run):
        return {
            "step_log": self.api.harness.record(run.run_id).effects,
            "recordings": self.recordings.run(run.run_id),
            "memory": self.memories[run.run_id],
            "traces": self.traces.records,
            "audit": self.audit(),
        }

    def audit(self):
        return self.sink.read(self.sink.path)


@asynccontextmanager
async def masking_server(
    root,
    *,
    model,
    source,
    other_source,
    tool_fields,
    source_fields,
    secret_store,
    key_path,
    observer=None,
    build_app=None,
    erasure_stores=None,
):
    other_source = other_source or ReaderSource(SECONDARY)

    @tool(personal_fields=tool_fields, source="readers")
    def lookup_reader(name: str) -> dict[str, str]:
        """Look up the synthetic reader."""
        return source.lookup(name)

    @tool(personal_fields=("reader_id",), source="readers")
    def resolve_reader(reader_id: str) -> str:
        """Read the reader's details."""
        return source.resolve(reader_id)

    @tool(personal_fields=("reader_id",), source="other-readers")
    def resolve_other_reader(reader_id: str) -> str:
        """Read a reader from the other source."""
        return other_source.resolve(reader_id)

    bindings = [
        source_binding("readers", source, source_fields),
        source_binding("other-readers", other_source, ("reader_id",)),
    ]
    traces = observer or RecordingObserver()
    sink = FileAudit(root / "audit.jsonl")
    store = secret_store or FakeSecretManager({key_path: "synthetic-reader-test-key"})
    root.mkdir(parents=True, exist_ok=True)
    config = root / "harness.toml"
    config.touch()
    with pytest.MonkeyPatch.context() as env:
        env.setenv("HARNESS_CONFIG", str(config))
        env.setenv("HARNESS_REAL_DATA", "true")
        env.setenv("HARNESS_DESTINATION_ALLOWLIST", "{}")
        harness = service_harness(
            root,
            {"lead": AGENT},
            model,
            tools=[lookup_reader, resolve_reader, resolve_other_reader],
            observers=[traces],
            real_data_audit=sink,
            destination_uses=(),
            masking_codes=await masking_codes(store, key_path),
            personal_sources=bindings,
            erasure_stores=erasure_stores,
        )
        app = (
            build_app(harness)
            if build_app
            else create_app(harness, auth=DeploymentAuth())
        )
        api = API(harness, app, oidc=None)
        try:
            yield MaskingServer(api, sink, traces)
        finally:
            await api.close()
            await api.app.state.runs.close()
            harness.close()
