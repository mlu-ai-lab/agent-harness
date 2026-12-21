"""Synthetic R1 fixtures and composition stubs.

The spec leaves route names and Python signatures open. Replace each factory
stub with a thin binding to the shipped composition as its ticket lands.
Bindings open the actual server, stores, sinks and profiles. The doubles here
stand in for external systems and expose what those systems received.
"""

import json
import os
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

import httpx

from agents.personal_sources import MissingDeclaration as MissingDeclaration
from contract.audit import AuditEvent as AuditEvent
from contract.messages import Msg, TextPart, ToolResultPart
from contract.real_data import DestinationRefused as DestinationRefused
from contract.records import RunRecord
from contract.retention import RetentionStub
from ports.file_audit import FileAudit as FileAudit
from tests.server import FakeOIDC, FakeSecretManager
from tests.support import ScriptedModel, final, response
from tests.workers import FakeClock

if TYPE_CHECKING:
    from tests.r1_destinations import DestinationServer
    from tests.r1_identity import IdentityServer
    from tests.r1_masking import MaskingServer


Database = Path | str
Destination = Literal["model", "trace", "storage", "outbound"]
DESTINATIONS: tuple[Destination, ...] = ("model", "trace", "storage", "outbound")
ALLOWLIST = {kind: f"https://{kind}.r1.example.test" for kind in DESTINATIONS}
RETAINED_STORES = ("memory", "run_records", "recordings", "sessions", "traces")
OBSERVATIONS = ("model", "step_log", "recordings", "memory", "traces", "audit")


@dataclass(frozen=True)
class Reader:
    identifier: str
    code: str
    note: str


# The codes on the fixtures are pre-masked inputs for the storage and audit
# contracts. The server tests learn the generated code from a real tool round trip.
PRIMARY = Reader("fixture-reader-alpha", "fixture-code-01", "synthetic book club")
SECONDARY = Reader("fixture-reader-beta", "fixture-code-02", "synthetic library visit")


class ReaderSource:
    def __init__(self, reader: Reader, *, extra: Mapping[str, str] | None = None):
        self.reader = reader
        self.extra = dict(extra or {})
        self.lookups: list[str] = []
        self.resolutions: list[str] = []

    def lookup(self, name: str) -> dict[str, str]:
        self.lookups.append(name)
        return {
            "reader_id": self.reader.identifier,
            "note": self.reader.note,
            **self.extra,
        }

    def resolve(self, reader_id: str) -> str:
        self.resolutions.append(reader_id)
        return "Source call complete"


def lookup_model(*, resolve: bool = False) -> ScriptedModel:
    def code_in(request) -> str:
        for message in request.messages:
            for part in Msg.model_validate(message).parts:
                if isinstance(part, ToolResultPart) and part.call_id == "lookup":
                    assert not part.is_error
                    [body] = [p.text for p in part.parts if isinstance(p, TextPart)]
                    code = json.loads(body)["reader_id"]
                    assert isinstance(code, str) and code
                    return code
        raise AssertionError("The model received no lookup result")

    def use_code(request):
        code = code_in(request)
        return response(
            calls=[
                ("owner", "resolve_reader", {"reader_id": code}),
                ("other", "resolve_other_reader", {"reader_id": code}),
            ]
        )

    def remember_code(request):
        return response(calls=[("note", "remember", {"text": code_in(request)})])

    script = {
        ("llm:0",): response(calls=[("lookup", "lookup_reader", {"name": "sample"})]),
        ("llm:1",): use_code if resolve else remember_code,
    }
    if resolve:
        script[("llm:2",)] = remember_code
    script[(f"llm:{3 if resolve else 2}",)] = lambda request: final(code_in(request))
    return ScriptedModel(script)


class Probe:
    """External endpoint double. A call records its payload at the receiver."""

    def __init__(self):
        self.calls: list[object] = []

    def receive(self, payload: object) -> None:
        self.calls.append(payload)


@dataclass(frozen=True)
class Settings:
    real_data: bool
    retention_days: int
    destinations: Mapping[Destination, str]


@dataclass(frozen=True)
class Run:
    thread_id: str
    run_id: str
    answer: str


class Server(Protocol):
    """Drive HTTP as the caller, with the existing CLI and public store reads."""

    async def sign_in(
        self, identity: Literal["admin", "runner-a", "runner-b"]
    ) -> httpx.AsyncClient: ...

    async def run(
        self, caller: httpx.AsyncClient, *, task: str = "Look up a synthetic reader"
    ) -> Run: ...

    async def result(self, caller: httpx.AsyncClient, run: Run) -> httpx.Response: ...

    async def settings(self, caller: httpx.AsyncClient) -> Settings: ...

    async def customise(
        self,
        caller: httpx.AsyncClient,
        *,
        destinations: Mapping[Destination, str],
    ) -> httpx.Response: ...

    async def erase(
        self, caller: httpx.AsyncClient, identifier: str
    ) -> httpx.Response: ...

    async def erase_command(
        self, admin: httpx.AsyncClient, identifier: str
    ) -> dict: ...

    def observe(self, run: Run) -> dict[str, object]: ...

    def audit(self) -> Sequence[Mapping[str, object]]:
        """Read emitted events with their full payloads."""
        ...

    async def retention(self) -> None: ...

    def record(self, run: Run) -> RunRecord | None: ...

    def retention_stub(self, run: Run) -> RetentionStub | None: ...

    async def save_eval_case(self, admin: httpx.AsyncClient, run: Run) -> str: ...

    def eval_case(self, case_id: str) -> object: ...

    def client(self, *, headers: Mapping[str, str]) -> httpx.AsyncClient: ...


def open_destination_server(
    root: Path,
    *,
    real_data: bool | None = None,
    destinations: Mapping[Destination, str] | None = None,
    probes: Mapping[Destination, Probe] | None = None,
) -> AbstractAsyncContextManager[DestinationServer]:
    """Set deployment dials before startup, leaving unset dials at their defaults.

    The probe journey exercises all configured endpoints. The destinations
    argument controls approval while leaving the endpoints themselves intact.
    """
    from tests.r1_destinations import destination_server

    return destination_server(
        root, real_data=real_data, destinations=destinations, probes=probes
    )


def open_masking_server(
    root: Path,
    *,
    model: ScriptedModel,
    source: ReaderSource,
    other_source: ReaderSource | None = None,
    tool_fields: tuple[str, ...] | None = ("reader_id",),
    source_fields: tuple[str, ...] | None = ("reader_id",),
    secret_store: FakeSecretManager | None = None,
    key_path: str = "r1/reader-key",
) -> AbstractAsyncContextManager[MaskingServer]:
    """Start in real-data mode with the declared fixtures and local transports."""
    from tests.r1_masking import masking_server

    return masking_server(
        root,
        model=model,
        source=source,
        other_source=other_source,
        tool_fields=tool_fields,
        source_fields=source_fields,
        secret_store=secret_store,
        key_path=key_path,
    )


def open_identity_server(
    root: Path, *, profile: Literal["mac-mini", "iap"], oidc: FakeOIDC
) -> AbstractAsyncContextManager[IdentityServer]:
    """Map distinct runners and an admin in one tenant using the profile sign-in.

    For IAP, map the fixture OIDC service principal to deployment automation.
    """
    from tests.r1_identity import identity_server

    return identity_server(root, profile=profile, oidc=oidc)


def open_retention_server(
    root: Path,
    *,
    model: ScriptedModel | None = None,
    source: ReaderSource | None = None,
    clock: FakeClock | None = None,
    retention_days: int | None = None,
) -> AbstractAsyncContextManager[Server]:
    """Compose real-data erasure and retention with an optional clock and window."""
    from tests.r1_erasure import retention_server

    return retention_server(
        root, model=model, source=source, clock=clock, retention_days=retention_days
    )


def text_of(value: object) -> str:
    return json.dumps(value, default=str)


def assert_coded(value: object, code: str, raw: str) -> None:
    text = text_of(value)
    assert code in text
    assert raw not in text


def assert_erasure_audit(
    events: Sequence[Mapping[str, object]], code: str, raw: str
) -> None:
    kinds = [event.get("kind") for event in events if event.get("reader_code") == code]
    assert "erasure_requested" in kinds
    requested = kinds.index("erasure_requested")
    assert "erasure_completed" in kinds[requested + 1 :]
    assert raw not in text_of(events)


# The stores are opened through the same registration path as the deployment.
# seed/read bind the existing public write/read paths for each store, including
# export and read of traces through the tracing adapter against a local double.
class ReaderStore(Protocol):
    def seed(self, reader: Reader) -> None: ...
    def read(self, code: str) -> Sequence[object]: ...
    def erase_by_code(self, code: str) -> int: ...


def open_erasure_stores(
    database: Database,
    root: Path,
) -> AbstractContextManager[Mapping[str, ReaderStore]]:
    from tests.r1_erasure import erasure_stores

    return erasure_stores(database, root)


def erase_by_code(
    database: Database, stores: Mapping[str, ReaderStore], code: str
) -> Mapping[str, int]:
    """Invoke the same durable erase-by-code operation the admin entry points use."""
    from contract.erasure import Eraser
    from contract.erasure import erase_by_code as execute

    bindings = {
        name: Eraser(lambda tenant, code, store=store: store.erase_by_code(code))
        for name, store in stores.items()
    }
    return execute(bindings, "synthetic-tenant", code).removed


def seed_erasure_stores(stores: Mapping[str, ReaderStore]):
    assert set(stores) >= set(RETAINED_STORES)
    expected = {}
    for name, store in stores.items():
        store.seed(PRIMARY)
        store.seed(SECONDARY)
        target = list(store.read(PRIMARY.code))
        other = list(store.read(SECONDARY.code))
        assert PRIMARY.note in text_of(target)
        assert SECONDARY.note in text_of(other)
        expected[name] = (len(target), other)
    return expected


def expected_erasure(stores, expected, receipt):
    assert set(receipt) == set(stores)
    for name, store in stores.items():
        count, other = expected[name]
        assert receipt[name] == count, name
        assert not store.read(PRIMARY.code), name
        assert list(store.read(SECONDARY.code)) == other, name


CRASH_EXIT = 73


class CrashAfterErase:
    """Kill this worker just after a real store returns from committing erasure."""

    def __init__(self, store: ReaderStore, crash: Callable[[], None]):
        self.store = store
        self.crash = crash

    def seed(self, reader: Reader) -> None:
        self.store.seed(reader)

    def read(self, code: str) -> Sequence[object]:
        return self.store.read(code)

    def erase_by_code(self, code: str) -> int:
        count = self.store.erase_by_code(code)
        self.crash()
        return count


def crash_during_erasure(database: Database, root: Path) -> None:
    with open_erasure_stores(database, root) as stores:
        wrapped = {
            name: CrashAfterErase(store, lambda: os._exit(CRASH_EXIT))
            for name, store in stores.items()
        }
        erase_by_code(database, wrapped, PRIMARY.code)


AUDIT_EVENTS = (
    AuditEvent("run_started", reader_code=PRIMARY.code),
    AuditEvent("tool_touched", reader_code=PRIMARY.code, tool="lookup_reader"),
    AuditEvent("source_touched", reader_code=PRIMARY.code, source="reader-fixture"),
    AuditEvent("destination_refused", destination=ALLOWLIST["model"]),
    AuditEvent("detector_warning", reader_code=PRIMARY.code, tool="lookup_reader"),
    AuditEvent("erasure_requested", reader_code=PRIMARY.code),
    AuditEvent("erasure_completed", reader_code=PRIMARY.code),
    AuditEvent("settings_changed"),
)


class AuditSink(Protocol):
    def emit(self, event: AuditEvent) -> None: ...


class LoggingService:
    """Stand-in logging receiver. Captures the structured payload sent by the sink."""

    def __init__(self):
        self.events: list[dict] = []

    def write(self, payload: dict) -> None:
        self.events.append(dict(payload))


def cloud_audit(service: LoggingService) -> AuditSink:
    from deployments.gcp.audit import CloudLoggingAudit

    return CloudLoggingAudit(service.write)


class Profile(Protocol):
    async def start(self, *, source: ReaderSource, model: ScriptedModel) -> Server: ...
    async def stop(self) -> None: ...
    async def running(self) -> bool: ...


def open_profile(
    root: Path, name: Literal["mac-mini", "gcp"], *, oidc: FakeOIDC
) -> Profile:
    """Start the shipped profile with external services and launchers replaced."""
    from tests.r1_deployment import Deployment

    return Deployment(root, name, oidc)
