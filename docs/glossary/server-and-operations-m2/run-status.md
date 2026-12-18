**Run status**:
What the run API lists for a run: `running`, `paused`, `done`, `stopped` or `failed`. Read from the run's last event in the outbox (a pause's interrupts, or the result's status), and `running` while the server's task runs it.
_Avoid_: state (that is LangGraph's saved state), outcome (that is AG-UI's `RUN_FINISHED` field)
