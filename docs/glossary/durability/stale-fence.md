**Stale fence**:
A fence whose token is older than the thread's current one, because its holder lost the lock and another execution took it. A write under it raises `StaleFence` and changes nothing.
