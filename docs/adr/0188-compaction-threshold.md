# 0188 · Estimate the compaction threshold from trimmed messages and tool definitions

Status: owner decision for #251, 2026-12-19. Updates ADR 0107.

- Count the trimmed conversation and every model-facing tool's name, description and JSON schema at the existing characters-per-four estimate. Reason: both are part of the conversation request, including pinned MCP tools and the brain's own tools.
- Bind the agent's pure compaction hooks to its brain for the threshold estimate. The model pipeline still applies the hooks when sending the request. Reason: the estimate can reuse the configured trims while preserving the saved transcript and the existing model requests.
- Migrate tool-loop state v3 to v4 and mark upgraded runs to keep the original message-only threshold. Replay uses each agent path's first recorded stamp for unchanged agents. Reason: the decision can switch between a summary effect and a conversation effect, so K1 requires the original decision rule for runs that already started.
