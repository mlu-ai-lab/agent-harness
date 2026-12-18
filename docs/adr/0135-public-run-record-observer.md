# 0135 · Build public run records from the existing run stores

Status: accepted with #225 (E1, ADRs 0112, 0116 and 0117)

- Extend the E2 recordings and recorded-run metadata on both backends. Reason: effects, attempts and the final result remain available after a new segment, process or run on the same thread.
- Read stamps and ledger outcomes by run identity. Plain Harness runs save their stamps through the same store. Reason: a later run can advance the thread without changing the earlier run's record.
- Apply the guardrails redactor before returning a public record. Reason: model requests, agent tasks and human answers can carry sensitive data as well as tool results.
- Export only after the recorder first saves a terminal result, with an isolated copy for each sink. Reason: pauses, repeated completion notifications and a failing or mutating sink must not affect the run or another sink.
- Build trace links from the saved trace id, `LANGFUSE_PROJECT_ID` and `LANGFUSE_BASE_URL` (or `LANGFUSE_HOST`). Reason: cloud and self-hosted projects use the same saved trace id. The development project defaults to `harness-dev`.
- Export is best effort. Reason: a process can die between saving completion and delivering to an external sink, and eval delivery does not enter the durable execution path.

Open edges: expected values in Braintrust rows are tracked in #236.
