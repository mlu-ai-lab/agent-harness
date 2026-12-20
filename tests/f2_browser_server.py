"""F1's local launcher with the F2 test deployment's server sign-in."""

import sys

from kernel.ports import RunContext
from server.tailscale import create_tailscale_app
from tests.f1_server import main


def tailscale_app(harness, **_f1_options):
    return create_tailscale_app(
        harness,
        identities={
            "owner@tailnet.example": RunContext(user_id="alice", tenant_id="acme")
        },
        serve_marker="fixture-serve-marker",
    )


if __name__ == "__main__":
    main(sys.argv[1:], app_factory=tailscale_app)
