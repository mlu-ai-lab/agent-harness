"""Opt-in Tailscale Serve authentication (F2.1, ADR 0233)."""

import re
from collections.abc import Mapping
from ipaddress import ip_address
from secrets import compare_digest

from agents.harness import Harness
from contract.extras import extra_imports
from kernel.ports import RunContext
from server.app import create_app
from server.auth import Caller, DeploymentRole, Unauthorized
from server.notifications import NotificationSender

with extra_imports("server"):
    from fastapi import FastAPI, Request


def _loopback(request: Request) -> bool:
    if request.client is None:
        return False
    try:
        return ip_address(request.client.host).is_loopback
    except ValueError:
        return False


class TailscaleAuth:
    def __init__(
        self,
        identities: Mapping[str, RunContext],
        serve_marker: str,
        *,
        roles: Mapping[str, DeploymentRole] | None = None,
    ):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", serve_marker):
            raise ValueError("The Serve marker must be a nonempty URL-safe token")
        self._marker = serve_marker.encode()
        roles = roles or {}
        if roles.keys() - identities.keys():
            raise ValueError("Each configured role needs a mapped identity")
        self._callers: dict[str, Caller] = {}
        for login, identity in identities.items():
            if not login or not identity.user_id or not identity.tenant_id:
                raise ValueError(
                    "Each Tailscale mapping needs a login, user and tenant"
                )
            self._callers[login] = Caller(
                user_id=identity.user_id,
                tenant_id=identity.tenant_id,
                via="tailscale",
                deployment_role=roles.get(login),
            )

    def authenticate_request(self, request: Request) -> Caller:
        if not _loopback(request):
            raise Unauthorized("Tailscale authentication requires a loopback peer")

        markers = request.headers.getlist("tailscale-serve-marker")
        if len(markers) != 1 or not compare_digest(markers[0].encode(), self._marker):
            raise Unauthorized("Tailscale Serve marker refused")

        logins = request.headers.getlist("tailscale-user-login")
        caller = self._callers.get(logins[0]) if len(logins) == 1 else None
        if caller is None:
            raise Unauthorized("Tailscale identity refused")
        return caller


def create_tailscale_app(
    harness: Harness,
    *,
    identities: Mapping[str, RunContext],
    serve_marker: str,
    roles: Mapping[str, DeploymentRole] | None = None,
    run_worker: bool = False,
    notification_sender: NotificationSender | None = None,
    notification_types: Mapping[str, bool] | None = None,
) -> FastAPI:
    """Serve the run API on loopback with ASGI proxy-header rewriting disabled."""
    return create_app(
        harness,
        auth=TailscaleAuth(identities, serve_marker, roles=roles),
        run_worker=run_worker,
        notification_sender=notification_sender,
        notification_types=notification_types,
    )
