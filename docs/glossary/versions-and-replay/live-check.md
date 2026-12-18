**Live check**:
A test that makes real model calls to a provider: L1 (Claude on Vertex) and L2 (Ollama), marker `live`, run by `just live`. Not part of `just check` or PR CI; it runs on Mi's machine and nightly in CI (ADR 0041, ADR 0058).
_Avoid_: live call (one call to a real port; a live check makes many)
