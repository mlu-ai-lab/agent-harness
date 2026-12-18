**Lease**:
A worker's short claim on a run in the lease table, renewed every few seconds. A worker that takes over an expired lease gets a higher fencing number (the thread's fence token), so every write the old holder tries fails.
_Avoid_: lock (that is the thread lock, C6), job
