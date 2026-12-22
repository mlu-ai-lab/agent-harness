"""Drive the deployment lifecycle against local transports and disposable stores."""

import json
from collections import deque
from collections.abc import Callable
from contextlib import AsyncExitStack
from pathlib import Path
from time import time
from types import SimpleNamespace

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExportResult
from pytest import MonkeyPatch

from agents.tools import tool
from deployments.gcp.audit import CloudLoggingAudit
from deployments.gcp.auth import IAP_HEADER
from deployments.gcp.server import build_harness, create_gcp_app, destination_uses
from deployments.real_data import real_data_harness
from kernel.ports import RunContext
from ports.file_audit import FileAudit
from ports.langfuse import LangfuseTraceErasure
from ports.otel import OpenTelemetryObserver
from ports.postgres import postgres_destination
from ports.secrets import SecretManagerCredentials
from runtimes.wiring import Backend
from server.tailscale import create_tailscale_app
from tests.r1 import LoggingService
from tests.r1_erasure import RetentionServer, TraceBackend, trace_adapter
from tests.r1_masking import AGENT, TENANT, source_binding
from tests.server import API, FakeSecretManager, agent_folder
from tests.support import postgres_schema

KEY = "masking-test-key"
MARKER = "fixture-marker"
REGION = "us-central1"
TRACE = "https://trace.fixture.invalid"
ADMIN_AUDIENCE = "fixture-admin-service"


class LangfuseService(TraceBackend):
    """OTLP receiver with an ingestion queue and an asynchronous delete queue."""

    def __init__(self, path):
        super().__init__(path)
        self.ingestion: deque[Callable[[], object]] = deque()
        self.deletions: deque[Callable[[], object]] = deque()

    def accept_ingestion(self, spans):
        self.ingestion.append(lambda: super(LangfuseService, self).export(spans))

    def export(self, spans):
        self.accept_ingestion(spans)
        return SpanExportResult.SUCCESS

    def accept_erasure(self, tenant, code):
        self.deletions.append(
            lambda: super(LangfuseService, self).erase_by_code(tenant, code)
        )

    def advance_ingestion(self):
        self.ingestion.popleft()()

    def advance_deletion(self):
        self.deletions.popleft()()

    def erase_by_code(self, tenant, code):
        # The controller represents a deployment erasure binding at its port.
        # The service acknowledgment alone has no removal count.
        while self.ingestion:
            self.advance_ingestion()
        self.accept_erasure(tenant, code)
        while self.deletions:
            self.advance_deletion()
        if self.matching(code):
            raise AssertionError("The external trace deletion is still pending")
        return self._read()["removed"].get(code, 0)


class LangfuseAPIStandIn:
    """Accept trace deletions and expose persisted observations until they run."""

    def __init__(self, service):
        self.service = service
        self.observations = SimpleNamespace(get_many=self.get_many)
        self.trace = SimpleNamespace(delete=self.delete)

    def get_many(self, *, trace_id, **_):
        return SimpleNamespace(
            data=self.service._read()["traces"].get(trace_id, []),
            meta=SimpleNamespace(cursor=None),
        )

    def delete(self, trace_id, **_):
        def remove():
            state = self.service._read()
            state["traces"].pop(trace_id, None)
            self.service._write(state)

        self.service.deletions.append(remove)


class DeploymentServer(RetentionServer):
    def __init__(self, api, admin_api, read_audit, trace_backend, oidc):
        super().__init__(api, None, trace_backend)
        self.admin_api = admin_api
        self.read_audit = read_audit
        self.oidc = oidc

    def audit(self):
        return self.read_audit()

    async def sign_in(self, identity):
        api = self.admin_api if identity == "admin" else self.api
        if self.oidc is None:
            headers = {
                "Tailscale-User-Login": identity,
                "Tailscale-Serve-Marker": MARKER,
            }
        else:
            audience = ADMIN_AUDIENCE if identity == "admin" else self.oidc.audience
            headers = {IAP_HEADER: self.oidc.token(identity, TENANT, audience=audience)}
        caller = api.anonymous(headers)
        assert (await caller.get("/auth/session")).status_code == 204
        return caller

    async def result(self, caller, run):
        return await caller.get(f"/threads/{run.thread_id}/inspect")


class Deployment:
    def __init__(
        self,
        root: Path,
        name,
        oidc,
        *,
        wire_trace: bool = True,
        asynchronous_traces: bool = False,
        erasure_clock=time,
    ):
        self.root, self.name, self.oidc = root, name, oidc
        self.stack: AsyncExitStack | None = None
        self.wire_trace = wire_trace
        self.asynchronous_traces = asynchronous_traces
        self.erasure_clock = erasure_clock

    async def start(self, *, source, model):
        @tool(personal_fields=("reader_id",), source="readers")
        def lookup_reader(name: str) -> dict[str, str]:
            """Look up the synthetic reader."""
            return source.lookup(name)

        agents = agent_folder(
            self.root,
            {
                "lead": AGENT.replace(
                    "lookup_reader, resolve_reader, resolve_other_reader",
                    "lookup_reader",
                )
            },
        )
        store = FakeSecretManager({KEY: "synthetic-profile-key"})
        sources = [source_binding("readers", source, ("reader_id",))]
        stack = AsyncExitStack()
        async with stack:
            env = stack.enter_context(MonkeyPatch.context())
            env.setenv("HARNESS_CONFIG", str(self.root / "harness.toml"))
            (self.root / "harness.toml").touch()
            env.setenv("HARNESS_REAL_DATA", "true")
            env.delenv("HARNESS_CODE_VERSION", raising=False)

            common = dict(
                agents=agents,
                home=self.root / "home",
                model=model,
                tools=[lookup_reader],
                sources=sources,
                secrets=store,
                masking_key=KEY,
            )
            if self.name == "mac-mini":
                env.setenv("HARNESS_DESTINATION_ALLOWLIST", "{}")
                sink = FileAudit(self.root / "audit.jsonl")
                trace, backend = trace_adapter(self.root)
                stack.callback(trace.provider.shutdown)
                harness = await real_data_harness(
                    **common,
                    database=None,
                    destinations=(),
                    audit=sink,
                    trace=trace,
                    trace_erasure=trace,
                    credentials=SecretManagerCredentials(store, template="{name}"),
                )
                stack.callback(harness.close)
                app = create_tailscale_app(
                    harness,
                    identities={
                        who: RunContext(user_id=who, tenant_id=TENANT)
                        for who in ("admin", "runner-a")
                    },
                    roles={"admin": "admin", "runner-a": "runner"},
                    serve_marker=MARKER,
                )
                await stack.enter_async_context(app.router.lifespan_context(app))
                api = admin_api = API(harness, app, oidc=None)

                def read_audit():
                    return sink.read(sink.path)
            else:
                database = stack.enter_context(postgres_schema())
                env.setenv("HARNESS_CODE_VERSION", "synthetic-build")
                uses = (
                    *destination_uses(REGION, TRACE),
                    postgres_destination(database),
                )
                env.setenv(
                    "HARNESS_DESTINATION_ALLOWLIST",
                    json.dumps(
                        {
                            kind: [use.endpoint for use in uses if use.kind == kind]
                            for kind in {use.kind for use in uses}
                        }
                    ),
                )
                service = LoggingService()
                backend = LangfuseService(self.root / "langfuse.json")
                provider = TracerProvider()
                provider.add_span_processor(SimpleSpanProcessor(backend))
                stack.callback(provider.shutdown)
                binding = backend
                if self.asynchronous_traces:
                    api_stand_in = LangfuseAPIStandIn(backend)
                    rows = Backend(database).erasure
                    binding = LangfuseTraceErasure(
                        TENANT, lambda: rows, lambda: api_stand_in
                    )
                trace = OpenTelemetryObserver(provider, content=True, erasure=binding)

                async def service_api(role, oidc):
                    harness = await build_harness(
                        **common,
                        database=database,
                        region=REGION,
                        trace_origin=TRACE,
                        trace=trace,
                        trace_erasure=trace if self.wire_trace else None,
                        audit=CloudLoggingAudit(service.write),
                        credential_template="{kind}-{id}-{name}",
                    )
                    stack.callback(harness.close)
                    app = create_gcp_app(
                        harness,
                        oidc=oidc,
                        tenant=TENANT,
                        role=role,
                        run_worker=role == "runner",
                        erasure_clock=self.erasure_clock,
                    )
                    await stack.enter_async_context(app.router.lifespan_context(app))
                    return API(harness, app, oidc=None)

                api = await service_api("runner", self.oidc.config)
                admin_api = await service_api(
                    "admin",
                    self.oidc.config.model_copy(update={"audience": ADMIN_AUDIENCE}),
                )
                stack.push_async_callback(admin_api.close)

                def read_audit():
                    return service.events

            stack.push_async_callback(api.close)
            self.stack = stack.pop_all()
        return DeploymentServer(
            api,
            admin_api,
            read_audit,
            backend,
            self.oidc if self.name == "gcp" else None,
        )

    async def stop(self):
        if self.stack is not None:
            stack, self.stack = self.stack, None
            await stack.aclose()

    async def running(self):
        return self.stack is not None
