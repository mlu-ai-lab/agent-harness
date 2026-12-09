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
"""

import json
from typing import Protocol

from pydantic import JsonValue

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


def outbox_key(scope: RunScope, key: str) -> str:
    """The stored key: compact UTF-8 JSON `[thread_id, run_id, key]`.

    Stored keys depend on this encoding: never change it.
    """
    return json.dumps(
        [scope.thread_id, scope.run_id, key], separators=(",", ":"), ensure_ascii=False
    )


class Outbox:
    def __init__(self, store: OutboxStore):
        self.store = store

    def emit(self, scope: RunScope, key: str, event: dict[str, JsonValue]) -> None:
        """Store `event` once per (thread, run, key); a re-emission changes nothing."""
        self.store.append(outbox_key(scope, key), event)

    def read(self, after: int = 0) -> list[dict[str, JsonValue]]:
        return self.store.read(after)
