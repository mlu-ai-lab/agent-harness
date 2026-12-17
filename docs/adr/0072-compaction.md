# 0072 · Compaction: trims in the model view, summaries as saved model steps, a Pi and Codex strategy

Status: proposed for Mi's review in the building-blocks spec PR, 2026-12-17 (building-blocks grilling)

- Harness `ClearToolResults`, `DeduplicateFileReads` and `ClampOversizedMessages` run as a pure `model_view` step. The transcript is never rewritten (#162). Reason: a pure step gives the same view on replay and needs no saving.
- A summary is a saved model step: the tool-loop brain emits it as a `CallLLM` and keeps it in its state. A replay serves the summary from the recording, and a resume reuses the saved one. Reason: invariant 3 puts summarising compaction inside durable steps, and a second summary would cost money and could differ.
- Two triggers: a token threshold, and a `compact` tool the model can call (Harness `CompactOnRequest`). Both are off by default and set per agent. Reason: compaction changes what the model sees, so an agent author turns it on knowingly.
- The summary strategy comes from Pi (MIT): a structured summary, the last ~20k tokens kept verbatim, each summary built on the previous one, and cumulative file tracking. Codex's rule (Apache-2.0) keeps the user's own instructions verbatim. Both are vendored with attribution in `vendor.toml`. Reason: both have been tested on long coding sessions, and a dropped user instruction is the worst loss.
- The ticket's first step is a replay bake-off: our replay with one change compares the Pi-based and Codex prompts on recorded long runs of the reference agents. Reason: E2 makes the comparison free of live tool calls, on real runs.

Open edges: none beyond #162.
