# Agent Harness

The words used for running AI agents with crash safety: what a brain asks for, how a run is identified, and what a run returns.

Each term is its own file under `docs/glossary/<section>/`, so two branches that add different terms never conflict (ADR 0123). Read them all at once with `just glossary`, which prints the sections in the order below and each section's terms A to Z. `just glossary check`, part of `just check`, checks the files.

To add a term, write its block to `docs/glossary/<section>/<term>.md`. The file's name is the term in lower case, with each run of other characters as one `-`: `Run id` is `run-id.md`, `Idempotency key (start)` is `idempotency-key-start.md`. The block has no blank line:

```markdown
**Run id**:
The run's identity, created once when the run starts and kept across every pause, crash and resume.
_Avoid_: execution id
```

A new section is a new folder and a new line below, in reading order.

## Sections

- [Effects and identity](docs/glossary/effects-and-identity/)
- [Durability](docs/glossary/durability/)
- [Pipeline](docs/glossary/pipeline/)
- [Agents](docs/glossary/agents/)
- [Approvals](docs/glossary/approvals/)
- [Tool outcomes](docs/glossary/tool-outcomes/)
- [Models and messages](docs/glossary/models-and-messages/)
- [Versions and replay](docs/glossary/versions-and-replay/)
- [Run context and credentials](docs/glossary/run-context-and-credentials/)
- [MCP](docs/glossary/mcp/)
- [Tracing](docs/glossary/tracing/)
- [Budgets](docs/glossary/budgets/)
- [Building blocks](docs/glossary/building-blocks/)
- [Server and operations (M2)](docs/glossary/server-and-operations-m2/)
- [Data agent and evals (M3)](docs/glossary/data-agent-and-evals-m3/)
- [Experiment agent (M4)](docs/glossary/experiment-agent-m4/)
- [Mac and iPhone shells (F2)](docs/glossary/mac-and-iphone-shells-f2/)
- [Ready for real data (R1)](docs/glossary/ready-for-real-data-r1/)
- [Process](docs/glossary/process/)
