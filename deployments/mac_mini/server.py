"""Compose the existing harness and optional sign-in adapter for this profile."""

import json
import os
from pathlib import Path
from urllib.parse import quote

import uvicorn
from fastapi.responses import Response

from agents.cli import tools_in
from agents.harness import Harness
from contract.settings import load_settings
from deployments.mac_mini.settings import LOOPBACK, MARKER, SERVER_HEALTH, Ports
from kernel.ports import RunContext
from ports.model import PydanticAIModel
from server.tailscale import create_tailscale_app


def serve(root: Path) -> None:
    ports = Ports.from_env()
    identities = {
        login: RunContext(user_id=mapping["user_id"], tenant_id=mapping["tenant_id"])
        for login, mapping in json.loads(os.environ["TAILSCALE_IDENTITIES"]).items()
    }
    model = load_settings().model
    if not model or not identities:
        raise ValueError("Set HARNESS_MODEL and map at least one Tailscale identity.")
    password = quote(os.environ["POSTGRES_PASSWORD"], safe="")
    tool_modules = os.environ.get("HARNESS_TOOL_MODULES", "").split()
    harness = Harness.from_dir(
        Path(os.environ["HARNESS_AGENTS_DIR"]),
        model=PydanticAIModel(model),
        tools=[tool for module in tool_modules for tool in tools_in(module)],
        home=root,
        runtime="langgraph",
        database=f"postgresql://harness:{password}@{LOOPBACK}:{ports.database}/harness",
    )
    try:
        app = create_tailscale_app(
            harness,
            identities=identities,
            serve_marker=os.environ[MARKER],
            run_worker=bool(os.environ.get("HARNESS_CODE_VERSION")),
        )

        @app.get("/healthz", include_in_schema=False)
        async def health() -> Response:
            return Response(SERVER_HEALTH, media_type="text/plain")

        uvicorn.run(app, host=LOOPBACK, port=ports.server, proxy_headers=False)
    finally:
        harness.close()
