"""C5's storage half: keys, sequence numbers and exactly-once storage of UI events.

The outbox stores serialised AG-UI JSON but never imports `ag_ui`: the mapping
lives in `ports/agui.py` (invariant 1). Events are written inside durable steps
(invariant 14); a step that re-runs after a crash writes the same keys again, so
the stream a UI tails holds each event once.

- **Key.** `Outbox.emit` qualifies the caller's key with the scope's thread and
  run id: compact UTF-8 JSON `[thread_id, run_id, key]`. Every stored key includes
  both, so two runs on one thread, or two threads, never dedupe each other (C5).
  The scope's path is the step that wrote the event, not part of its identity: the
  caller's key names the event, so a second writer of the same event dedupes too.
- **Exactly once.** `OutboxStore.append` stores a key's first event and returns its
  sequence number; appending the key again changes nothing and returns the same
  number. The first write stays authoritative: a UI may already have shown it.
- **Sequence.** One counter per store, across every thread and run: 1, 2, 3, ...
  in commit order, with no gaps and never reused. A reader that has seen n events
  calls `read(n)` next, so a tailing UI never misses or repeats one. A thread's
  events never interleave across its runs or segments, because a thread has one
  live execution at a time (ADR 0012).
- **One thread's events.** A store may also implement `ThreadEvents`: a thread's
  events with their sequence numbers and run ids, read by the stored key's
  `[thread_id,` prefix. The run API streams a run from it (S1, ADR 0100).
"""

import json
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, JsonValue

from kernel.ids import RunScope


class OutboxStore(Protocol):
    def append(self, key: str, event: dict[str, JsonValue]) -> int:
        """Store `event` under a new `key` and return its sequence number.

        A key that is already stored keeps its event and its number, which is
        returned; the duplicate consumes no number.
        """
        raise NotImplementedError

    def read(self, after: int = 0) -> list[dict[str, JsonValue]]:
        """Events whose sequence number is greater than `after`, in order."""
        raise NotImplementedError


class StoredEvent(BaseModel):
    """One stored event with its sequence number and the run that wrote it."""

    seq: int
    run_id: str
    event: dict[str, JsonValue]


@runtime_checkable
class ThreadEvents(Protocol):
    """Optional beside `OutboxStore`: one thread's events, numbered (S1, ADR 0100)."""

    def thread(
        self, thread_id: str, after: int = 0, *, tenant_id: str | None = None
    ) -> list[StoredEvent]:
        """The thread's events whose sequence number is greater than `after`, in
        order; only rows of `tenant_id` when given (S3)."""
        raise NotImplementedError


def outbox_key(scope: RunScope, key: str) -> str:
    """The stored key: compact UTF-8 JSON `[thread_id, run_id, key]`.

    Stored keys depend on this encoding: never change it.
    """
    return json.dumps(
        [scope.thread_id, scope.run_id, key], separators=(",", ":"), ensure_ascii=False
    )


def thread_prefix(thread_id: str) -> str:
    """The start every stored key of `thread_id` shares: `["<thread_id>",`."""
    return json.dumps([thread_id], separators=(",", ":"), ensure_ascii=False)[:-1] + ","


def prefix_end(prefix: str) -> str:
    """Exclusive bytewise bound for an outbox prefix ending with a comma."""
    # A hyphen is the next byte after a comma.
    return prefix[:-1] + "-"


def key_thread(key: str) -> str | None:
    """The thread of a stored key (`outbox_key`); None for any other key."""
    try:
        parts = json.loads(key)
    except ValueError:
        return None
    if isinstance(parts, list) and parts and isinstance(parts[0], str):
        return parts[0]
    return None


def stored_event(seq: int, key: str, event: str) -> StoredEvent:
    """A row of `(seq, key, event)` as a `StoredEvent`."""
    return StoredEvent(seq=seq, run_id=json.loads(key)[1], event=json.loads(event))


class Outbox:
    def __init__(self, store: OutboxStore):
        self.store = store

    def emit(self, scope: RunScope, key: str, event: dict[str, JsonValue]) -> None:
        """Store `event` once per (thread, run, key); a re-emission changes nothing."""
        self.store.append(outbox_key(scope, key), event)

    def read(self, after: int = 0) -> list[dict[str, JsonValue]]:
        return self.store.read(after)

    def thread(
        self, thread_id: str, after: int = 0, *, tenant_id: str | None = None
    ) -> list[StoredEvent]:
        """`thread_id`'s events after `after`, only `tenant_id`'s when given; the
        store must be `ThreadEvents`."""
        if not isinstance(self.store, ThreadEvents):
            raise TypeError(f"{type(self.store).__name__} can't read one thread")
        return self.store.thread(thread_id, after, tenant_id=tenant_id)
