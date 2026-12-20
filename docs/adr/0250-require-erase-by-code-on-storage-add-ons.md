# 0250 · Require erase by code on storage add-ons

Status: proposed for Mi’s review (R1, 20 December 2026).

Every storage add-on implements erase by code and reports what it removed. The contract covers memory, run records, recordings, sessions and traces through the tracing adapter. Exercise the contract on SQLite and Postgres, including after a crash.

Reason: A storage add-on can only satisfy the contract if it participates in erasure and reports its result.

Tickets: [#460](https://github.com/mlu-ai-lab/agent-harness/issues/460), [#465](https://github.com/mlu-ai-lab/agent-harness/issues/465).
