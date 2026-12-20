# 0244 · Mask personal data at the edges

Status: proposed for Mi’s review (R1, 20 December 2026).

Use the existing redact-result stage and tool adapters to replace personal values with deterministic keyed stand-in codes. Derive the codes with a keyed hash. The deployment's secret store supplies the key. The same person gets the same code across runs. The model, step log, recordings, memory, traces and audit receive codes in place of personal identifiers. A tool adapter can resolve a code to its real value only for a call to its own data source. Use existing extension stages, ports and add-ons. R1 requires no kernel changes.

Reason: Stable codes let tools, replay, evals and erasure refer to a person without exposing their identifier to the model or storing it in the harness.

Tickets: [#460](https://github.com/mlu-ai-lab/agent-harness/issues/460), [#463](https://github.com/mlu-ai-lab/agent-harness/issues/463).
