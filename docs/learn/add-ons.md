# Which add-ons can an agent enable?

## What can I opt into per agent?

The agent file selects capabilities. The harness wires the relevant extensions and adapters. The default agent file leaves the optional building blocks off. [Frontmatter schema](../../agents/agentfile.py "symbol:Frontmatter") · [PRD §7, building blocks](../../prd.md#public-interface-building-blocks) · [ADR 0069](../adr/0069-borrow-from-pydantic-ai-harness.md)

| Setting | Use it for |
| --- | --- |
| `skills`, `mcp` | Load named skills or expose tools discovered from named MCP servers. The run pins the selected skills and server tool lists. [ADR 0059](../adr/0059-mcp-pins-and-routing.md) |
| `sandbox`, `workspace` | Run commands in a sandbox and edit a workspace copy. Applying the patch outside that copy requires approval. [ADR 0070](../adr/0070-sandbox.md) · [ADR 0071](../adr/0071-workspace.md) |
| `compaction`, `outputs` | Reduce context sent to the model and keep oversized tool results in files that the model can read as needed. [ADR 0072](../adr/0072-compaction.md) · [ADR 0073](../adr/0073-large-outputs.md) |
| `memory`, `guardrails` | Recall scoped notes. Every `remember` redacts text before storage. The guardrails settings control tool-result redaction and injection handling. [ADR 0142](../adr/0142-memory-as-built.md) · [ADR 0109](../adr/0109-guardrails-as-built.md) |
| `ask_user` | Let the brain ask a typed question through the durable pause flow. [ADR 0076](../adr/0076-ask-the-user.md) |
| `data`, `citations` | Query local data, look up metric definitions and check the answer's citations against tool evidence. [ADR 0114](../adr/0114-data-tools-duckdb-sql-metricflow.md) · [ADR 0138](../adr/0138-strict-citation-grammar.md) |

For new tool-loop runs, `compaction.threshold_tokens` estimates the messages
after the configured trims and includes the tool definitions sent with the
request. Runs started on state version 3 keep their original threshold behavior
when resumed or replayed. [ADR 0188](../adr/0188-compaction-threshold.md)

Built-in memory pins include up to 1,000 notes per scope, selected by most recent write. Older notes stay stored. [ADR 0180](../adr/0180-pin-most-recent-memory.md)

The optional mem0 provider needs a shared thread lock for live runs. Use LangGraph with a shared database and lock backend. Plain runs and executions held only by a worker lease fail closed. [ADR 0181](../adr/0181-mem0-requires-thread-lock.md)

With the optional mem0 provider, a successful host forget leaves a receipt with the original memory ID and hashed operation key. Recall excludes the receipt, and resuming the original write leaves the note deleted. [ADR 0172](../adr/0172-mem0-forget-receipts.md)

Guardrails preserve full Git commit SHAs that contain digits resembling an Australian mobile or tax file number. Secret detectors still scan the full text, including citation URLs. [ADR 0179](../adr/0179-preserve-repo-qa-commit-shas.md)

The tool boundary removes exact values obtained through `ToolContext.secret` from its results and errors before persistence. This also applies to tools on agents without a guardrails block. [ADR 0196](../adr/0196-redact-resolved-tool-credentials.md)

## How do agents edit a workspace file after a redacted read?

With `guardrails: {redact: true}`, `read_file` shows detected secrets as `[redacted:<name>]`. Use `edit_file` on visible text beside the placeholder. Its `old_text` must match the bytes in the workspace copy exactly, so any selection that includes a placeholder for the secret will fail to match.

A whole-file `write_file` based on the redacted read can put the placeholder into the sandbox copy. Review the `apply_changes` patch for that replacement before approving the write to the real files. [ADR 0109](../adr/0109-guardrails-as-built.md)

## How does an add-on declare tool risk?

For isolation, setup, and network settings, see [Choosing a sandbox backend](sandboxes.md).

A sandbox expires after 24 hours of inactivity by default. Set `sandbox: {ttl_s: ...}` in the agent file to use a different idle period in seconds. The sweep deletes expired sandboxes, and a resumed run can rebuild a deleted sandbox from its saved log. [ADR 0186](../adr/0186-sandbox-idle-ttl.md)

The workspace's `apply_changes` tool declares its policy through a tool spec. These policy fields from [apply_changes_spec](../../features/workspace.py "symbol:apply_changes_spec") put the patch behind the irreversible-tool policy and require approval.

```text
risk="irreversible",
requires_approval=True,
```

[View on GitHub](../../features/workspace.py "symbol:apply_changes_spec")

## How large can a workspace be?

A workspace's initial copy can hold up to 16 MiB of file contents by default. Set a different limit in bytes with `workspace: {folder: project, max_bytes: 33554432}`. The harness counts regular files, excluding symlinks and `.git` directories, and rejects oversized folders before writing files into the sandbox. The log keeps the original bytes of an accepted copy so the harness can rebuild the sandbox if it is lost. [ADR 0187](../adr/0187-cap-workspace-snapshots.md)

## Where are working configurations?

The [coding agent](../../examples/coding/agents/coding.md) enables a sandbox, workspace and question flow. The [chat agent](../../examples/chat/agents/chat.md) shows user-scoped memory. The [data agent](../../examples/data_agent/agents/data_agent.md) uses SQL and strict citations. The [installation extras table](../../README.md#installation) lists dependencies by capability.

## When do MCP tools require approval?

The HTTP server requires approval before calling an MCP write or irreversible tool on either backend. Postgres also applies this default to standalone runs. For a standalone SQLite deployment, pass `mcp_require_write_approval=True` to `Harness` or `Harness.from_dir`. A trusted `risk: read` configuration identifies a read-only tool. A server's `safe_tools` list in `mcp.yaml` names reviewed writes that can run without approval. Set shared defaults by server name in [harness.toml](customise.md). An explicit `approval: true` still requires approval, and server annotations have no effect on policy. [ADR 0198](../adr/0198-require-approval-for-mcp-writes.md)
