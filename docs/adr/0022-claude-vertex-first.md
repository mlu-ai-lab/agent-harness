# 0022 · Claude on Vertex AI is the first provider; Ollama is second

Status: proposed for Mi's review in the M1a spec PR, 2026-12-10 (M1a grilling)

- P1 starts with Claude on Vertex AI, through Pydantic AI's Anthropic provider and the Anthropic SDK's Vertex client. Reason: the first agent runs on Claude, and Vertex uses Google Application Default Credentials, so there is no key file to leak.
- Ollama (local, with tool calling) is added later by config as the second provider. Reason: it proves the port isn't Claude-shaped, but nothing in M1a needs it.
- Doppler stays the only source of API keys for providers that need one. Reason: secrets never sit in files in the repo (AGENTS.md).
- L1 runs against Vertex on Mi's machine first, and nightly in CI once CI has a Google identity. Reason: CI has no Google credentials today.
