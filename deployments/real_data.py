"""The common real-data composition used by private deployment profiles."""

from collections.abc import Sequence
from pathlib import Path

from agents.harness import Harness
from agents.masking_secrets import masking_codes
from agents.personal_sources import PersonalSource
from agents.tools import FunctionTool
from contract.audit import AuditSink
from contract.erasure import EraseStore
from contract.observer import Observer
from contract.real_data import DestinationUse
from contract.settings import load_settings
from kernel.context import CredentialResolver
from kernel.ports import ModelPort
from ports.secrets import SecretStore


async def real_data_harness(
    *,
    agents: Path,
    home: Path,
    database: str | None,
    model: ModelPort,
    tools: Sequence[FunctionTool],
    sources: Sequence[PersonalSource],
    destinations: Sequence[DestinationUse],
    audit: AuditSink,
    secrets: SecretStore,
    masking_key: str,
    trace: Observer,
    trace_erasure: EraseStore | None,
    credentials: CredentialResolver,
) -> Harness:
    if not load_settings().real_data:
        raise ValueError("This profile requires HARNESS_REAL_DATA=true")
    return Harness.from_dir(
        agents,
        home=home,
        database=database,
        runtime="langgraph",
        model=model,
        credentials=credentials,
        tools=tools,
        personal_sources=sources,
        real_data_audit=audit,
        destination_uses=destinations,
        masking_codes=await masking_codes(secrets, masking_key),
        observers=[trace],
        erasure_stores={} if trace_erasure is None else {"traces": trace_erasure},
    )
