# 0063 · M1 cleanup: one place for each MCP rule and each scope step

Status: proposed for Mi's review, 2026-12-16

Goal: remove the duplication the M1 review found (`docs/retro/m1.md`, findings 2, 4 and 6) before M2 builds on the kernel. Invariant 17 asks for an ADR for every kernel change, including a refactor. Nothing here changes what a run stores or a public signature in prd.md section 7. One check moves earlier: see the delegate-name decision.

## Decisions

- `kernel/brain.py` `servers(brain)` reads a brain's optional `mcp`. Every reader calls it. Reason: `getattr(brain, "mcp", ())` was spelled out 11 times across `kernel/`, `runtimes/` and `agents/`.
- `required_capabilities(tools, mcp)` says that MCP servers need a ledger (ADR 0048). `make_agent`, `build_registry` and `Harness._mcp_policy` call it. Reason: M0's one capability rule (ADR 0019) had grown three copies of the MCP half.
- `kernel/agent.py` `reserved_names(brain)` holds the names a pinned MCP tool may not take: the brain's tools, its `model_tools` and its delegates. `Agent.with_pins` and the Harness's build-time check both use it. Reason: the build-time copy had left out delegate names, so a custom brain's delegate clash passed the build and failed only at the pin step. It now fails at build, as the check promises. A `ToolLoopBrain` already gives every delegate a tool spec, so it sees no change.
- `kernel/version.resumed` refuses a change to an agent's MCP servers, accepted or not. Reason: the comparison sat in `HostBase._resumed`, apart from every other check that raises `VersionChanged` (K9).
- `kernel/ids.py` `parent_scope(scope)` is the step back from `child_scope`. The version step and the skills pin lookup use it. Reason: both built the parent path by hand.
- `runtimes/wiring.py` `Backend(database)` picks the backend and opens each store on first use. `Harness` and `LangGraphHost` both use it. Reason: each tested `postgresql://` and built its own store set, and "one harness never mixes backends" held only while the two branches agreed (finding 5).
- `LangGraphHost` keeps one `_Execution` record per running thread (segment, questions asked, answers received, run). Reason: four dicts keyed by thread were each set and dropped in a different place (finding 3).
