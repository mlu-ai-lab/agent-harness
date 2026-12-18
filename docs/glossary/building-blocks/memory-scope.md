**Memory scope**:
Whose memory a run reads and writes: `user`, `tenant` or `agent`, from the run context, else the agent file's `memory:`. Its key (`scope_key`) quotes every id, so tenants never mix; a scope whose ids the run context lacks fails closed (ADR 0108).
