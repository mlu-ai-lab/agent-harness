**Raised run**:
A run that ended by raising instead of finishing or pausing (K2): a brain bug, or an error no step turned into a result. Hosts tell observers through `RunErrors.run_raised`; LangGraph only once its saved state holds the error, so a segment that can still be resumed isn't one.
_Avoid_: failed run (a run whose agent ended `failed` finished)
