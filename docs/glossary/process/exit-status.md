**Exit status**:
The exit code `just run` ends with, one per run status: 0 done, 1 failed, 2 paused, 3 stopped, whichever budget ran out; `--json`'s `reason` says which. A usage error exits 64, outside the run statuses (D2, ADR 0067).
