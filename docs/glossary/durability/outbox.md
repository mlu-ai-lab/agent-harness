**Outbox**:
The store of AG-UI events a UI tails, each written once under a key of thread, run id and the event's own key, and numbered 1, 2, 3, ... in commit order. A step that runs again writes the same keys, which changes nothing.
_Avoid_: event log, stream (the stream is what a UI reads from it)
