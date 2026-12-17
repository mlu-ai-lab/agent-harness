# 0073 · Large outputs: the full output is a file with the run; the model sees head, tail and path

Status: proposed for Mi's review in the building-blocks spec PR, 2026-12-17 (building-blocks grilling)

- A tool output over the limit is saved in full as a file with the run, in a `RunFiles` store beside the other stores, inside the tool's durable step. The model sees the head, the tail and the path, and it can read more with `read_output` (#163). Reason: the model keeps a window it can act on, and nothing is lost.
- A replay and a resume see the same file, because the file is keyed by thread, run and effect path, and the truncated result is recorded. Reason: a re-run writes the same file, and a replay serves the same view.
- The truncation comes from Harness `ToolOutputLimits`. `RunFiles` takes the place of its `OverflowStore`. Reason: Harness's local-file store wouldn't reach another worker on Postgres.

Open edges: none beyond #163.
