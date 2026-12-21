"""Run API admission and reads (S1, S2, ADRs 0100 and 0190).

Versioned Postgres submissions and pause answers use the worker queue.
Other submissions, and forks, launch in this process. Reads combine queued
admissions with the outbox (C5) and saved terminal state. Streams use the outbox
sequence to resume delivering AG-UI events after a disconnect.

Every read is scoped to the caller's tenant (S3): the outbox is read through
`Outbox.thread(..., tenant_id=)`, so another tenant's events are never read,
even for a thread id the route already checked.

Resume answers are checked against the open `Interrupt`s of the run's pause
before anything is applied (D3, invariant 7): an id that isn't open, or an
answer that isn't a strict `Decision` (or `Choice`), is `Invalid`. The approver
or answerer is the caller, whatever the body says.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass

from pydantic import JsonValue, ValidationError

from agents.harness import Harness
from contract.events import is_client_execution, is_paused
from contract.fence import ThreadBusy
from contract.forks import ForkAccessDenied
from contract.outbox import StoredEvent
from contract.run_input import RunTask
from contract.runs import PauseAnswers, PauseChanged
from contract.spend import is_tenant_allowance
from contract.start_keys import StartKey
from contract.version import VersionChanged
from features.masking import mask_answers
from kernel.context import RunContext
from kernel.control import InputKind
from kernel.effects import Choice, Decision
from kernel.ports import NoActiveRun, RunStatus
from ports.agui import REASON, decision_from_resume
from ports.postgres import PostgresRunRequests
from runtimes.langgraph import LangGraphHost
from runtimes.wiring import Backend
from server.auth import Caller
from server.worker import answer, submit

logger = logging.getLogger(__name__)

POLL_S = 0.02  # how often a stream or a start looks at the outbox again


class RunError(Exception):
    status_code = 500


class NotFound(RunError):
    status_code = 404


class Forbidden(RunError):
    status_code = 403


class Conflict(RunError):
    """The thread's run is in no state for this: running here, or not paused."""

    status_code = 409


class Invalid(RunError):
    status_code = 422


@dataclass
class _Live:
    """The task running a thread's segment here; `run_id` once its run started."""

    task: asyncio.Task[RunStatus]
    run_id: str | None = None


class Runs:
    def __init__(self, harness: Harness):
        self.harness = harness
        # On the harness's pool, like every other store it reads (#110).
        backend = Backend(harness.database, pool=harness.pool)
        self.records = backend.recordings
        self.requests = backend.requests if isinstance(harness.database, str) else None
        host = harness.host
        self.leases = backend.leases if isinstance(harness.database, str) else None
        self.routing = (
            (self.leases, host.code_version)
            if self.leases is not None
            and isinstance(host, LangGraphHost)
            and host.code_version
            else None
        )
        self.live: dict[str, _Live] = {}  # by thread: one execution at a time
        self.failed: set[str] = set()  # run ids whose task raised once started

    # ---- reads ---------------------------------------------------------------------

    async def events(
        self, thread_id: str, after: int = 0, *, tenant_id: str
    ) -> list[StoredEvent]:
        return await asyncio.to_thread(
            self.harness.outbox.thread, thread_id, after, tenant_id=tenant_id
        )

    async def last_seq(self, thread_id: str, *, tenant_id: str) -> int:
        """The outbox sequence number of the thread's last event; 0 for none."""
        events = await self.events(thread_id, tenant_id=tenant_id)
        return events[-1].seq if events else 0

    async def started_after(
        self, thread_id: str, after: int, *, tenant_id: str
    ) -> str | None:
        """The run id of the thread's first RUN_STARTED after `after`, if any."""
        for stored in await self.events(thread_id, after, tenant_id=tenant_id):
            if stored.event.get("type") == "RUN_STARTED":
                return stored.run_id
        return None

    async def _active(
        self, thread_id: str, tenant_id: str
    ) -> tuple[str, str, str] | None:
        if self.leases is None:
            return None
        return await asyncio.to_thread(
            self.leases.active, thread_id, tenant_id=tenant_id
        )

    async def _worker_errors(
        self, thread_id: str, tenant_id: str
    ) -> dict[str, tuple[str, str]]:
        if not isinstance(self.requests, PostgresRunRequests):
            return {}
        return await asyncio.to_thread(
            self.requests.worker_errors, thread_id, tenant_id=tenant_id
        )

    async def _checkpoint_failure(self, thread_id: str) -> str | None:
        host = self.harness.host
        if isinstance(host, LangGraphHost):
            outcome = await host.checkpoint_outcome(thread_id)
            if outcome and outcome[1] == "failed":
                return outcome[0]
        return None

    async def runs(
        self, thread_id: str, *, tenant_id: str
    ) -> list[dict[str, JsonValue]]:
        """The thread's runs ordered by their first event, then admissions without events."""
        active = await self._active(thread_id, tenant_id)
        failures = await self._worker_errors(thread_id, tenant_id)
        last: dict[str, dict[str, JsonValue]] = {}
        for stored in await self.events(thread_id, tenant_id=tenant_id):
            if not is_client_execution(stored.event):
                last[stored.run_id] = stored.event
        for run_id in failures:
            last.setdefault(run_id, {})
        if active:
            last.setdefault(active[0], {})
        checkpoint_failure = await self._checkpoint_failure(thread_id) if last else None
        listed: list[dict[str, JsonValue]] = []
        for run_id, event in last.items():
            started = await asyncio.to_thread(self.records.started, run_id)
            row: dict[str, JsonValue] = {
                "run_id": run_id,
                "thread_id": thread_id,
                "agent": None if started is None else started.agent,
                "status": self._status(thread_id, run_id, event),
            }
            if active and active[0] == run_id:
                row.update(agent=active[1], status=active[2])
            if event.get("type") == "RUN_ERROR":
                row["error"] = event.get("message")
            if run_id == checkpoint_failure:
                row["status"] = "failed"
            if failure := failures.get(run_id):
                row.update(agent=failure[0], status="failed", error=failure[1])
            listed.append(row)
        return listed

    async def status(self, thread_id: str, run_id: str, *, tenant_id: str) -> str:
        active = await self._active(thread_id, tenant_id)
        if run_id in await self._worker_errors(thread_id, tenant_id):
            return "failed"
        if active and active[0] == run_id:
            return active[2]
        events = await self.events(thread_id, tenant_id=tenant_id)
        last = next(
            (
                e
                for e in reversed(events)
                if e.run_id == run_id and not is_client_execution(e.event)
            ),
            None,
        )
        if last is None:
            raise NotFound(f"no run {run_id!r} on thread {thread_id!r}")
        if await self._checkpoint_failure(thread_id) == run_id:
            return "failed"
        return self._status(thread_id, run_id, last.event)

    async def follow(
        self, thread_id: str, run_id: str, after: int = 0, *, tenant_id: str
    ) -> AsyncIterator[StoredEvent]:
        """The run's events after `after`, until it is paused or over here.

        Whether the run still runs is read before each read of the outbox, so the
        read that follows its end holds every event it wrote."""
        cursor = after
        while True:
            active = await self._active(thread_id, tenant_id)
            running = self._running(thread_id) == run_id or (
                active is not None and active[0] == run_id
            )
            batch = await self.events(thread_id, cursor, tenant_id=tenant_id)
            for stored in batch:
                if stored.run_id == run_id:
                    yield stored
            if batch:
                cursor = batch[-1].seq
            if not running:
                return
            await asyncio.sleep(POLL_S)

    def _running(self, thread_id: str) -> str | None:
        live = self.live.get(thread_id)
        return None if live is None or live.task.done() else live.run_id

    def _status(
        self, thread_id: str, run_id: str, last: Mapping[str, JsonValue]
    ) -> str:
        if self._running(thread_id) == run_id:
            return "running"
        if run_id in self.failed or last.get("type") == "RUN_ERROR":
            return "failed"
        if last.get("type") != "RUN_FINISHED":
            return "running"  # killed mid-segment: resumable, never replaced
        if is_paused(last):
            return "paused"
        result = last.get("result")
        status = result.get("status") if isinstance(result, dict) else None
        return status if isinstance(status, str) else "done"

    # ---- writes ----------------------------------------------------------------------

    async def _control_status(
        self, thread_id: str, run_id: str, *, tenant_id: str
    ) -> str:
        """Resolve a run-scoped request before calling a thread-scoped host method."""
        active = await self._active(thread_id, tenant_id)
        if run_id in await self._worker_errors(thread_id, tenant_id):
            return "failed"
        if active and active[0] == run_id and active[2] == "queued":
            raise Conflict(f"run {run_id!r} is queued")
        events = await self.events(thread_id, tenant_id=tenant_id)
        last = next(
            (
                e
                for e in reversed(events)
                if e.run_id == run_id and not is_client_execution(e.event)
            ),
            None,
        )
        if last is None:
            raise NotFound(f"no run {run_id!r} on thread {thread_id!r}")
        if await self._checkpoint_failure(thread_id) == run_id:
            return "failed"
        status = self._status(thread_id, run_id, last.event)
        if status in ("running", "paused"):
            live = self.live.get(thread_id)
            if (
                (active and active[0] != run_id)
                or events[-1].run_id != run_id
                or (live and live.run_id != run_id)
            ):
                raise Conflict(f"run {run_id!r} is no longer active")
        return status

    async def send_input(
        self,
        thread_id: str,
        run_id: str,
        message: JsonValue,
        *,
        kind: InputKind,
        tenant_id: str,
    ) -> dict[str, JsonValue]:
        status = await self._control_status(thread_id, run_id, tenant_id=tenant_id)
        if status not in ("running", "paused"):
            raise Conflict(f"run {run_id!r} is {status}, so it cannot accept input")
        try:
            await self.harness.host.send_input(
                thread_id, self.harness.mask_input(message, run_id=run_id), kind=kind
            )
        except NoActiveRun as error:
            raise Conflict(str(error)) from error
        except ValueError as error:
            raise Invalid(str(error)) from error
        return {"run_id": run_id, "status": status}

    async def cancel(
        self, thread_id: str, run_id: str, *, tenant_id: str
    ) -> dict[str, JsonValue]:
        status = await self._control_status(thread_id, run_id, tenant_id=tenant_id)
        if status in ("running", "paused"):
            try:
                await self.harness.host.cancel(thread_id)
            except (RuntimeError, VersionChanged, ThreadBusy) as error:
                raise Conflict(str(error)) from error
            status = await self.status(thread_id, run_id, tenant_id=tenant_id)
        return {"run_id": run_id, "status": status}

    async def start(
        self,
        thread_id: str,
        agent: str,
        task: RunTask,
        *,
        context: RunContext,
        max_cost_usd: float | None = None,
        timeout_s: float | None = None,
        fresh: bool = False,
        start_key: StartKey | None = None,
    ) -> dict[str, JsonValue]:
        if agent not in self.harness.registry.agents:
            raise Invalid(f"no agent {agent!r}")
        if context.tenant_id is None:
            raise ValueError("A run started over HTTP acts for a tenant (S3)")
        if self.routing is not None:
            task = self.harness.mask_input(task)
            leases, version = self.routing
            try:
                await self.harness.prepare_start(agent, task, context)
                run_id = await submit(
                    self.harness.host,
                    leases,
                    thread_id,
                    agent,
                    task,
                    code_version=version,
                    context=context,
                    max_cost_usd=max_cost_usd,
                    timeout_s=timeout_s,
                    fresh=fresh,
                    start_key=start_key,
                )
            except (RuntimeError, VersionChanged, ThreadBusy) as error:
                raise Conflict(str(error)) from error
            except (ValueError, KeyError) as error:
                raise Invalid(str(error)) from error
            return {"run_id": run_id, "status": "queued"}
        tenant_id = context.tenant_id
        before = await self.events(thread_id, tenant_id=tenant_id)
        run_id = await self._launch(
            thread_id,
            lambda: self.harness.run(
                agent,
                task,
                thread=thread_id,
                max_cost_usd=max_cost_usd,
                context=context,
                timeout_s=timeout_s,
                fresh=fresh,
            ),
            after=before[-1].seq if before else 0,
            tenant_id=tenant_id,
        )
        status = await self.status(thread_id, run_id, tenant_id=tenant_id)
        return {"run_id": run_id, "status": status}

    async def fork(
        self, thread_id: str, from_step: int, *, into: str, caller: Caller
    ) -> dict[str, JsonValue]:
        """Fork the thread's latest run from step `from_step` onto thread `into`
        (`Harness.fork`, S8): -> {thread_id, run_id, status}, once the fork's
        run has started."""
        try:
            run_id = await self._launch(
                into,
                lambda: self.harness.fork_for(
                    thread_id,
                    from_step=from_step,
                    into=into,
                    principal=(caller.tenant_id, caller.user_id),
                ),
                after=0,
                tenant_id=caller.tenant_id,
            )
        except ForkAccessDenied:
            raise NotFound(f"no forkable run on thread {thread_id!r}") from None
        status = await self.status(into, run_id, tenant_id=caller.tenant_id)
        return {"thread_id": into, "run_id": run_id, "status": status}

    async def resume(
        self,
        thread_id: str,
        run_id: str,
        answers: Mapping[str, Mapping[str, JsonValue]],
        entries: Sequence[Mapping[str, JsonValue]],
        *,
        caller: Caller,
    ) -> dict[str, JsonValue]:
        """Answer the run's pause by approval or question id, or with AG-UI
        `ResumeEntry`s, then continue it through `Harness.resume` (`Host.resume`)."""
        tenant_id = caller.tenant_id
        pause, _ = await self.require_paused(thread_id, run_id, tenant_id=tenant_id)
        outcome = pause.event["outcome"]
        assert isinstance(outcome, dict)
        interrupts = outcome.get("interrupts", [])
        assert isinstance(interrupts, list)
        open_ = {str(i["id"]): i for i in interrupts if isinstance(i, dict)}
        given = _answers(open_, answers, entries, caller.user_id)
        if (caller.via != "oidc" or caller.role != "tenant_admin") and any(
            is_tenant_allowance(open_[key], value) for key, value in given.items()
        ):
            raise Forbidden("A tenant admin must allow additional tenant spend")
        return await self.continue_pause(
            thread_id, run_id, given, tenant_id=tenant_id, expected=pause.seq
        )

    async def require_paused(
        self, thread_id: str, run_id: str, *, tenant_id: str
    ) -> tuple[StoredEvent, int]:
        status = await self._control_status(thread_id, run_id, tenant_id=tenant_id)
        if status != "paused":
            raise Conflict(f"run {run_id!r} is {status}, not paused")
        events = await self.events(thread_id, tenant_id=tenant_id)
        pause = next(
            (
                e
                for e in reversed(events)
                if e.run_id == run_id and not is_client_execution(e.event)
            ),
            None,
        )
        if (
            pause is None
            or events[-1].run_id != run_id
            or self._status(thread_id, run_id, pause.event) != "paused"
        ):
            raise Conflict(f"run {run_id!r} is no longer paused")
        return pause, events[-1].seq

    async def continue_pause(
        self,
        thread_id: str,
        run_id: str,
        answers: Mapping[str, Decision | Choice],
        *,
        tenant_id: str,
        expected: int | None = None,
    ) -> dict[str, JsonValue]:
        pause, last = await self.require_paused(thread_id, run_id, tenant_id=tenant_id)
        if expected is not None and pause.seq != expected:
            raise Conflict(f"the pause on thread {thread_id!r} has changed")
        given = PauseAnswers(run_id, last)
        given.update(answers)
        if self.routing is not None:
            if self.harness.masking is not None:
                given.update(mask_answers(self.harness.masking, given, run_id=run_id))
            try:
                await answer(self.harness.host, self.routing[0], thread_id, given)
            except (RuntimeError, VersionChanged, ThreadBusy, PauseChanged) as error:
                raise Conflict(str(error)) from error
            return {"run_id": run_id, "status": "queued"}
        await self._launch(
            thread_id,
            lambda: self.harness.resume(thread_id, given),
            after=last,
            tenant_id=tenant_id,
        )
        status = await self.status(thread_id, run_id, tenant_id=tenant_id)
        return {"run_id": run_id, "status": status}

    async def _launch(
        self,
        thread_id: str,
        segment: Callable[[], Awaitable[RunStatus]],
        *,
        after: int,
        tenant_id: str,
    ) -> str:
        """Run one segment in a task here; its run id once it started.

        The run started when its RUN_STARTED is in the outbox after `after`. What
        the host raised before that (nothing was saved) is the caller's error;
        a run that raises later is failed."""
        busy = self.live.get(thread_id)
        if busy is not None and not busy.task.done():
            raise Conflict(f"thread {thread_id!r} has a run running")

        async def run() -> RunStatus:
            return await segment()

        live = _Live(asyncio.create_task(run()))
        self.live[thread_id] = live
        try:
            live.run_id = await self._started(thread_id, live.task, after, tenant_id)
        except BaseException:
            if self.live.get(thread_id) is live:
                del self.live[thread_id]
            raise
        live.task.add_done_callback(lambda task: self._ended(live, task))
        return live.run_id

    async def _started(
        self, thread_id: str, task: asyncio.Task[RunStatus], after: int, tenant_id: str
    ) -> str:
        while True:
            done = task.done()  # before the read: a run that started shows in it
            run_id = await self.started_after(thread_id, after, tenant_id=tenant_id)
            if run_id is not None:
                return run_id
            if done:
                try:
                    return task.result().run_id
                except NotImplementedError:
                    raise
                except (RuntimeError, VersionChanged, ThreadBusy) as error:
                    raise Conflict(str(error)) from error
                except (ValueError, KeyError) as error:
                    raise Invalid(str(error)) from error
            await asyncio.sleep(POLL_S)

    def _ended(self, live: _Live, task: asyncio.Task[RunStatus]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None and live.run_id is not None:
            self.failed.add(live.run_id)
            logger.error("run %s raised", live.run_id, exc_info=error)

    async def close(self, timeout_s: float = 5) -> None:
        """Stop waiting for this process's runs (a shutdown)."""
        tasks = [live.task for live in self.live.values() if not live.task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=timeout_s)


def _answers(
    open_: Mapping[str, Mapping[str, JsonValue]],
    answers: Mapping[str, Mapping[str, JsonValue]],
    entries: Sequence[Mapping[str, JsonValue]],
    caller: str,
) -> dict[str, Decision | Choice]:
    """Every answer, checked against the open interrupts, as the caller's."""
    given: dict[str, Decision | Choice] = {}

    def add(key: object, read: Callable[[Mapping[str, JsonValue]], Decision | Choice]):
        if not isinstance(key, str) or key not in open_:
            raise Invalid(f"{key!r} is not open in the pause")
        if key in given:
            raise Invalid(f"{key!r} is answered twice")
        try:
            given[key] = read(open_[key])
        except ValidationError as error:
            raise Invalid(f"{key!r}: {error}") from error

    for key, fields in answers.items():
        add(key, lambda interrupt, f=fields: _from_fields(interrupt, f, caller))
    for entry in entries:
        add(
            entry.get("interruptId"),
            lambda interrupt, e=entry: _from_entry(interrupt, e, caller),
        )
    if not given:
        raise Invalid("no answers")
    return given


def _from_fields(
    interrupt: Mapping[str, JsonValue], fields: Mapping[str, JsonValue], caller: str
) -> Decision | Choice:
    if interrupt.get("reason") == REASON:
        return Decision.model_validate({**fields, "approver": caller}, strict=True)
    return Choice.model_validate({**fields, "answerer": caller}, strict=True)


def _from_entry(
    interrupt: Mapping[str, JsonValue], entry: Mapping[str, JsonValue], caller: str
) -> Decision | Choice:
    payload = entry.get("payload")
    if interrupt.get("reason") != REASON:
        fields = payload if isinstance(payload, dict) else {}
        return Choice.model_validate({**fields, "answerer": caller}, strict=True)
    if isinstance(payload, dict):
        entry = {**entry, "payload": {**payload, "approver": caller}}
    decision = decision_from_resume(dict(entry))
    return decision.model_copy(update={"approver": caller})
