"""Run workers and automatic recovery (S7, #53, #56, ADR 0086).

A worker claims a queued run from the lease table, runs it through its `Host`
and renews its lease every `renew_s` seconds while it runs. A worker that dies
stops renewing; once its lease expires another worker of the same code version
takes the run over with a higher fencing number, so every write the old holder
still makes raises `StaleFence`. Paused runs hold no lease: `answer` queues one
again. Workers are version-tagged: each claims only runs stamped with its own
code version, and a draining worker finishes the runs of its version, then stops.

`submit` and `answer` are what the start, resume and webhook routes call once
workers run the runs (M2b); the M2b T0 (#180) names them (ADR 0099).
"""

from collections.abc import Mapping

from contract.leases import LeaseStore
from kernel.context import RunContext
from kernel.effects import Choice, Decision
from kernel.ports import Host


class NoWorker(RuntimeError):
    """No worker of the run's code version is left to run it. The message names
    `just fork <thread> --from <step>`, which moves the run to the current code."""


class Worker:
    def __init__(
        self,
        host: Host,
        leases: LeaseStore,
        *,
        code_version: str,
        ttl_s: float = 15,
        renew_s: float = 5,
    ):
        self.host, self.leases = host, leases
        self.code_version, self.ttl_s, self.renew_s = code_version, ttl_s, renew_s

    async def serve(self, *, drain: bool = False) -> None:
        """Claim and run runs of this worker's code version until cancelled.
        `drain`: claim nothing new of other versions, and stop when none of this
        version is queued or running."""
        raise NotImplementedError("#53: Worker.serve (S7)")


async def submit(
    host: Host,
    leases: LeaseStore,
    thread_id: str,
    agent: str,
    task: str,
    *,
    code_version: str,
    max_cost_usd: float | None = None,
    timeout_s: float | None = None,
    context: RunContext | None = None,
) -> str:
    """Queue a start of `agent` on `task` in `thread_id`, stamped `code_version`,
    for a worker of that version to run; returns the run id."""
    raise NotImplementedError("#53: submit (S7)")


async def answer(
    host: Host,
    leases: LeaseStore,
    thread_id: str,
    answers: Mapping[str, Decision | Choice],
) -> None:
    """Save answers to a paused run and queue it again for its code version.
    Raises NoWorker when no worker of that version is left (#56)."""
    raise NotImplementedError("#53: answer (S7)")
