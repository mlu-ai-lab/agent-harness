# 0163 · Version policy outside the kernel

Status: implemented for #320

- `contract/version.py` owns the version stamp, canonical schema hashes, saved start envelope and resume comparison. Reason: the host can check compatibility before dispatch without making the loop depend on the version record.
- The kernel schedules pinning, the version step and the loop in that order. The host supplies the version step and returns the saved brain state. Reason: existing checkpoint task positions and the JSON envelope, including its span metadata, must remain readable.
- The contract compares against the latest accepted stamp while requiring an upgrade path from the original stamp. State loading and upgrades stay in the kernel. Reason: accepting another version never rewrites the saved start state.
- A worker still claims by the run's deployment version. Reason: lease routing chooses the worker before the stamp check decides whether that worker can resume the saved state.
