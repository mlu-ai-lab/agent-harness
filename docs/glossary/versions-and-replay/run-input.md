**Run input**:
What a run was started with: its task and cost cap. Hosts hand it to observers that implement `RunInputs`, right after `run_started`; the Recorder keeps it, with the run context, so the run can be replayed.
