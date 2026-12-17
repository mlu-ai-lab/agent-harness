# 0103 · A step that kept its answer folds it without calling the model again

Status: proposed in the PR for #171, 2026-12-17. Closes ADR 0078's open edge 1.

- `ModelStep` runs the lost-call charge, the stop and the model call inside the step's kept outcome (`Events.kept(scope, first, parse)`; LangGraphHost's nested `outcome` task). A step re-run after a kill that came after its answer was kept gets that answer back and neither charges nor calls, whatever budget it has left. Reason: the kept answer is the one the brain folds and the stream shows, so a second call bought nothing and cost one paid call per such kill.
- The kept answer is saved with its charge: a `ChargedResult` whose `lost` is the calls lost before the call that answered, and `model_result` reads it back. A later run adds nothing. Reason: after the answer was kept, a re-run marks but never calls, so the marks after it are no lost calls; the only lost calls are those charged when the answer was kept.
- Without a sink, or on PlainHost, `Events.kept` runs `first` every time, so nothing changes there.
- This replaces two lines of earlier ADRs: ADR 0062's "a step re-run after `_kept` saved its outcome counts that earlier call as lost" and ADR 0078's "with budget left, a step that kept an answer still calls the model again". ADR 0078's `_stopped` path, which read the kept answer before stopping, is folded into this one: a step with a kept answer never reaches the stop.
- X6 (`tests/crash/test_investigation.py`, protected) and two tests in `tests/unit/test_event_stream.py` now expect one model call for the re-run step. Mi approved the change on #171 (17 Dec 2026). Reason: they pinned the re-call this ADR removes; the stream they check is unchanged.
- `CostCap.tla` keeps the charge with the kept answer (`klost`), folds a kept answer in `Refold` without a `Mark`, and checks a new property, `KeptAnswerCalledOnce`. The `kept-answer-called-again` mutant (a call outside the kept outcome, the code before this ADR) breaks it; `kept-answer-charged-as-lost` now stands for a charge read before the kept answer. Reason: invariant 17.
- A run in flight before this change, killed after its step kept an answer saved without a charge, folds that answer uncharged for the calls it lost before or after it. Reason: the saved answer can't tell how many calls it followed; this is a one-time miss, like ADR 0062's unmarked calls in flight.
- Rejected: calling again and discarding the new answer, as before. Reason: a paid call per kill for nothing.
- Rejected: reading the marks after the kept answer to charge them. Reason: those runs never called, so charging them would overcount; and a count-only read of the marks needs a new `CallMarks` method.

Open edges: none.
