# 0002 · The kernel owns the tool pipeline, including approval

Status: accepted, 2026-10-27

Brains only emit `CallTool`; the kernel runs allowlist → validate → guardrails → approval itself and issues the `AskHuman`, and the ledger → tool → redact → events part runs inside the tool's durable step. If approval and the allowlist lived in the tool-loop brain (as in the prototype), any custom brain could skip them and fail-closed (invariant 9) would hold only by convention.
