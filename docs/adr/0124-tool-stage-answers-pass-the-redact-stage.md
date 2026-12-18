# 0124 · A result a tool-stage extension answers itself passes the redact stage

Status: proposed in the PR for #205, 2026-12-18. Closes ADR 0096's open edge 1 (and ADR 0109's open edge 1). A kernel change (invariant 17): the crash suite passes.

- `Pipeline.wrap_tools` keeps nesting port wrappers by stage, so the earliest stage still sees each call first (U17). A tool-stage wrapper that answers a call itself, without passing it to the port under it, gets its result, or its `ToolFailure`, passed through the later stages' wrappers (REDACT, EVENTS) on their own, nested as they are over the base port. Reason: the tool stage stands for the tool, so what it answers is a tool result like any other; this covers `run_command`, the workspace's file tools, `apply_changes`, `read_skill` and any extension written later, with no new hook.
- The later stages' wrappers are built a second time over a `_Held` port, which returns the answer or raises its `ToolFailure`. Whether the call went on, and the answer, travel in context variables, so concurrent calls in a batch stay apart. Reason: a wrapper is built once per tool port, and the answer is known only per call.
- A call the tool-stage wrapper passes on goes through the later stages once, inside, as before. A wrapper that passed the call on and then raised is not passed again. Reason: its result already went through them, and a second pass would cut or redact twice.
- Only a `ToolFailure` passes through them; any other error (a crash, `StaleFence`) is raised as it is. Reason: the redact stage rewrites results and failure messages, and a crash must reach the boundary unchanged.
- Only the tool stage gets this. A stage before it (the ledger's stored result, an approval's denial) answers with what already went through the later stages, or with no tool result. Reason: the ledger saves the result after the redact stage, so a resumed step served from it is never redacted or cut twice (ADR 0097, ADR 0109).
- Rejected: answering these tools in a stage after REDACT (a stage named for something else, and every hand-built agent would need the extra piece), and reordering the wrappers so the tool stage sits inside REDACT (U17 pins the order calls are seen in).

Open edges: none.
