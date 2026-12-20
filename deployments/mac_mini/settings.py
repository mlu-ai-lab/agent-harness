"""Settings shared by the Mac mini profile and its service processes."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

LOOPBACK = "127.0.0.1"
MARKER = "WEB_TAILSCALE_SERVE_MARKER"
WEB_HEALTH = b"agent-harness:web"
SERVER_ID = "agent-harness:api"
SERVER_HEALTH = json.dumps(SERVER_ID).encode()


class DeploymentError(RuntimeError):
    pass


@dataclass(frozen=True)
class Ports:
    server: int = 8123
    web: int = 3000
    https: int = 8443
    database: int = 54339

    @classmethod
    def from_env(cls) -> Ports:
        defaults = cls()
        values = {}
        for role, default in vars(defaults).items():
            name = cls.setting(role)
            try:
                value = int(os.environ.get(name, default))
            except ValueError:
                value = 0
            if not 1 <= value <= 65535:
                raise DeploymentError(f"Set {name} to a port from 1 to 65535.")
            values[role] = value
        if len(set(values.values())) != len(values):
            raise DeploymentError("Choose distinct MAC_MINI_*_PORT settings.")
        return cls(**values)

    @staticmethod
    def setting(role: str) -> str:
        return f"MAC_MINI_{role.upper()}_PORT"

    def env(self) -> dict[str, str]:
        return {self.setting(role): str(port) for role, port in vars(self).items()}
