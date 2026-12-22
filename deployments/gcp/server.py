"""Real-data service composition with replaceable external transports."""

from collections.abc import Callable, Sequence
from pathlib import Path
from time import time

from fastapi import FastAPI

from agents.harness import Harness
from agents.personal_sources import PersonalSource
from agents.tools import FunctionTool
from contract.audit import AuditSink
from contract.erasure import EraseStore
from contract.observer import Observer
from contract.real_data import DestinationUse, origin
from deployments.gcp.audit import LOGGING_ORIGIN
from deployments.gcp.auth import IAPAuth
from deployments.real_data import real_data_harness
from kernel.ports import ModelPort
from ports.model import vertex_origin
from ports.secrets import SecretManagerCredentials, SecretStore
from server.app import create_app
from server.auth import DeploymentRole, OIDCConfig

SECRETS_ORIGIN = "https://secretmanager.googleapis.com"
IAP_KEYS_ORIGIN = "https://www.gstatic.com"


def destination_uses(region: str, trace_origin: str) -> tuple[DestinationUse, ...]:
    trace = origin(trace_origin)
    if not trace.startswith("https://") or trace.endswith(".langfuse.com"):
        raise ValueError("Set the HTTPS origin of the private Langfuse service")
    return (
        DestinationUse("model", vertex_origin(region)),
        DestinationUse("trace", trace),
        DestinationUse("outbound", LOGGING_ORIGIN),
        DestinationUse("outbound", SECRETS_ORIGIN),
        DestinationUse("outbound", IAP_KEYS_ORIGIN),
    )


async def build_harness(
    *,
    agents: Path,
    home: Path,
    database: str,
    region: str,
    trace_origin: str,
    model: ModelPort,
    trace: Observer,
    audit: AuditSink,
    secrets: SecretStore,
    masking_key: str,
    credential_template: str,
    tools: Sequence[FunctionTool] = (),
    sources: Sequence[PersonalSource] = (),
    extra_destinations: Sequence[DestinationUse] = (),
    trace_erasure: EraseStore | None = None,
) -> Harness:
    return await real_data_harness(
        agents=agents,
        home=home,
        database=database,
        model=model,
        tools=tools,
        sources=sources,
        destinations=(*destination_uses(region, trace_origin), *extra_destinations),
        audit=audit,
        secrets=secrets,
        masking_key=masking_key,
        credentials=SecretManagerCredentials(secrets, template=credential_template),
        trace=trace,
        trace_erasure=trace_erasure,
    )


def create_gcp_app(
    harness: Harness,
    *,
    oidc: OIDCConfig,
    tenant: str,
    role: DeploymentRole,
    run_worker: bool,
    erasure_clock: Callable[[], float] = time,
) -> FastAPI:
    return create_app(
        harness,
        auth=IAPAuth(oidc, tenant=tenant, role=role),
        run_worker=run_worker,
        erasure_clock=erasure_clock,
    )
