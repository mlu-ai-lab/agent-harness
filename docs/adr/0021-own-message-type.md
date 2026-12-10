# 0021 · Our own `Msg` with typed parts is the stored transcript

Status: proposed for Mi's review in the M1a spec PR, 2026-12-10 (M1a grilling). Resolves open question 1.

- The transcript stored in brain state is our `Msg` (`agents/messages.py`). Pydantic AI messages exist only inside the model adapter (`ports/model.py`). Reason: stored runs outlive framework releases, and a resumed run must read its own checkpoints after a Pydantic AI upgrade.
- `Msg.parts` holds typed parts now: text with citations, tool call, tool result, thinking with signature, image and document. Reason: a string `content` loses thinking signatures and citations, and providers reject a resumed transcript without its signature.
- A round-trip test per part type (P6), through JSON storage and through the provider format and back, is the first M1a ticket after T0. Reason: the decision holds only if nothing is lost, and every later ticket builds on the type.
- `ToolLoopState` v1 runs are upgraded to v2 by an `upgrades` step (K8). Reason: runs saved on the M0 `Msg` must still resume.
