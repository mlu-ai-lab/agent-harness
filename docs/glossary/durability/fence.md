**Fence**:
The thread id and fencing token an execution got when it took the thread's lock. The token grows by one on every acquire, and every write the execution makes checks it in the same transaction.
_Avoid_: epoch (the same idea; use one name), lock
