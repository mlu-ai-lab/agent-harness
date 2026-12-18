**Delegation**:
A `RunAgent` the gate accepted, carrying the child's share of the run's step budget. A host runs a sub-agent only for a delegation, so a brain can start only the sub-agents its agent declared.
_Avoid_: handoff, RunAgent (the brain's request before the gate accepts it), sub-agent (the agent that runs)
