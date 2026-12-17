"""The inbox (K10, ADR 0084): a run's steers and follow-ups until it reads them.

Any sender `put`s input for a thread's unfinished run. The run `take`s it at a
step boundary, inside a durable step, under the execution's fence (C6): `take`
marks what it returns as read in the same transaction, and gives the same
answer again for the same scope, so a re-run step never loses or repeats input
and a stale executor reads nothing. The read is recorded (E2), so a replay
serves the same input without reading the inbox. A cancel is saved here too, for
the run to see at its next step boundary.

The kernel carries each message as opaque JSON (invariant 15); the brain folds
it into its transcript.
"""

from typing import Literal, Protocol

from pydantic import BaseModel, JsonValue

from kernel.ids import RunScope


class InboxEntry(BaseModel):
    seq: int
    kind: Literal["steer", "follow_up"]
    message: JsonValue


class InboxStore(Protocol):
    def put(self, thread_id: str, run_id: str, kind: str, message: JsonValue) -> int:
        """Save `message` for the run; returns its sequence number. Any sender."""
        raise NotImplementedError

    def take(self, scope: RunScope, kinds: frozenset[str]) -> list[InboxEntry]:
        """The run's unread entries of `kinds`, oldest first, marked read by
        `scope` (the step that reads them); the same answer again for the same
        scope. Fenced: under a stale fence it raises StaleFence and marks nothing."""
        raise NotImplementedError

    def cancel(self, thread_id: str, run_id: str) -> None:
        """Save a cancel for the run; idempotent."""
        raise NotImplementedError

    def cancelled(self, thread_id: str, run_id: str) -> bool:
        raise NotImplementedError
