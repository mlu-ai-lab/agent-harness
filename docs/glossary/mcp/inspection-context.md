**Inspection context**:
A run context an author gives `Harness(inspection=...)` so the build can list the MCP servers that need credentials, for `explain()` and the name checks. Its secrets are resolved like a run's and never kept (ADR 0080).
_Avoid_: run context (no run acts for it)
