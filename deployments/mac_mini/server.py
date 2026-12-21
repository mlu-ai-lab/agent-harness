"""Compose the existing harness and optional sign-in adapter for this profile."""

import json
import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import uvicorn
from pydantic import StrictBool, TypeAdapter

from agents.cli import tools_in
from agents.harness import Harness
from contract.settings import load_settings
from deployments.mac_mini.settings import LOOPBACK, MARKER, SERVER_ID, Ports
from kernel.ports import RunContext
from ports.model import PydanticAIModel
from server.apns import apple_push
from server.notifications import KINDS, NotificationSender
from server.tailscale import create_tailscale_app


@contextmanager
def notifications() -> Generator[tuple[NotificationSender | None, dict[str, bool]]]:
    names = ("APNS_KEY_ID", "APNS_TEAM_ID", "APNS_KEY", "APNS_TOPIC")
    values = [os.environ.get(name, "") for name in names]
    if not any(values):
        yield None, {}
        return
    if not all(values):
        missing = ", ".join(
            name for name, value in zip(names, values, strict=True) if not value
        )
        raise ValueError(f"Missing APNs configuration: {missing}")
    key_id, team_id, key, topic = values
    switches = TypeAdapter(dict[str, StrictBool]).validate_json(
        os.environ.get("HARNESS_NOTIFICATION_TYPES", "{}")
    )
    if switches.keys() - set(KINDS):
        raise ValueError("Unknown key in HARNESS_NOTIFICATION_TYPES")
    with apple_push(
        key_id=key_id,
        team_id=team_id,
        key=key,
        topics={
            "ios": topic,
            "macos": os.environ.get(
                "APNS_MAC_TOPIC", "com.agentharness.harnessshell-macos"
            ),
        },
        sandbox=os.environ.get("APNS_SANDBOX") == "1",
    ) as sender:
        yield sender, dict.fromkeys(KINDS, True) | switches


def serve(root: Path) -> None:
    ports = Ports.from_env()
    mappings = json.loads(os.environ["TAILSCALE_IDENTITIES"])
    roles = {
        login: mapping["role"]
        for login, mapping in mappings.items()
        if "role" in mapping
    }
    identities = {
        login: RunContext(user_id=mapping["user_id"], tenant_id=mapping["tenant_id"])
        for login, mapping in mappings.items()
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
        with notifications() as (sender, kinds):
            app = create_tailscale_app(
                harness,
                identities=identities,
                roles=roles,
                serve_marker=os.environ[MARKER],
                run_worker=bool(os.environ.get("HARNESS_CODE_VERSION")),
                notification_sender=sender,
                notification_types=kinds,
            )

            @app.get("/healthz", include_in_schema=False)
            async def health() -> str:
                return SERVER_ID

            uvicorn.run(app, host=LOOPBACK, port=ports.server, proxy_headers=False)
    finally:
        harness.close()
