**Approval desk**:
The host's half of approvals, run inside the host's ask step. It stamps a request's expiry when the request is first asked. It settles each answer in this order: a recorded decision wins, an expired request or an answer for other arguments is stale, and an untyped answer leaves the question open under the same approval id. A valid decision is recorded before the run goes on. It settles questions the same way, with a saved choice and the question's own time to live.
_Avoid_: approval store (the desk reads and writes one), approvals extension (that gates the call)
