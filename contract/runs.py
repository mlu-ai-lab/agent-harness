"""The LangGraph host's own tables as stores (ADR 0046, #80).

Each has a SQLite implementation in contract/sqlite.py and a Postgres one in
ports/postgres.py, so `runtimes/langgraph.py` keeps no SQL of its own. Queued
runs' requests are Postgres only, as the lease table is (S7).
"""

from collections.abc import Mapping
from typing import Protocol

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from kernel.context import RunContext
from kernel.effects import Decision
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


class CallMarks(Protocol):
    """A durable mark per capped model call, saved before the call starts (K11,
    ADR 0062): a step that runs again after a kill knows how many calls it lost."""

    def mark(self, scope: RunScope) -> int:
        """Mark a model call about to start at `scope`; the calls marked there so
        far, this one included. One autocommit statement, so the mark is saved
        before the call starts, and concurrent marks lose no count."""
        raise NotImplementedError


class Answer(Decision):
    """A delivered answer: our `Decision`, validated strictly.

    The kernel reads a decision strictly (ADR 0011); lax validation would turn
    `"approved": "yes"` into an approval. The LangGraph host also asks with it
    as each question's response schema.
    """

    model_config = ConfigDict(strict=True, title="Decision")


def typed(answer: object) -> Answer | None:
    """`answer` read strictly as a decision, or None when it isn't one."""
    wire = answer.model_dump(mode="json") if isinstance(answer, BaseModel) else answer
    try:
        return Answer.model_validate(wire)
    except ValidationError:
        return None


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

        `open_ids` maps each open approval id to its LangGraph interrupt id. An answer
        whose question closed is dropped. Only answers that are `typed` are
        saved; the others are sent on as they are, for the question to reject.
        One transaction, so a kill saves all of `given` or none of it.
        """
        raise NotImplementedError


class RunRequest(BaseModel):
    """A start queued for a worker (S7, ADR 0106): what `Host.start` would be
    given, the run id it runs under, and the code version that queued it."""

    run_id: str
    agent: str
    task: str
    code_version: str
    max_cost_usd: float | None = None
    context: RunContext = RunContext()


class RunRequests(Protocol):
    """The requests `submit` queued, kept after the run starts: `answer` reads
    a paused run's code version from its request."""

    def put(self, thread_id: str, request: RunRequest) -> None:
        raise NotImplementedError

    def get(self, thread_id: str, run_id: str) -> RunRequest | None:
        raise NotImplementedError
