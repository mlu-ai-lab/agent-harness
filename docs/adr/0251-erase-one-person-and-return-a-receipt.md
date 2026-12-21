# 0251 · Erase one person and return a receipt

Status: proposed for Mi’s review (R1, 20 December 2026).

Provide an admin-only server route and command that accept a real identifier, compute its stand-in code and call erase by code on every registered store in one action. Return an erasure receipt listing what each store removed. Audit the request and its completion using codes.

Reason: An admin can fulfil an erasure request in one operation and verify its result for each store.

Tickets: [#460](https://github.com/mlu-ai-lab/agent-harness/issues/460), [#465](https://github.com/mlu-ai-lab/agent-harness/issues/465).
