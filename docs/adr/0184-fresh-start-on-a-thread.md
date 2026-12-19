# 0184 · Start a run without carried thread state

Status: decided by Mi, 19 December 2026 (#200). Resolves the fresh-start edge of ADR 0095.

- Accept `fresh=True` on `Host.start` and `"fresh": true` on run creation. Reason: callers can start from the new task while retaining the thread and all prior run records.
- Select the run's initial state at admission and use the existing durable start input. Reason: a paused or recovered fresh run keeps the same starting state.
- Carry the fresh run's state when it finishes successfully. Reason: the next run can continue from this run under the existing continuation rules.
