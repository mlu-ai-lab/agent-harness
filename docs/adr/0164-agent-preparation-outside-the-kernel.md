# 0164 · Agent preparation outside the kernel

Status implemented for #321.

- Bind the run's pinned MCP catalogue in the contract and validate its names and tool guarantees in the kernel. Reason: only the run's own catalogue can grant a tool, and it must pass the same capability rules as static tools.
- Assemble the per-agent runtime, pin and version steps, and side-effect listings in contract and host wiring. Reason: hosts own durable task registration, and the kernel still checks each delegate's scope and passes its allocated budget to the child.
- Keep model accounting and effect reporting in the shared host step bodies, and keep the gate, batch runner and model stop boundary in the kernel. Reason: effect registration, sibling joins, approval and budget admission remain fixed across engines.
- Keep the kernel factories and their validation diagnostics. Reason: embedded callers can still build an agent and a checked delegation registry without loading a host.
