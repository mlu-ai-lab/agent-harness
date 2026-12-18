**Run scope**:
Thread, run id and effect path together: the identity of one effect in one run. Idempotency keys and approvals are bound to it.
_Avoid_: idempotency key (the key is derived from the run scope)
