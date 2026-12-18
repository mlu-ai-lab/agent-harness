"""The M2b test kit: `fake_clock` and `worker_pool` (docs/test-plan.md section 4).

`FakeClock` keeps the time in a file, so the lease table in every worker
process, the test and the retention job read one clock, and a test moves it on
instead of waiting for a lease to expire or a retention window to pass.

`WorkerPool` runs N worker processes (tests/workers_scenario.py) on one Postgres
database, each with a code version. Any of them can be killed at a `CRASH_AT`
label (`os._exit(9)`), frozen and thawed (SIGSTOP, SIGCONT: a holder that stops
renewing but lives on), or terminated. Every process appends what it claimed,
renewed, released and ran to `<root>/pool.jsonl`; `claims()` counts the claims
per run. A stub's NotImplementedError in a worker is raised again in the test.
"""

import json
import os
import signal
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from tests.support import ROOT, ExecutionLog

POLL_S = 0.05
WAIT_S = 60.0


class FakeClock:
    """A clock in a file: `clock()` reads it, `advance(s)` moves it on. It starts
    at the real time, so times the stores write and the clock agree."""

    def __init__(self, path: Path, start: float | None = None):
        self.path = Path(path)
        if start is not None or not self.path.exists():
            self.set(time.time() if start is None else start)

    def __call__(self) -> float:
        return float(self.path.read_text())

    def set(self, now: float) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        staged = self.path.with_suffix(".next")
        staged.write_text(repr(now))
        os.replace(staged, self.path)  # a reader never sees half a number

    def advance(self, seconds: float) -> float:
        self.set(self() + seconds)
        return self()

    def days(self, days: float) -> float:
        return self.advance(days * 86400)


class WorkerPool:
    def __init__(self, root: Path, database: str, clock: FakeClock):
        self.root, self.database, self.clock = Path(root), database, clock
        # Worker processes read `<root>/clock`.
        assert clock.path == self.root / "clock", "the pool's clock is <root>/clock"
        self.root.mkdir(parents=True, exist_ok=True)
        self.processes: dict[str, subprocess.Popen] = {}
        self.scenarios: set[str] = set()

    # ---- workers ------------------------------------------------------------

    def start(
        self,
        name: str,
        *,
        scenario: str = "investigation",
        code_version: str = "v1",
        crash: str | None = None,
        drain: bool = False,
        ttl_s: float = 15,
        renew_s: float = 0.5,
    ) -> None:
        """Start worker `name` serving `scenario`'s runs of `code_version`, and
        wait until it serves (a stub it hit is raised here)."""
        self.init(scenario)
        assert name not in self.processes, f"worker {name!r} already started"
        env = {k: v for k, v in os.environ.items() if k != "CRASH_AT"}
        if crash:
            env["CRASH_AT"] = crash
        argv = [
            sys.executable, "-m", "tests.workers_scenario", str(self.root),
            self.database, scenario, name, code_version, "1" if drain else "0",
            str(ttl_s), str(renew_s),
        ]  # fmt: skip
        with (self.root / f"{name}.err").open("w") as err:
            self.processes[name] = subprocess.Popen(
                argv, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=err
            )
        self.wait(lambda: self.events("serving", worker=name), f"{name} serving")

    def init(self, scenario: str) -> None:
        if scenario not in self.scenarios:
            from tests.workers_scenario import init

            init(self.root, scenario)
            self.scenarios.add(scenario)

    def kill(self, name: str) -> None:
        """SIGKILL, for a kill at no particular label."""
        self.processes[name].kill()
        self.processes[name].wait(10)

    def freeze(self, name: str) -> None:
        os.kill(self.processes[name].pid, signal.SIGSTOP)

    def thaw(self, name: str) -> None:
        os.kill(self.processes[name].pid, signal.SIGCONT)

    def exit_code(self, name: str) -> int | None:
        return self.processes[name].poll()

    def wait_exit(self, name: str, timeout: float = WAIT_S) -> int:
        self.wait(lambda: self.exit_code(name) is not None, f"{name} exits", timeout)
        return self.processes[name].returncode

    def close(self) -> None:
        for process in self.processes.values():
            if process.poll() is None:
                os.kill(process.pid, signal.SIGCONT)  # a frozen one can't stop
                process.terminate()
        for process in self.processes.values():
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()

    # ---- what they did --------------------------------------------------------

    def events(self, event: str | None = None, **match) -> list[dict]:
        path = self.root / "pool.jsonl"
        lines = path.read_text().splitlines() if path.exists() else []
        found = [json.loads(line) for line in lines]
        return [
            e
            for e in found
            if (event is None or e["event"] == event)
            and all(e.get(k) == v for k, v in match.items())
        ]

    def claims(self, thread_id: str | None = None) -> list[dict]:
        """Every claim, in order: worker, code version, token, run, expiry."""
        match = {} if thread_id is None else {"thread_id": thread_id}
        return self.events("claimed", **match)

    def claim_counts(self) -> Counter:
        """Claims per (run id, worker)."""
        return Counter((c["run_id"], c["worker"]) for c in self.claims())

    def statuses(self, thread_id: str) -> list[dict]:
        """Statuses whose worker has committed the release of their lease."""
        events = self.events(thread_id=thread_id)
        released = {
            (e["worker"], e["token"]) for e in events if e["event"] == "released"
        }
        return [
            e["status"]
            for e in events
            if e["event"] == "status" and (e["worker"], e["token"]) in released
        ]

    def wait(self, found: Callable[[], Any], what: str, timeout: float = WAIT_S) -> Any:
        """Poll `found` until it is truthy; a worker's stub is raised here."""
        deadline = time.monotonic() + timeout
        while True:
            for stub in self.events("stub"):
                raise NotImplementedError(stub["message"])
            value = found()
            if value:
                return value
            if time.monotonic() > deadline:
                raise TimeoutError(f"waited {timeout}s for {what}\n{self.errors()}")
            time.sleep(POLL_S)

    def wait_status(self, thread_id: str, kind: str, timeout: float = WAIT_S) -> dict:
        """Wait for the thread's next status of `kind` and its lease release."""

        def last():
            for status in reversed(self.statuses(thread_id)):
                if kind == "paused" and "requests" in status:
                    return status
                if "result" in status and status["result"]["status"] == kind:
                    return status
            return None

        return self.wait(last, f"{thread_id} {kind}", timeout)

    def errors(self) -> str:
        return "\n".join(
            f"--- {path.name}\n{path.read_text()[-2000:]}"
            for path in sorted(self.root.glob("*.err"))
            if path.read_text().strip()
        )

    def executions(self) -> Counter:
        return ExecutionLog(self.root / "executions.log").counts()

    def open_gate(self, gate: str) -> None:
        (self.root / "gates").mkdir(exist_ok=True)
        (self.root / "gates" / gate).touch()

    # ---- the test's side: queue runs and answers, as the routes do -------------

    def host(self, scenario: str):
        from tests.workers_scenario import build

        self.init(scenario)
        return build(self.root, self.database, scenario, worker="test")

    def leases(self):
        from ports.postgres import PostgresLeaseStore

        return PostgresLeaseStore(self.database, clock=self.clock)

    async def submit(
        self,
        thread_id: str,
        agent: str,
        task: str,
        *,
        scenario: str,
        code_version: str = "v1",
        **options,
    ) -> str:
        from server.worker import submit

        return await submit(
            self.host(scenario), self.leases(), thread_id, agent, task,
            code_version=code_version, **options,
        )  # fmt: skip

    async def answer(
        self, thread_id: str, answers: Mapping[str, object], *, scenario: str
    ) -> None:
        from server.worker import answer

        await answer(self.host(scenario), self.leases(), thread_id, answers)


def approvals(paused: dict) -> dict:
    """Mi's approval of every request in a paused status (as JSON)."""
    from kernel.effects import Decision

    return {
        r["approval_id"]: Decision(
            approved=True, args_hash=r["args_hash"], approver="Mi"
        )
        for r in paused["requests"]
    }
