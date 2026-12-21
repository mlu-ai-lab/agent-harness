# 0255 · Resolve codes in the owning source

Status: accepted for R1.2 (#463).

The deployment loads one HMAC-SHA-256 key from its secret store for all workers.
Codes use the canonical identifier's exact UTF-8 bytes and carry the prefix
`reader_`. The same code function is available to erasure. Tools declare JSON
field names and may name a registered source. The source supplies a lookup
restricted to its own records and the call's run context. The adapter checks the
returned identifier against the requested code before invoking the tool.

Reason: Source-owned resolution works across runs and worker restarts without
keeping a reverse map of personal identifiers in harness storage.
