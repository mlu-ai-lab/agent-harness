"""Retention (S9, #128, ADR 0089, ADR 0140): a window per tenant and a stub per run.

The retention job deletes the contents of every run that ended more than its
tenant's window ago (30 days by default) from every store, call marks included,
and keeps a `RetentionStub`: the run's ledger keys, so a retried key still never
runs its side effect again (invariant 6), and its cost total. The run's audit
lines stay in the audit table. Paused runs haven't ended, so they are kept.
Running the job twice changes nothing.

As built (ADR 0140):

- A run ended when its last outbox event is a `RUN_FINISHED` with a result
  (done, stopped or failed), the run API's own reading (ADR 0100); it ended at
  the time that event was stored (`outbox.at`).
- Each run is forgotten under its thread's fence (C6), so no execution of the
  thread runs meanwhile; busy threads and Postgres threads with queued or
  leased runs are left for the next night.
- One transaction per run deletes its rows from every table in `RUN_TABLES`, its
  outbox events and its `ledger_scopes`,
  rewrites its ledger results to a spent
  `unknown_outcome` that holds no content, and writes its stub. The thread's own
  state (`THREAD_TABLES` and the checkpointer's checkpoints and writes) goes with
  the thread's latest run only: a later run on the thread continues from it
  (ADR 0095), so it stays while that run is kept.
- Every table is listed here as deleted per run, per thread or kept; a store that
  adds a table adds it to one list (tests/unit/test_retention.py checks).
"""

import json
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol, cast

from pydantic import BaseModel

from contract.fence import ThreadBusy, ThreadLock, fenced
from contract.outbox import prefix_end, thread_prefix
from contract.tokens import MCPPendingRows
from kernel.effects import EffectResult

DAY_S = 86400.0
DEFAULT_DAYS = 30.0
RETENTION_DAYS = "HARNESS_RETENTION_DAYS"  # tenant id -> days, as JSON (ADR 0099)

# Rows of one run, deleted by (thread_id, run_id).
RUN_TABLES = (
    "approvals",
    "pins",
    "recordings",
    "recorded_runs",
    "recorded_asks",
    "inbox_entries",
    "recorded_boundaries",
    "inbox_runs",
    "attempts",
    "model_call_marks",
    "langgraph_stamps",
    "run_files",
    "sandbox_log",
    "timeline",
    "forks",
    "run_requests",
    "feedback",
    "notification_sends",
)
# A thread's own state, deleted by thread_id with the thread's latest run.
THREAD_TABLES = ("langgraph_runs", "langgraph_segments", "langgraph_answers")
# Deleted per run, but not by (thread_id, run_id) alone: the outbox by its key's
# `[thread_id, run_id,` prefix, `ledger_scopes` once its keys are read.
KEYED_TABLES = ("outbox", "ledger_scopes")
# Kept: no run content, or the stub itself. `ledger` is kept with its results
# rewritten (`spent`); thread_fences must keep growing (C6); `sandboxes` is the
# sandbox sweeper's index; `mcp_tokens` are a user's sealed MCP OAuth tokens (S4),
# not a run's. The spend tables hold shared window totals and replay markers.
# Start keys keep request hashes and run references so repeat deliveries can't
# start a second run after the first run's contents expire (S5).
# SQLite's outbox_floor preserves the counter from before ADR 0122.
# Built-in memory belongs to its scope and outlives individual runs (ADR 0140).
KEPT_TABLES = (
    "erasure_counts",
    "erasure_pending",
    "erasure_receipts",
    "erasure_trace_refs",
    "saved_eval_cases",
    "ledger",
    "retention_stubs",
    "threads",
    "api_keys",
    "audit",
    "thread_fences",
    "sandboxes",
    "harness_migrations",
    "mcp_tokens",
    "mcp_pending_authorizations",  # independently expired by OAuth and retain()
    "spend_counters",
    "spend_tokens",  # SQLite
    "spend_dedup",  # Postgres
    "start_keys",
    "outbox_floor",  # SQLite
    "run_leases",  # Postgres; one scheduling slot per thread
    "memory_scope_owners",
    "memory_files",  # SQLite
    "memory_operations",
    "memory_metadata",
    "agent_memory",  # Postgres
    "agent_memory_operations",
    "agent_memory_metadata",
    "notification_cursor",  # tenant-level outbox position
    "notification_devices",  # device registrations outlive any one run
)

SPENT = (
    "The retention job deleted this call's result (S9); the call ran, so it never"
    " runs again"
)


class RetentionStub(BaseModel):
    thread_id: str
    run_id: str
    tenant_id: str | None
    ledger_keys: list[str]
    cost_usd: float | None
    ended_at: float
    # The run's audit lines stay in the audit table.


class EndedRun(BaseModel):
    """A run that ended, as the outbox shows it: what its stub keeps, and whether
    it is its thread's latest run, whose thread state goes with it."""

    thread_id: str
    run_id: str
    tenant_id: str | None
    ended_at: float
    cost_usd: float | None
    latest: bool


class RetentionStore(Protocol):
    """Where the job keeps its stubs (SQLiteRetentionStore, PostgresRetentionStore)."""

    def put(self, stub: RetentionStub) -> None:
        """Idempotent per (thread, run)."""
        raise NotImplementedError

    def get(self, thread_id: str, run_id: str) -> RetentionStub | None:
        raise NotImplementedError


class RunContents(Protocol):
    """Beside `RetentionStore` on both backends: the runs that ended, and one run's
    contents deleted for its stub."""

    def ended(self, thread_id: str | None = None) -> list[EndedRun]:
        """Every run that ended (only `thread_id`'s when given), oldest first."""
        raise NotImplementedError

    def forget(self, run: EndedRun) -> bool:
        """Delete `run`'s contents and keep its stub, in one fenced transaction;
        False, changing nothing, when its contents are already gone."""
        raise NotImplementedError


class Checkpoints(Protocol):
    """The runtime's checkpointer (runtimes/langgraph.py): a thread's checkpoints
    and writes deleted through LangGraph's own `delete_thread`."""

    def forget(self, thread_id: str) -> None:
        raise NotImplementedError


def window_s(tenant_id: str | None, windows: Mapping[str, float], default: float):
    """The tenant's window in seconds."""
    days = windows.get(tenant_id, default) if tenant_id is not None else default
    return float(days) * DAY_S


def _run_window(
    stores: object,
    run: EndedRun,
    windows: Mapping[str, float],
    default_days: float,
    real_data_days: float | None,
) -> float:
    if (
        real_data_days is not None
        and run.tenant_id not in windows
        and cast(Any, stores).erasure.real_data_run(run.thread_id, run.run_id)
    ):
        return real_data_days * DAY_S
    return window_s(run.tenant_id, windows, default_days)


def due(
    stores: object,
    *,
    now: float,
    windows: Mapping[str, float],
    default_days: float = DEFAULT_DAYS,
    real_data_days: float | None = None,
) -> list[EndedRun]:
    """The runs `retain` would delete at `now`, oldest first; changes nothing."""
    contents: RunContents = cast(Any, stores).retention
    earliest_window = min(
        default_days,
        real_data_days if real_data_days is not None else default_days,
        min(windows.values(), default=default_days),
    )
    indexed_read = getattr(contents, "ended_before", None)
    candidates = (
        contents.ended()
        if indexed_read is None
        else indexed_read(now - earliest_window * DAY_S)
    )
    return [
        run
        for run in candidates
        if run.ended_at
        <= now - _run_window(stores, run, windows, default_days, real_data_days)
    ]


def retain(
    stores: object,
    *,
    now: float,
    windows: Mapping[str, float],  # tenant id -> window in days
    default_days: float = DEFAULT_DAYS,
    real_data_days: float | None = None,
) -> int:
    """Delete the contents of every run that ended more than its tenant's window
    before `now`, keeping a stub per run; returns the runs deleted. Idempotent.

    `stores`: a `runtimes.wiring.Backend`, or any object with its `retention`
    (`RunContents`) and `threads` (`ThreadLock`), and optionally `checkpoints`
    (`Checkpoints`) for the LangGraph host's (`runtimes.langgraph.LangGraphStores`);
    without it, no checkpoint is deleted (PlainHost keeps none). If present,
    `retention_threads` takes the fence only when no worker owns queued work
    for the thread. Also clears expired MCP authorizations when the backend
    provides an MCP store.
    """
    contents: RunContents = cast(Any, stores).retention
    backend = cast(Any, stores)
    mcp_tokens = getattr(backend, "mcp_tokens", None)
    if isinstance(mcp_tokens, MCPPendingRows):
        mcp_tokens.expire_pending(now)
    threads: ThreadLock = getattr(backend, "retention_threads", None) or backend.threads
    checkpoints: Checkpoints | None = getattr(stores, "checkpoints", None)
    deleted = 0
    for run in due(
        stores,
        now=now,
        windows=windows,
        default_days=default_days,
        real_data_days=real_data_days,
    ):
        try:
            fence = threads.acquire(run.thread_id)
        except ThreadBusy:
            continue  # running now: the next night's job takes it
        try:
            with fenced(fence):
                # Read again under the fence: a run started since may have made
                # this one no longer its thread's latest.
                now_ended = {r.run_id: r for r in contents.ended(run.thread_id)}
                current = now_ended.get(run.run_id)
                if current is None or current.ended_at > now - _run_window(
                    stores, current, windows, default_days, real_data_days
                ):
                    continue  # forgotten or ended again since the candidate read
                if current.latest and checkpoints is not None:
                    # Before the stub: a crash between leaves the run listed, so
                    # the next job deletes the rest; the other order would not.
                    checkpoints.forget(run.thread_id)
                deleted += contents.forget(current)
        finally:
            threads.release(fence)
    return deleted


def parse_windows(raw: str | None) -> dict[str, float]:
    """HARNESS_RETENTION_DAYS: a JSON object of tenant id to days (ADR 0099);
    unset or empty is no overrides. Raises ValueError for anything else."""
    if not raw or not raw.strip():
        return {}
    try:
        given = json.loads(raw)
    except ValueError as error:
        raise ValueError(f"HARNESS_RETENTION_DAYS is not JSON: {error}") from None
    if not isinstance(given, dict):
        raise ValueError("HARNESS_RETENTION_DAYS must be a JSON object of days")
    windows: dict[str, float] = {}
    for tenant, days in given.items():
        if isinstance(days, bool) or not isinstance(days, int | float) or days <= 0:
            raise ValueError(
                f"HARNESS_RETENTION_DAYS[{tenant!r}] must be a positive number of days"
            )
        windows[tenant] = float(days)
    return windows


def spent(path: str) -> str:
    """The ledger result a retained call keeps, as stored JSON: done, with no
    content, so a retry raises `unknown_outcome` and never runs (C1)."""
    parts = json.loads(path)
    effect_id = str(parts[-1]) if parts else ""
    result = EffectResult(
        effect_id=effect_id, error_kind="unknown_outcome", error=SPENT
    )
    return result.model_dump_json(exclude={"status"})


def run_prefix(thread_id: str, run_id: str) -> str:
    """The start every stored outbox key of the run shares (contract/outbox.py)."""
    return (
        json.dumps([thread_id, run_id], separators=(",", ":"), ensure_ascii=False)[:-1]
        + ","
    )


def ended_run(
    key: str,
    event: str,
    at: float | None,
    tenant_id: str | None,
) -> tuple[str, str, EndedRun | None]:
    """A run's last outbox row as (thread, run, the run if it ended)."""
    thread_id, run_id = json.loads(key)[:2]
    parsed = json.loads(event)
    result = parsed.get("result") if isinstance(parsed, dict) else None
    if (
        at is None
        or parsed.get("type") != "RUN_FINISHED"
        or not isinstance(result, dict)
    ):
        return thread_id, run_id, None
    return (
        thread_id,
        run_id,
        EndedRun(
            thread_id=thread_id,
            run_id=run_id,
            tenant_id=tenant_id,
            ended_at=float(at),
            cost_usd=_cost(result.get("usage")),
            latest=False,
        ),
    )


def retention_candidates(
    rows: Iterable[tuple[int, str, str, float, str | None]],
    has_later: Callable[[str, str, int], bool],
) -> list[EndedRun]:
    """Check possible terminal events in sequence order against all later events."""

    def follows(prefix: str, seq: int) -> bool:
        return has_later(prefix, prefix_end(prefix), seq)

    candidates = []
    for seq, key, event, at, tenant in rows:
        thread, run_id, run = ended_run(key, event, at, tenant)
        if run is not None and not follows(run_prefix(thread, run_id), seq):
            candidates.append(
                run.model_copy(
                    update={"latest": not follows(thread_prefix(thread), seq)}
                )
            )
    return candidates


def latest_runs(
    rows: list[tuple[str, str, EndedRun | None]],
) -> list[EndedRun]:
    """The ended runs of each thread's last rows, in seq order, each marked
    `latest` when no later run on its thread exists."""
    last: dict[str, str] = {}
    for thread_id, run_id, _ in rows:
        last[thread_id] = run_id
    return [
        run.model_copy(update={"latest": last[run.thread_id] == run.run_id})
        for _, _, run in rows
        if run is not None
    ]


def _cost(usage: object) -> float | None:
    """The run's cost total from its result's usage (kernel.effects.Usage as
    JSON): 0 for no calls, None when a call had no price."""
    if not isinstance(usage, dict):
        return 0.0
    cost = usage.get("cost_usd")
    if cost is None:
        tokens = ("input", "output", "cache_read", "cache_write")
        return 0.0 if not any(usage.get(t) for t in tokens) else None
    return float(cost)
