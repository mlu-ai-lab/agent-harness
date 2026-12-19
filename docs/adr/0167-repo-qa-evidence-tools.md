# 0167 · Repo Q&A reads source at a Git commit

Implements #338.

- Read regular tracked blobs from a scoped set of documentation and code paths. Reason: a citation identifies the same text after local edits or a branch change.
- Use the learning guide's local Graphify artifact with its build commit. Reason: questions about calls can find candidate source locations without a network dependency, and graph inference can be checked against the corresponding source lines.
- Expose the evidence through the existing read-only tool boundary. Reason: the harness can record and replay the same tool results as any other agent.
