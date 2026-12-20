"""The LangGraph host's own tables as stores (ADR 0046, #80), and the carried
state a thread's next run continues (ADR 0095).

Each store has a SQLite implementation in contract/sqlite.py and a Postgres one
in ports/postgres.py, so `runtimes/langgraph.py` keeps no SQL of its own. Queued
runs' requests are Postgres only, as the lease table is (S7).
"""

from collections.abc import Mapping
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from contract.run_input import RunTask
from contract.version import VersionStamp
from kernel.context import RunContext
from kernel.effects import Choice, Decision, Usage
from kernel.ids import RunScope

type Stamped = dict[tuple[str, ...], list[VersionStamp]]  # agent path -> oldest first


class PauseChanged(ValueError):
    """The pause a client answered has already moved on."""


class PauseAnswers(dict[str, Decision | Choice]):
    """Answers prepared against a particular pause read from the outbox."""

    def __init__(self, run_id: str, seq: int):
        super().__init__()
        self.run_id = run_id
        self.seq = seq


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

    def count(self, scope: RunScope) -> int:
        """Read the calls marked so far without recording another send."""
        raise NotImplementedError

    def mark(self, scope: RunScope) -> int:
        """Mark a model call about to start at `scope`; the calls marked there so
        far, this one included. One autocommit statement, so the mark is saved
        before the call starts, and concurrent marks lose no count."""
        raise NotImplementedError


class Tally:
    """What one execution of a run has spent so far: `Paused.usage` (ADR 0065).

    Every agent's gate adds the cost of each result it records, under the
    result's effect path: a model step's, a charged failure's lost calls, and a
    finished sub-agent's `AgentResult.usage`, which replaces what the child's own
    gate added below its path, so no call counts twice. The sum is what
    `AgentResult.usage` sums, from the same results. Kept in memory for one
    execution and never saved: a resume replays the run and re-counts each
    saved result from zero, under the same paths.
    """

    def __init__(self) -> None:
        self._spent: dict[tuple[str, ...], Usage] = {}

    def add(self, path: tuple[str, ...], usage: Usage) -> None:
        below = [
            p for p in self._spent if len(p) > len(path) and p[: len(path)] == path
        ]
        for counted in below:
            del self._spent[counted]
        self._spent[path] = usage

    @property
    def usage(self) -> Usage:
        return sum((self._spent[p] for p in sorted(self._spent)), Usage())


class Answer(Decision):
    """A delivered answer: our `Decision`, validated strictly.

    The kernel reads a decision strictly (ADR 0011); lax validation would turn
    `"approved": "yes"` into an approval. The LangGraph host also asks with it
    as each question's response schema.
    """

    model_config = ConfigDict(strict=True, title="Decision")


class ChoiceAnswer(Choice):
    """A delivered answer to a question (F9): our `Choice`, validated strictly,
    as a decision is. The LangGraph host asks each question with it."""

    model_config = ConfigDict(strict=True, title="Choice")


def typed(answer: object) -> Answer | ChoiceAnswer | None:
    """`answer` read strictly as a decision or a question's choice, or None when
    it is neither. The two never overlap: each requires a field the other lacks."""
    wire = answer.model_dump(mode="json") if isinstance(answer, BaseModel) else answer
    for kind in (Answer, ChoiceAnswer):
        try:
            return kind.model_validate(wire)
        except ValidationError:
            continue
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


class Carried(BaseModel):
    """What a thread's last finished run leaves its next run, when it ended done
    (ADR 0095): its root agent, who it acted for, and the agent's final state."""

    agent: str
    tenant_id: str | None = None
    user_id: str | None = None
    state: dict[str, JsonValue]

    @classmethod
    def of(
        cls, agent: str, context: RunContext, state: dict[str, JsonValue]
    ) -> Carried:
        """The carried state of a done run of `agent` acting under `context`."""
        return cls(
            agent=agent,
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            state=state,
        )


def carried(saved: object) -> Carried | None:
    """`saved` read as a `Carried`; None for anything else, such as nothing
    saved, or a LangGraph run's output from before #184."""
    try:
        return Carried.model_validate(saved)
    except ValidationError:
        return None


def previous_state(
    last: Carried | None, agent: str, context: RunContext
) -> dict[str, JsonValue] | None:
    """The state a run of `agent` under `context` continues: the thread's last
    run's, if that run was the same agent acting for the same tenant and user;
    else None, and the run starts fresh."""
    if last is None:
        return None
    same = (last.agent, last.tenant_id, last.user_id)
    return last.state if same == (agent, context.tenant_id, context.user_id) else None


class RunRequest(BaseModel):
    """A start queued for a worker (S7, ADR 0106): what `Host.start` would be
    given, the run id it runs under, and the code version that queued it."""

    run_id: str
    agent: str
    task: RunTask
    code_version: str
    max_cost_usd: float | None = None
    context: RunContext = RunContext()
    timeout_s: float | None = None
    fresh: bool = Field(default=False, exclude_if=lambda value: not value)


class RunRequests(Protocol):
    """Versioned starts and forks, including requests `submit` queued.
    An answer reads a paused run's code version from its immutable request."""

    def put(self, thread_id: str, request: RunRequest) -> None:
        raise NotImplementedError

    def get(self, thread_id: str, run_id: str) -> RunRequest | None:
        raise NotImplementedError
