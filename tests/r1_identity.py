"""Drive the R1 sign-in profiles against synthetic identities over HTTP."""

from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import httpx
import pytest

from agents.masking_secrets import masking_codes
from deployments.gcp.auth import profile_auth
from kernel.ports import RunContext
from ports.file_audit import FileAudit
from server.app import create_app
from server.tailscale import create_tailscale_app
from tests.r1 import Destination, Run, Settings
from tests.server import API, FINAL, FakeOIDC, FakeSecretManager, service_harness
from tests.support import ScriptedModel, final

TENANT = "r1"
MARKER = "synthetic-serve-marker"


class IdentityServer:
    def __init__(self, api: API, profile: Literal["mac-mini", "iap"], oidc: FakeOIDC):
        self.api, self.profile, self.oidc = api, profile, oidc

    async def sign_in(self, identity: Literal["admin", "runner-a", "runner-b"]):
        if self.profile == "mac-mini":
            headers = {
                "Tailscale-User-Login": identity,
                "Tailscale-Serve-Marker": MARKER,
            }
        else:
            group = "synthetic-admins" if identity == "admin" else "synthetic-runners"
            headers = self.oidc.headers(identity, TENANT, claims={"groups": [group]})
        client = self.client(headers=headers)
        assert (await client.get("/auth/session")).status_code == 204
        return client

    def client(self, *, headers: Mapping[str, str]) -> httpx.AsyncClient:
        return self.api.anonymous(headers)

    async def run(
        self, caller: httpx.AsyncClient, *, task: str = "Synthetic reader run"
    ):
        thread, run_id, _ = await self.api.start(caller, "lead", task)
        await self.api.wait(caller, thread, run_id, *FINAL)
        await self.api.stream(caller, thread, run_id)
        return Run(thread, run_id, self.api.harness.record(run_id).answer)

    async def result(self, caller: httpx.AsyncClient, run: Run) -> httpx.Response:
        return await caller.get(f"/threads/{run.thread_id}/inspect")

    async def settings(self, caller: httpx.AsyncClient) -> Settings:
        response = await caller.get("/settings")
        response.raise_for_status()
        destinations = response.json()["destination_allowlist"]
        return Settings(
            True, 30, {kind: values[0] for kind, values in destinations.items()}
        )

    async def customise(
        self,
        caller: httpx.AsyncClient,
        *,
        destinations: Mapping[Destination, str],
    ) -> httpx.Response:
        return await caller.patch(
            "/settings",
            json={
                "destination_allowlist": {
                    kind: [url] for kind, url in destinations.items()
                }
            },
        )


@asynccontextmanager
async def identity_server(
    root: Path, *, profile: Literal["mac-mini", "iap"], oidc: FakeOIDC
):
    root.mkdir(parents=True, exist_ok=True)
    config = root / "harness.toml"
    config.write_text(
        'real_data = true\n[destination_allowlist]\noutbound = ["https://outbound.r1.example.test"]\n'
    )
    with pytest.MonkeyPatch.context() as env:
        env.setenv("HARNESS_CONFIG", str(config))
        env.delenv("HARNESS_REAL_DATA", raising=False)
        env.delenv("HARNESS_DESTINATION_ALLOWLIST", raising=False)
        harness = service_harness(
            root,
            {
                "lead": "---\ndescription: R1 synthetic role check\n---\nAnswer the task."
            },
            ScriptedModel({("llm:0",): final("Run complete")}),
            real_data_audit=FileAudit(root / "audit.jsonl"),
            destination_uses=(),
            masking_codes=await masking_codes(
                FakeSecretManager({"fixture": "synthetic-identity-key"}), "fixture"
            ),
        )
        if profile == "mac-mini":
            app = create_tailscale_app(
                harness,
                identities={
                    user: RunContext(user_id=user, tenant_id=TENANT)
                    for user in ("admin", "runner-a", "runner-b")
                },
                roles={"admin": "admin", "runner-a": "runner", "runner-b": "runner"},
                serve_marker=MARKER,
            )
        else:
            app = create_app(
                harness,
                auth=profile_auth(
                    oidc.config,
                    runner_groups={"synthetic-runners"},
                    admin_groups={"synthetic-admins"},
                    service_identities={(TENANT, "r1-automation")},
                ),
            )
        api = API(harness, app, oidc=None)
        try:
            yield IdentityServer(api, profile, oidc)
        finally:
            await api.close()
            await app.state.runs.close()
            harness.close()
