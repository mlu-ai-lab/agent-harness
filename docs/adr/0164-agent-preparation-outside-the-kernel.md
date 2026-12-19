# 0164 · Agent preparation outside the kernel

Status implemented for #321.

- Bind the run's pinned MCP catalogue in the contract and validate its names and tool guarantees in the kernel. Reason: only the run's own catalogue can grant a tool, and it must pass the same capability rules as static tools.
