# 0245 · Require personal field declarations

Status: proposed for Mi’s review (R1, 20 December 2026).

Each tool and data source declares its personal fields in its definition. The masking add-on uses the declarations to decide exactly which fields to replace. A real-data deployment refuses tools or sources with a missing declaration, and the deployment contract checks that refusal.

Reason: Declarations make the masking boundary explicit and testable.

Tickets: [#460](https://github.com/mlu-ai-lab/agent-harness/issues/460), [#463](https://github.com/mlu-ai-lab/agent-harness/issues/463).
