# 0024 · Structured answers: an output type, answer retries and text nudges

Status: proposed for Mi's review in the M1a spec PR, 2026-12-10 (M1a grilling)

- An agent may declare an output type, a Pydantic model (`ToolLoopBrain(output=...)`, markdown `output: module:Class`). Without one the answer is a string. Reason: M0 agents keep working unchanged.
- `final_answer` takes the output type's JSON schema, in the provider's strict schema mode when it has one. Reason: strict mode stops most invalid answers before they need a retry.
- An invalid answer gets the validation error back, up to `answer_retries` times (default 2). Reason: the model can usually fix its answer once it sees what failed.
- A text-only reply no longer ends the run. It gets up to `text_nudges` nudges (default 1) asking for `final_answer`. Reason: a typed agent can't return free text, and one nudge fixes most slips.
- When a limit is spent, the brain emits `Done(error=...)` and the run ends `failed` with an error naming the limit and the last validation error. Reason: a brain can't end a run failed in M0, and raising would fail the whole run as a brain bug (K2). `Done.error` is a kernel change, covered by ADR 0027's crash-suite run.
- Both limits are set per agent. Reason: some answers are harder to get right than others.
