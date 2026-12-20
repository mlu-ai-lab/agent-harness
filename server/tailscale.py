"""F2.1 server composition seam (#437, ADR 0233)."""

from collections.abc import Mapping

from fastapi import FastAPI

from agents.harness import Harness
from kernel.ports import RunContext


def create_tailscale_app(
    harness: Harness, *, identities: Mapping[str, RunContext], serve_marker: str
) -> FastAPI:
    """Serve the run API with a deployment's Tailscale identity mapping."""
    raise NotImplementedError("#437 Tailscale sign-in")
