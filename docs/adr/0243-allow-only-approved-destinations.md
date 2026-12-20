# 0243 · Allow only approved destinations

Status: proposed for Mi’s review (R1, 20 December 2026).

In real-data mode, the deployment lists the destinations it approves for model calls, traces, storage and any other outbound call. Refuse an unlisted destination before sending anything to it. Return a clear error and record the refusal through the audit add-on.

Reason: An unlisted endpoint must receive no run data, even when a deployment is misconfigured.

Tickets: [#460](https://github.com/mlu-ai-lab/agent-harness/issues/460), [#462](https://github.com/mlu-ai-lab/agent-harness/issues/462).
