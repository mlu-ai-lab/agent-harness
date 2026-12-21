"""Run the Cloud Run profile with Application Default Credentials."""

import asyncio
import os
from importlib import import_module
from pathlib import Path
from typing import Literal

import uvicorn

from agents.cli import tools_in
from contract.erasure import EraseStore
from deployments.gcp.audit import CloudLoggingAudit
from deployments.gcp.auth import IAP_ISSUER, IAP_JWKS
from deployments.gcp.server import build_harness, create_gcp_app
from ports.model import vertex_model
from ports.otel import langfuse_observer
from ports.secrets import GoogleSecretManagerCredentials
from server.auth import OIDCConfig


async def serve() -> None:
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    region = os.environ["GOOGLE_CLOUD_LOCATION"]
    tenant = os.environ["GCP_TENANT"]
    role: Literal["runner", "admin"]
    match os.environ["GCP_IAP_ROLE"]:
        case "runner":
            role = "runner"
        case "admin":
            role = "admin"
        case _:
            raise ValueError("Unknown IAP role")

    trace_origin = os.environ["GCP_LANGFUSE_ORIGIN"]
    bindings = import_module(os.environ["GCP_BINDINGS_MODULE"])
    eraser = getattr(bindings, "trace_erasure", None)
    if not isinstance(eraser, EraseStore):
        raise ValueError("The profile requires a trace erasure binding")
    secrets = GoogleSecretManagerCredentials(project=project)
    audit = CloudLoggingAudit.for_project(project)
    oidc = OIDCConfig(
        issuer=IAP_ISSUER,
        audience=os.environ["GCP_IAP_AUDIENCE"],
        jwks_url=IAP_JWKS,
        algorithms=("ES256",),
    )
    if not os.environ.get("HARNESS_CODE_VERSION"):
        raise ValueError("A Cloud Run deployment requires a versioned worker")
    async with vertex_model(
        project=project, region=region, model=os.environ["HARNESS_MODEL"]
    ) as model:
        with langfuse_observer(
            endpoint=trace_origin,
            public_key=os.environ["LANGFUSE_PUBLIC_KEY"],
            secret_key=os.environ["LANGFUSE_SECRET_KEY"],
            erasure=eraser,
        ) as trace:
            harness = await build_harness(
                agents=Path(os.environ["HARNESS_AGENTS_DIR"]),
                home=Path("/tmp/harness"),
                database=os.environ["GCP_DATABASE"],
                region=region,
                trace_origin=trace_origin,
                model=model,
                trace=trace,
                trace_erasure=trace,
                audit=audit,
                secrets=secrets.store,
                masking_key=os.environ["GCP_MASKING_KEY_SECRET"],
                credential_template=secrets.template,
                tools=tools_in(bindings.__name__),
                sources=getattr(bindings, "personal_sources", ()),
                extra_destinations=getattr(bindings, "outbound_destinations", ()),
            )
            try:
                app = create_gcp_app(
                    harness,
                    oidc=oidc,
                    tenant=tenant,
                    role=role,
                    run_worker=role == "runner",
                )
                await uvicorn.Server(
                    uvicorn.Config(
                        app,
                        host="0.0.0.0",
                        port=int(os.environ.get("PORT", "8080")),
                        proxy_headers=False,
                        access_log=False,
                    )
                ).serve()
            finally:
                harness.close()


if __name__ == "__main__":
    try:
        asyncio.run(serve())
    except Exception:
        # Startup can fail while configuring secret-backed providers or stores.
        raise SystemExit(
            "GCP profile startup failed. Check deployment settings and service health."
        ) from None
