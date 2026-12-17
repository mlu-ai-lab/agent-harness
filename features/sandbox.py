"""The sandbox block (F7, ADR 0070): one sandbox per run, and the contained tool
`run_command` that acts in it.

The run's sandbox is named by `sandbox_name`; a resume reattaches to it, and a
sandbox that is gone is rebuilt by replaying the run's `SandboxLog`, with no model
call repeated. No network by default; with `network=True`, `run_command` is a
`write` tool that needs approval. No secret enters the sandbox.
"""

from contract.sandbox import SandboxBackend, SandboxLog
from kernel.pipeline import Stage


class SandboxExtension:
    stage = Stage.TOOL
    provides = frozenset({"sandbox"})

    def __init__(
        self,
        backend: SandboxBackend,
        log: SandboxLog,
        *,
        image: str | None = None,
        network: bool = False,
        ttl_s: float = 3600,
    ):
        raise NotImplementedError("#160: SandboxExtension (F7)")
