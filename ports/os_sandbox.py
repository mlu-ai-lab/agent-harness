"""OS-level SandboxBackend acceptance seam (F7, ADR 0262)."""

from pathlib import Path

from contract.sandbox import Sandbox, SandboxBackend


class OsSandbox(SandboxBackend):
    def __init__(
        self,
        root: Path | None = None,
        *,
        allowed_domains: tuple[str, ...] = (),
    ) -> None:
        raise NotImplementedError("OS-level sandbox backend (#470)")

    async def attach(self, name: str) -> Sandbox:
        raise NotImplementedError("OS-level sandbox attach (#470)")

    async def create(self, name: str, *, network: bool = False) -> Sandbox:
        raise NotImplementedError("OS-level sandbox create (#470)")

    async def delete(self, name: str) -> None:
        raise NotImplementedError("OS-level sandbox delete (#470)")
