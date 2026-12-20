# 0217 · Pause a run while its training job runs

Status: proposed for Mi’s review (M4, 20 December 2026).

Launch a job through an ordinary pausing tool using F1’s client-tool pattern and the existing durable run and resume mechanism. The job runner answers through the existing resume route or a webhook when the job ends. A per-call deadline, configured per agent, resumes the run with `job did not report` when it expires. The kernel stays unchanged.

Reason: The server can recover the wait after a crash, and the wait holds neither a worker nor a model call.

Tickets: [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423), [#426](https://github.com/mlu-ai-lab/agent-harness/issues/426).
