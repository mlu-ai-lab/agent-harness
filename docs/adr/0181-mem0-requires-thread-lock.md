# 0181 · Require a shared thread lock for live mem0 runs

Status: owner decision (19 Dec), #260. Resolves open edge 2 of ADR 0142.

- Require the LangGraph thread lock when pinning a direct mem0 provider and again at the adapter for live provider calls, including calls through wrappers. Reason: the mem0 lookup and add must run under the same shared hold, including on resume from an existing pin.
- Refuse Plain and lease-only executions. Reason: a worker lease can expire while a provider call is still in flight.
