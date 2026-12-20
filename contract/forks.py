"""Forks (S8, #51, ADR 0088, ADR 0122): a new run on a new thread that reuses
another run's first k turns.

A fork's step k is the root agent's k-th turn, counted from 1: its model call
`llm:<k-1>` and the batch that call asked for, every effect id of which carries
the same `<k-1>` (`tool:<k-1>.<i>`, `agent:<k-1>.<i>`, `tool:<k-1>.<i>/ask:<n>`);
a sub-agent's steps sit under its `agent:` id, so they share its turn (ADR 0099).
Pin and version steps belong to no turn: a fork runs them again, on the current
code, so it pins again and records its own version stamp.

`ForkLog` keeps each fork's source (thread, run, k), which the inspector shows
as `forked_from`. Each backend's store keeps it in a `forks` table whose rows
carry the new thread's tenant (ADR 0105).
"""

import re
from typing import Protocol

from pydantic import BaseModel

from kernel.context import RunContext

type ForkPrincipal = tuple[str, str]  # tenant, user


class ForkAccessDenied(PermissionError):
    """The selected source run acts for a different principal."""


def check_fork_access(context: RunContext, principal: ForkPrincipal | None) -> None:
    if principal is not None and principal != (context.tenant_id, context.user_id):
        raise ForkAccessDenied("The source run belongs to another principal")


_TURN = re.compile(r"^(?:llm|tool|agent):(\d+)")
# The steps a fork can take from its source: model calls, tool calls,
# sub-agents and questions. A pin, version, stamp or kept outcome is part of
# the step above it, or runs again.
_STEPS = re.compile(r"^(?:llm|tool|agent):\d+(?:\.\d+)?(?:/ask:\d+)?$")


class ForkSource(BaseModel):
    """Where a fork came from: the run it reused and how many of its turns."""

    thread_id: str
    run_id: str
    from_step: int


class ForkDiverged(RuntimeError):
    """The current code asks, inside the reused turns, for a step the source
    run can't serve; the fork stops there rather than call the model or a tool
    the source already answered."""


class ForkLog(Protocol):
    def put(self, thread_id: str, run_id: str, source: ForkSource) -> None:
        """Record that run `run_id` on `thread_id` is a fork of `source`; the
        first record per run is kept."""
        raise NotImplementedError

    def source(self, run_id: str) -> ForkSource | None:
        """The source of run `run_id`, or None when it isn't a fork."""
        raise NotImplementedError


def turn(path: tuple[str, ...]) -> int | None:
    """The root turn, counted from 1, that the step at `path` belongs to; None
    for the root's pin and version steps, which belong to none."""
    if not path:
        return None
    found = _TURN.match(path[0])
    return None if found is None else int(found.group(1)) + 1


def reusable(path: tuple[str, ...], from_step: int) -> bool:
    """Whether a fork from step `from_step` takes the step at `path` from its
    source: a model call, tool call, sub-agent or question in turns 1 to
    `from_step`, at any depth."""
    number = turn(path)
    return (
        number is not None
        and number <= from_step
        and _STEPS.match(path[-1]) is not None
    )


def root_model_call(path: tuple[str, ...]) -> bool:
    """The root agent's model call: the step a turn starts with."""
    return len(path) == 1 and path[0].startswith("llm:")


def check_step(from_step: object) -> int:
    """`from_step` as a turn count; raises ValueError unless it is an int >= 1."""
    if type(from_step) is not int or from_step < 1:
        raise ValueError(f"from_step must be a turn counted from 1, not {from_step!r}")
    return from_step


def turns(paths: list[tuple[str, ...]]) -> int:
    """How many root turns a run made, by its root model calls' paths."""
    return max((t for p in paths if root_model_call(p) and (t := turn(p))), default=0)
