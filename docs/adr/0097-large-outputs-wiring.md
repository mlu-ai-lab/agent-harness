# 0097 · Large outputs: what Harness gives, the path, the reader and replay

Status: proposed for Mi's review in the #163 PR, 2026-12-17

- The re-check (ADR 0069): nothing newer than pydantic-ai-harness 0.82's `tool_output_limits` does more of the job. 0.82.0 is still the newest release, and Pydantic AI core has no output limit of its own. Reason: the ticket asks for the check first.
- `harness_limits` takes the band from Harness: `measure` sizes the output and `_select_action` picks one `Spill` band just over `limit_chars`, the rule `ToolOutputLimits` applies. The head and the tail are plain slices of `head_chars` and `tail_chars`. Reason: Harness's `Truncate` counts its own "rerun the original tool" marker inside its budget, and its spill preview splits one size in half. Neither gives the agent file's two sizes, and neither marker suits an output the model can read back. H2's pin catches an upgrade that changes the band rule.
- `head_chars + tail_chars` must be under `limit_chars`, so a shortened output always leaves something out. Reason: if it didn't, the note would cost more than it saves.
- `LargeOutputsExtension` gains the keyword `cut`, and the Harness passes `harness_limits`. Without `cut`, it slices by the same sizes. Reason: `features/` can't import `ports/` (layer rule), and ADR 0077's constructor gave the borrowed piece no way in.
- A run file's path is `outputs/` plus the effect path (`outputs/agent:0.1/tool:2.0`). The shortened output shows it in backticks. Reason: the stores key files by thread and run, so a path needs no run id, and a resume or a replay names the same file. The backticks keep the path apart from the words around it.
- When a step runs again, its file is written again (an upsert). Reason: the result that step returns is the one the model sees, so the file must hold that result. A step whose result was saved never runs again.
- `read_output(path, offset, limit)` counts characters, not bytes, and returns at most `limit_chars`. The extension's wrapper answers it from the calling run's thread and run, so another run's path gets `invalid_args`. Reason: the shortened output counts in characters. A read the size of the limit is never shortened again.
- A non-string result is shortened as the JSON the model would see. Reason: the brain shows it that way (`json.dumps`, `ensure_ascii=False`), and the file must match what was cut.
- An agent file with `outputs:` gets the `read_output` tool after its own tools. A Brain instance named by `brain:` must list `READ_OUTPUT` itself. Reason: an agent file turns the block on by itself (ADR 0068), but a prebuilt brain carries its own tools.
- A replay runs the block with its pure hooks only, as ADR 0044 does for by-name extensions, but the block still provides `outputs`. Reason: the recording holds each result after the wrapper (the shortened output and each `read_output` result), so the replay serves those, and reading the replay's empty scratch store would diverge.
- The coding agent's `run_tests` no longer keeps only the last 8,000 characters. Reason: the block now does this without losing anything.

Open edges: none beyond #163.
