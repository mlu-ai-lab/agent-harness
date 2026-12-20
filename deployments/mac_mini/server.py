"""Compose the existing harness and optional sign-in adapter for this profile."""

import json
import os
from pathlib import Path
from urllib.parse import quote

import uvicorn

from agents.cli import tools_in
from agents.harness import Harness
from contract.settings import load_settings
from deployments.mac_mini.settings import DATABASE_PORT, LOOPBACK, MARKER, SERVER_PORT
from kernel.ports import RunContext
from ports.model import PydanticAIModel
from server.tailscale import create_tailscale_app


def serve(root: Path) -> None:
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
        database=f"postgresql://harness:{password}@{LOOPBACK}:{DATABASE_PORT}/harness",
    )
    try:
        uvicorn.run(
            create_tailscale_app(
                harness,
                identities=identities,
                serve_marker=os.environ[MARKER],
                run_worker=bool(os.environ.get("HARNESS_CODE_VERSION")),
            ),
            host=LOOPBACK,
            port=SERVER_PORT,
            proxy_headers=False,
        )
    finally:
        harness.close()
