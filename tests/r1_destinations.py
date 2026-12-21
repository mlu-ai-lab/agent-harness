"""Bind the R1 destination journey to the HTTP server and its public ports."""

import json
from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from agents.masking_secrets import masking_codes
from agents.personal_sources import PersonalSource
from agents.tools import tool
from contract.observer import RunInfo
from contract.real_data import DestinationUse
from contract.records import RunRecord
from contract.retention import DEFAULT_DAYS
from contract.settings import load_settings
from ports.file_audit import FileAudit
from ports.recording_observer import RecordingObserver
from server.app import create_app
from tests.r1 import ALLOWLIST, Destination, Probe, Run, Settings
from tests.server import API, FINAL, FakeSecretManager, HeaderAuth, service_harness
from tests.support import ScriptedModel, final, response

AGENT = """---
description: Exercise the configured destination ports
tools: [lookup]
---
Look up a synthetic reader.
"""


class TraceProbe(RecordingObserver):
    def __init__(self, probe: Probe):
        super().__init__()
        self.probe = probe

    def run_started(self, run: RunInfo) -> None:
        self.probe.receive(run.run_id)


class StorageProbe:
    def __init__(self, probe: Probe):
        self.probe = probe

    def export(self, record: RunRecord, scores=()) -> None:
        self.probe.receive(record.answer)


class DeploymentAuth(HeaderAuth):
    def authenticate(self, headers: Mapping[str, str]):
        caller = super().authenticate(headers)
        return caller.model_copy(update={"via": "oidc", "deployment_role": "runner"})


class DestinationServer:
    def __init__(self, root: Path, probes: Mapping[Destination, Probe]):
        self.root = root
        self.probes = probes
        self.sink = FileAudit(root / "audit.jsonl")
        self.api: API | None = None

    async def sign_in(self, identity: str) -> httpx.AsyncClient:
        if self.api is None:
            self.api = await self._start()
        return self.api.client(identity, "synthetic-tenant")

    async def _start(self) -> API:
        uses = {
            kind: DestinationUse(kind, endpoint) for kind, endpoint in ALLOWLIST.items()
        }

        @tool(personal_fields=(), source="synthetic-fixture")
        def lookup() -> str:
            """Read from the synthetic fixture source."""
            if (policy := harness.real_data_policy) is not None:
                policy.touch_source("synthetic-fixture", uses["outbound"])
            self.probes["outbound"].receive("sample")
            return "Synthetic source replied"

        def call_model(request):
            self.probes["model"].receive(request.messages)
            return response(calls=[("lookup", "lookup", {})])

        harness = service_harness(
            self.root,
            {"lead": AGENT},
            ScriptedModel({("llm:0",): call_model, ("llm:1",): final("Run complete")}),
            tools=[lookup],
            observers=[TraceProbe(self.probes["trace"])],
            record_sinks=[StorageProbe(self.probes["storage"])],
            real_data_audit=self.sink,
            destination_uses=tuple(uses.values()),
            masking_codes=await masking_codes(
                FakeSecretManager({"fixture": "synthetic-destination-key"}), "fixture"
            ),
            personal_sources=(PersonalSource("synthetic-fixture", ()),),
        )
        return API(harness, create_app(harness, auth=DeploymentAuth()), oidc=None)

    async def run(self, caller: httpx.AsyncClient, *, task: str) -> Run:
        assert self.api is not None
        thread, run_id, _ = await self.api.start(caller, "lead", task)
        await self.api.wait(caller, thread, run_id, *FINAL)
        record = self.api.harness.record(run_id)
        # The read-only record sink runs at the end of the server's segment.
        await caller.get(f"/threads/{thread}/runs/{run_id}/stream")
        return Run(thread, run_id, record.answer)

    async def settings(self, caller: httpx.AsyncClient) -> Settings:
        settings = load_settings()
        return Settings(
            settings.real_data,
            int(DEFAULT_DAYS),
            {
                kind: endpoints[0]
                for kind, endpoints in settings.destination_allowlist.items()
            },
        )

    def audit(self) -> list[dict]:
        return self.sink.read(self.sink.path) if self.sink.path.exists() else []


@asynccontextmanager
async def destination_server(
    root: Path,
    *,
    real_data: bool | None,
    destinations: Mapping[Destination, str] | None,
    probes: Mapping[Destination, Probe] | None,
):
    root.mkdir(parents=True, exist_ok=True)
    config = root / "harness.toml"
    config.touch()
    with pytest.MonkeyPatch.context() as env:
        env.setenv("HARNESS_CONFIG", str(config))
        env.delenv("HARNESS_REAL_DATA", raising=False)
        env.delenv("HARNESS_DESTINATION_ALLOWLIST", raising=False)
        if real_data is not None:
            env.setenv("HARNESS_REAL_DATA", str(real_data))
        if destinations is not None:
            env.setenv(
                "HARNESS_DESTINATION_ALLOWLIST",
                json.dumps(
                    {kind: [endpoint] for kind, endpoint in destinations.items()}
                ),
            )
        server = DestinationServer(
            root, probes or {kind: Probe() for kind in ALLOWLIST}
        )
        try:
            yield server
        finally:
            if server.api is not None:
                await server.api.close()
                await server.api.app.state.runs.close()
                server.api.harness.close()
