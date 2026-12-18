**Sandbox sweep**:
Deleting the run sandboxes idle past their time-to-live, from the sandbox index. A Harness sweeps when it starts a run; M2's retention job can too.
_Avoid_: garbage collection, cleanup (a finished run's sandbox is deleted when it finishes, not swept)
