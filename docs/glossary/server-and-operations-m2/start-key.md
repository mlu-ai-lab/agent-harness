**Start key**:
The stored claim behind an idempotency key (start) or a webhook's `webhook-id`: tenant, key, a hash of the request and, once the run started, its run id. One start key starts one run.
_Avoid_: ledger key (that is a tool call's, C1)
