# 0218 · Put training behind a job-runner add-on

Status: proposed for Mi’s review (M4, 20 December 2026).

The job-runner contract has four operations: launch with a config and return a job ID, check status, get the result (validation metrics, logs and cost), and cancel. The M4 implementation runs locally in the existing sandbox. Later runners use the same contract.

Reason: The executor can use a different compute backend without changing its agent code.

Tickets: [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423).
