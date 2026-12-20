# 0247 · Default real-data retention to 30 days

Status: proposed for Mi’s review (R1, 20 December 2026).

Keep full real-data run records for a configurable window of 30 days by default. The existing nightly retention job shrinks expired runs to the existing retention stub. An operator can save a chosen run to an eval set in masked form so it can outlive that window.

Reason: The default limits how long full run records accumulate while preserving selected masked examples.

Tickets: [#460](https://github.com/mlu-ai-lab/agent-harness/issues/460), [#465](https://github.com/mlu-ai-lab/agent-harness/issues/465).
