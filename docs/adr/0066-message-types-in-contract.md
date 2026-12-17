# 0066 · The message types live in `contract/`; `agents/messages.py` re-exports them

Status: proposed on #145, 2026-12-17. Builds on ADR 0021 (our own `Msg`) and ADR 0065 (the layer rule).

`ports/model.py` and `ports/mcp.py` imported `Msg` and its parts from `agents/messages.py`, so two adapters depended on the top layer. The layer rule (D1) can only pass on main once the types sit below `ports/`.

- `Msg`, `Part`, `TextPart`, `Citation`, `ToolCallPart`, `ToolResultPart`, `ThinkingPart`, `ImagePart` and `DocumentPart` move, unchanged, to `contract/messages.py`. Reason: `contract/` is the lowest layer that may hold them. It sits below `ports/` and `features/`, so both can read messages. `kernel/` is ruled out because invariant 15 keeps message formats out of the kernel.
- They belong with the other things stored runs depend on. Reason: the transcript is part of what a stored run holds (ADR 0021), like the ledger and run records already in `contract/`. The module imports only pydantic and the standard library, so invariant 1 and G1 hold.
- `agents/messages.py` stays as a re-export of exactly those names (`__all__`). Reason: the M1a public interface (section 7) and the protected tests import `from agents.messages import ...`, and the PRD and tests are the source of truth.
- Code in our packages imports `contract.messages`: `ports/model.py`, `ports/mcp.py` and `agents/toolloop.py`. Tests and examples keep the public `agents.messages`. Reason: only the public interface needs the old path, and one home inside the tree keeps the layer rule simple to read.
- Stored data is unchanged. Messages reach checkpoints and stores as JSON, and no serializer records the class's module. Reason: a resumed run must read checkpoints written before the move. The P6 round-trip tests and the crash suite pass unchanged.

Open edges: section 7 and P6 still name `agents/messages.py` as the types' home. A spec PR for Mi can name `contract/messages.py` and keep `agents/messages.py` as the public path (#151).
