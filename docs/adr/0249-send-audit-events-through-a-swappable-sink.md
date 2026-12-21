# 0249 · Send audit events through a swappable sink

Status: proposed for Mi’s review (R1, 20 December 2026).

Use an audit add-on with a sink interface for run starts, tools and data sources touched, destination refusals, detector warnings, erasure requests and completions, and settings changes. Use stand-in codes wherever those events identify a person. Ship a local file sink and a Cloud Logging sink. Each sink passes the same audit contract for the required events and absence of raw identifiers.

Reason: Deployments can choose where to retain the audit trail while preserving the same event and masking guarantees.

Tickets: [#460](https://github.com/mlu-ai-lab/agent-harness/issues/460), [#462](https://github.com/mlu-ai-lab/agent-harness/issues/462), [#463](https://github.com/mlu-ai-lab/agent-harness/issues/463), [#465](https://github.com/mlu-ai-lab/agent-harness/issues/465), [#466](https://github.com/mlu-ai-lab/agent-harness/issues/466).
