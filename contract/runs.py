"""The LangGraph host's own tables as stores (ADR 0046, #80).

Each has a SQLite implementation in contract/sqlite.py and a Postgres one in
ports/postgres.py, so `runtimes/langgraph.py` keeps no SQL of its own.
"""

from collections.abc import Mapping
from typing import Protocol

from pydantic import JsonValue

from kernel.ids import RunScope
from kernel.version import VersionStamp

type Stamped = dict[tuple[str, ...], list[VersionStamp]]  # agent path -> oldest first


class StampLog(Protocol):
    """The stamps each thread's latest run recorded (K9)."""

    def begin(self, thread_id: str, run_id: str) -> None:
        """`run_id` is now the thread's latest run."""
        raise NotImplementedError

    def put(self, scope: RunScope, index: int, stamp: VersionStamp) -> None:
        """The `index`th stamp of the agent at `scope.path`; idempotent per index."""
        raise NotImplementedError

    def latest(self, thread_id: str) -> tuple[str, Stamped] | None:
        """The thread's latest run id and its stamps; None before any run."""
        raise NotImplementedError


class SegmentStore(Protocol):
    """The segment a thread's current run is in: one per `start`/`resume` call."""

    def first(self, thread_id: str) -> int:
        """A new run's first segment: 0."""
        raise NotImplementedError

    def next(self, thread_id: str) -> int:
        """The next segment of the thread's run."""
        raise NotImplementedError


class AnswerStore(Protocol):
    """Typed answers delivered to a thread's open questions, with their arrival time."""

    def deliver(
        self,
        thread_id: str,
        open_ids: Mapping[str, str],
        given: Mapping[str, object],
        now: float,
    ) -> dict[str, tuple[JsonValue, float]]:
        """Save `given`'s typed answers; every saved answer to a question still open.

        `open_ids` maps each open approval id to its interrupt id. An answer
        whose question closed is dropped.
        """
        raise NotImplementedError
