**Run context**:
Who a run acts for and with what: user id, tenant id, budget, credentials handle, permissions (empty until M2) and memory scope (from the building blocks). Saved at run start with the run id; a resume reads it back and never changes it; sub-agents inherit it.
_Avoid_: request context, session (a run context belongs to one run)
