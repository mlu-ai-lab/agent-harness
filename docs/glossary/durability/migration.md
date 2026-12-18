**Migration**:
One numbered plain-SQL change to a backend's schema. `harness_migrations` records each version applied; opening any store applies the ones above it, each once, in its own transaction (ADR 0085, ADR 0102). LangGraph's checkpoint tables have their own (`checkpoint_migrations`).
_Avoid_: schema version (the number, not the change), upgrade (that is K9's state upgrade)
