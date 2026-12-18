"""One worker process of `worker_pool` (M2b: X7, X19, U67, J5).

    python -m tests.workers_scenario <root> <database> <scenario> <worker> <code version> <drain 0|1> <ttl_s> <renew_s>

The process builds its scenario's host on the Postgres `database`, wraps it and
a `PostgresLeaseStore` on the pool's `FakeClock` in loggers, and serves a
`Worker` until it stops, is killed or is terminated. Every claim, renewal,
release, `StaleFence` and run status goes to `<root>/pool.jsonl`, and every model
and tool call to `<root>/executions.log`, so counts hold across processes.
Kills come from `CRASH_AT` in test doubles only (tests/support.py `crash_at`).

Scenarios:
- investigation: the crash catalogue's investigator (tests/scenario.py), traced
  to `<root>/spans-<worker>.jsonl`; kill labels as in X1 and X3.
- sandbox: the X12 runner with three contained commands on a `FakeSandboxBackend`
  in `<root>/sandboxes`; kill label `sandbox:echo three`.
- versions: agent files in `<root>/agents` (so `just fork` run in `<root>` builds
  the same agents): `counter` (two `step` calls, kill label `tool:step:<name>`),
  `gated` (an approval-gated `publish`) and `slow` (`wait_for` a gate file the
  test opens with `WorkerPool.open_gate`).
"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

from agents.tools import tool
from contract.fence import StaleFence
from contract.leases import held
from tests.support import ExecutionLog, ScriptedModel, crash_at, final, response

ROOT_ENV = "WORKERS_ROOT"  # the pool's folder, for the versions scenario's tools

COUNTER_ANSWER = "a b"
GATED_ANSWER = "published"
SLOW_ANSWER = "waited"
SANDBOX_ANSWER = "three commands"

VERSIONS_FILES = {
    "counter": "---\ndescription: Counts in steps\ntools: [step]\n---\nStep a, then b.\n",
    "gated": "---\ndescription: Publishes\ntools: [publish]\n---\nPublish the text.\n",
    "slow": "---\ndescription: Waits\ntools: [wait_for]\n---\nWait for the gate.\n",
}


def _log() -> ExecutionLog:
    return ExecutionLog(Path(os.environ[ROOT_ENV]) / "executions.log")


@tool
def step(name: str) -> str:
    """Take one named step."""
    _log().append("tool step:" + name)
    crash_at("tool:step:" + name)
    return name


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a text."""
    _log().append("tool publish")
    return GATED_ANSWER


@tool
async def wait_for(gate: str) -> str:
    """Wait until the test opens a gate."""
    _log().append("tool wait_for:" + gate)
    path = Path(os.environ[ROOT_ENV]) / "gates" / gate
    while not path.exists():
        await asyncio.sleep(0.05)
    return SLOW_ANSWER


class VersionsModel(ScriptedModel):
    """One scripted model for the three agents, told apart by their tools."""

    SCRIPTS = {  # noqa: RUF012
        "step": {
            ("llm:0",): response(calls=[("call_0", "step", {"name": "a"})]),
            ("llm:1",): response(calls=[("call_0", "step", {"name": "b"})]),
            ("llm:2",): final(COUNTER_ANSWER),
        },
        "publish": {
            ("llm:0",): response(calls=[("call_0", "publish", {"text": "news"})]),
            ("llm:1",): final(GATED_ANSWER),
        },
        "wait_for": {
            ("llm:0",): response(calls=[("call_0", "wait_for", {"gate": "slow"})]),
            ("llm:1",): final(SLOW_ANSWER),
        },
    }

    async def complete(self, request):
        self.requests.append(request)
        names = {t.name for t in request.tools}
        [agent] = [name for name in self.SCRIPTS if name in names]
        path = "/".join(request.path)
        self.log.append(f"llm {agent} /{path}")
        result = self.SCRIPTS[agent][request.path]
        crash_at(f"after_llm:{agent}/{path}")
        return result


def sandbox_files() -> dict[str, str]:
    return {
        "runner": "---\ndescription: Runs commands\nsandbox: {}\n---\nYou run commands.\n"
    }


def sandbox_script():
    def command(call_id, text):
        return response(calls=[(call_id, "run_command", {"command": text})])

    return {
        ("llm:0",): command("call_0", "echo one"),
        ("llm:1",): command("call_1", "echo two"),
        ("llm:2",): command("call_2", "echo three"),
        ("llm:3",): final(SANDBOX_ANSWER),
    }


def init(root: Path, scenario: str) -> None:
    """What every process of `scenario` reads: skills or agent files."""
    from tests.blocks import agent_files
    from tests.support import write_skill

    root.mkdir(parents=True, exist_ok=True)
    if scenario == "investigation":
        write_skill(root, "v1")
        write_skill(root, "EVIL", source="untrusted")
    elif scenario == "sandbox":
        agent_files(root, sandbox_files())
    else:
        agent_files(root, VERSIONS_FILES)


def build(root: Path, database: str, scenario: str, *, worker: str = "test"):
    """The scenario's host on `database`."""
    from agents.harness import Harness
    from ports.otel import OpenTelemetryObserver
    from tests.support import file_traced

    os.environ[ROOT_ENV] = str(root)
    log = ExecutionLog(root / "executions.log")
    provider, _ = file_traced(root / f"spans-{worker}.jsonl")
    tracer = OpenTelemetryObserver(provider)
    if scenario == "investigation":
        from tests.scenario import build as investigation

        host, _ = investigation(root, "langgraph", database=database, watchers=[tracer])
        return host
    if scenario == "sandbox":
        from tests.blocks import FakeSandboxBackend

        harness = Harness.from_dir(
            root / "agents",
            model=ScriptedModel(sandbox_script(), log),
            runtime="langgraph",
            home=root / f"home-{worker}",
            database=database,
            sandbox=FakeSandboxBackend(root / "sandboxes"),
            observers=[tracer],
        )
        return harness.host
    harness = Harness.from_dir(
        root / "agents",
        model=VersionsModel({}, log),
        tools=[step, publish, wait_for],
        runtime="langgraph",
        home=root / f"home-{worker}",
        database=database,
        observers=[tracer],
    )
    return harness.host


class PoolLog:
    """`<root>/pool.jsonl`, appended with fsync so a kill loses no line."""

    def __init__(self, root: Path, worker: str, code_version: str):
        self.log = ExecutionLog(root / "pool.jsonl")
        self.worker, self.code_version = worker, code_version

    def write(self, event: str, **fields) -> None:
        line = {
            "event": event,
            "worker": self.worker,
            "code_version": self.code_version,
        }
        self.log.append(json.dumps(line | fields | {"at": time.time()}))


def logged(lease) -> dict:
    """A lease's fields for the pool's log: the name the Worker claimed under is
    `lease_worker`, so `worker` stays the pool's name for the process."""
    fields = lease.model_dump(mode="json")
    fields["lease_worker"] = fields.pop("worker")
    return fields


class LoggedLeases:
    """A LeaseStore that logs what its worker claimed, renewed and released."""

    def __init__(self, inner, log: PoolLog, clock):
        self.inner, self.log, self.clock = inner, log, clock

    def enqueue(self, thread_id, run_id, *, code_version):
        return self.inner.enqueue(thread_id, run_id, code_version=code_version)

    def claim(self, worker, *, code_version, ttl_s):
        lease = self.inner.claim(worker, code_version=code_version, ttl_s=ttl_s)
        if lease is not None:
            self.log.write(
                "claimed",
                clock=self.clock(),
                run_code_version=code_version,
                **logged(lease),
            )
        return lease

    def renew(self, lease, *, ttl_s):
        try:
            renewed = self.inner.renew(lease, ttl_s=ttl_s)
        except StaleFence:
            self.log.write("stale", op="renew", **logged(lease))
            raise
        self.log.write("renewed", clock=self.clock(), **logged(renewed))
        return renewed

    def release(self, lease):
        self.inner.release(lease)
        self.log.write("released", **logged(lease))


class LoggedHost:
    """The worker's host: logs each run's status, or what it raised."""

    def __init__(self, inner, log: PoolLog):
        self.inner, self.log = inner, log

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def _logged(self, method, thread_id, call):
        try:
            status = await call
        except StaleFence as error:
            self.log.write("stale", op=method, thread_id=thread_id, message=str(error))
            raise
        except Exception as error:
            self.log.write(
                "raised",
                method=method,
                thread_id=thread_id,
                error=type(error).__name__,
                message=str(error),
            )
            raise
        lease = held()
        assert lease is not None
        self.log.write(
            "status",
            method=method,
            thread_id=thread_id,
            token=lease.token,
            status=status.model_dump(mode="json"),
        )
        return status

    async def start(self, thread_id, agent, task, **options):
        call = self.inner.start(thread_id, agent, task, **options)
        return await self._logged("start", thread_id, call)

    async def resume(self, thread_id, answers, **options):
        call = self.inner.resume(thread_id, answers, **options)
        return await self._logged("resume", thread_id, call)

    async def fork(self, thread_id, *, from_step):
        call = self.inner.fork(thread_id, from_step=from_step)
        return await self._logged("fork", thread_id, call)


async def serve(root, database, scenario, worker, code_version, drain, ttl_s, renew_s):
    from ports.postgres import PostgresLeaseStore
    from server.worker import Worker
    from tests.workers import FakeClock

    log = PoolLog(root, worker, code_version)
    clock = FakeClock(root / "clock")
    try:
        host = LoggedHost(build(root, database, scenario, worker=worker), log)
        leases = LoggedLeases(PostgresLeaseStore(database, clock=clock), log, clock)
        log.write("serving", drain=drain)
        await Worker(
            host, leases, code_version=code_version, ttl_s=ttl_s, renew_s=renew_s
        ).serve(drain=drain)
    except NotImplementedError as error:
        log.write("stub", message=str(error))
        return
    log.write("stopped")


if __name__ == "__main__":
    root, database, scenario, worker, version, drain, ttl, renew = sys.argv[1:9]
    asyncio.run(
        serve(
            Path(root),
            database,
            scenario,
            worker,
            version,
            drain == "1",
            float(ttl),
            float(renew),
        )
    )
