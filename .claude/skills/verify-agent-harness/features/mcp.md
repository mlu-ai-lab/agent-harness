# MCP tools

An agent file names MCP servers (`mcp: [name]`), configured in `<folder>/mcp.yaml`. The pin step lists each server's tools for the run, the model sees them after the agent's own, each call goes to its server through the tool port, and a replay serves the recorded results with the server down (P3, ADR 0048, ADR 0059).

## Sub-features

- `mcp-plain`, `mcp-langgraph`: `lead.md` with `mcp: [fake]`; `mcp.yaml` runs the test kit's MCP server (`tests/mcp_server.py`) on stdio with `lookup` configured `risk: read`. `run`: the model calls `lookup`, then answers. `replay`: the server is down and the model raises.
- Checks: the run finishes with `found`; the model saw `lookup`; the tool's text reached the model and the server got one call; the replay gives the recorded result with no live call; neither the model nor the server was called again.

## How to get to it (user POV)

- Add `mcp: [name]` to an agent file and a `mcp.yaml` next to it; `Harness.from_dir(folder, ...)`.

## Driving it with verify.py

- Run `$V drive mcp`. Expect `PASS mcp.plain` and `PASS mcp.langgraph`.
- **Proof.** `evidence/mcp.<variant>/scratch/mcp/calls.jsonl` holds every call the server received.

## Gotchas

- Streamable HTTP, credentials per call and tool-list changes are covered by `tests/contract/test_mcp.py` and `tests/unit/test_mcp_*.py`.
