# 0135 · Build public run records from the existing run stores

Status accepted with #225 (E1, ADRs 0112, 0116 and 0117)

- Extend the E2 recordings and recorded-run metadata on both backends with additive migrations so effects, attempts and the final result survive a new segment, process or run on the same thread. Mark human and agent observations as ineligible for E2 replay so older model and tool recordings keep their format.
- Read stamps and ledger outcomes by run identity, preserving outcomes from agent-supplied ledgers. The Plain Harness observer saves its stamps to the same store so a later run can advance the thread without changing the earlier record.
- Apply the guardrails redactor to the public record because model requests, agent tasks and human answers can carry sensitive data alongside tool results.
- Export only after the recorder first saves a terminal result, with an isolated copy for each sink. A pause or repeated completion notification cannot trigger duplicate exports, and a failing or mutating sink cannot affect the run or another sink.
- Build links from the saved trace ID, `LANGFUSE_PROJECT_ID` and `LANGFUSE_BASE_URL` (or `LANGFUSE_HOST`) to support cloud and self-hosted projects without a Langfuse API call. The development project defaults to `harness-dev`.
- Export is best effort because a process can die between saving completion and delivery to an external sink. Keeping delivery in the observer preserves the runtime's execution guarantees.

Issue #236 tracks the expected value in Braintrust rows.
