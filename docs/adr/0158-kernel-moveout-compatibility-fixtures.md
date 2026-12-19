# 0158 · Read pre-moveout runs on SQLite and Postgres

Status: accepted for #315

- Capture the fixtures from production code at `0a797122` (the merged #323 spec). Reason: a later writer could silently produce checkpoints that only the later reader understands.
- Store the database rows for each backend, including the original task IDs, checkpoint bytes and pending writes. Reason: rebuilding the same effects on a fresh graph cannot expose a change in task registration order or saved payloads.
- Reopen each capture in a fresh database or schema and resume through `LangGraphHost` with the original test doubles. Reason: only a fresh host can prove the saved state is sufficient.
- Pin full recordings and run profiles, the ordered outbox keys and the extra model and tool calls after recovery. Reason: a matching final answer alone would miss repeated calls, lost charges and duplicate events.

| Capture | Saved boundary | Readback |
| --- | --- | --- |
| `approval` | Two sibling reads finished and the write waits on approval | Approve the saved request, run the write once and finish on the same run ID |
| `kept_charge` | First kill after the provider returned at `llm:2`; second kill after the retry kept its answer and lost charge and emitted an event | Reuse that answer and charge, never call `llm:2` a third time, and read the charge through the replay model |
| `spend` | Day-window question blocks the fourth model call | Refuse resume without the guard, then allow the saved question and finish at $0.04 |
| `approval` with stamp rows omitted | Same checkpoint with the version log absent | Refuse live resume even when the caller accepts a version change |

The fixture header holds the saved pause, paid model-call counts at capture, and the expected store and execution observations before and after resume. Each later line holds one native database row. Migrations initialise the test database before the rows load. The spend double fixes the UTC day so the pause remains in its original window.

The capture driver lives in `tests/unit/kernel_compatibility.py`. To reproduce the fixtures, run that driver and its tests against the source revision named above with `TEST_DATABASE_URL` set. Use `python -m tests.unit.kernel_compatibility capture <fresh-scratch-directory>` from the locked development environment. Generated IDs and timestamps differ between captures, so normal test runs load the committed rows and future move-out tickets keep those rows frozen.
