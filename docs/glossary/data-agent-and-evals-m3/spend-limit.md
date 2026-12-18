**Spend limit**:
The most a user or a tenant may spend on model calls in one UTC day or month, across all their runs (F8, ADR 0113). Reaching it pauses the run at its next model call with a question; it never fails the run by itself.
_Avoid_: cost cap (that is per run), budget (that is the run context's per-run cap)
