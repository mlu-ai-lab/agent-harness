# 0153 · Review and approve workspace patches from the shell

Status: proposed in #212. Builds on ADR 0082 and closes open edge 3 of ADR 0104.

- Start the coding example with `just run --runtime langgraph` and answer its pauses with the existing `just resume` from #147. Reason: the same host checks and records the answer before applying the exact patch.
- In text mode, both commands include the pending requests as JSON lines on stderr. Reason: the operator needs to see what to review and which ID to answer, while stdout stays available for the final answer.
