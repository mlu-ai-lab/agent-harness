# 0266 · Audit OS sandbox network refusals

Status: proposed in the implementation PR for [#471](https://github.com/mlu-ai-lab/agent-harness/issues/471).

The OS sandbox passes each agent's approved network policy to the pinned sandbox-runtime CLI. The adapter reads the runtime's strict allowlist refusal diagnostic on a separate stream from command stderr. The sandbox tool writes the destination host and the run identity to the audit log when present. The diagnostic and audit data stay outside the model-facing command result.

On Linux, the adapter gives the runtime a private temporary directory and preserves read access to that directory for its proxy relay.

Reason: Record the runtime's reachability decision without duplicating its network policy or treating command output as audit evidence.
