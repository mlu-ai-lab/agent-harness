# 0042 · Strict tool schemas only where the provider allows them

Status: approved by Mi on #50 (option B for #74), 2026-12-10

- `PydanticAIModel(strict=True)` stays the default and sends strict tool schemas, except to a model named in `HARNESS_STRICT_OFF`: a comma-separated list of providers (`anthropic-vertex`, matching every `anthropic-vertex:<model>`) or exact configured model names. Reason: our Vertex project's organisation policy rejects strict tool schemas (`structured_outputs`) for every Claude model on it, and whether a provider allows them depends on the project, not the code.
- It is configuration read once when the port is built, not detection or a retry on the policy error. Reason: a request that silently drops strict after a 400 would hide which schema mode a run used; the setting says it up front.
- Each model of a fallback chain applies its own entry, so a non-strict primary can fall back to a strict model. Reason: strictness belongs to the model that receives the request, not to the chain.
- `strict=False` still turns strict off for every model. Reason: the constructor argument is the per-port switch in prd.md section 7; the variable only narrows `True`.
- Structured answers (A3) are unchanged: `final_answer` is a tool like any other, sent non-strict where strict is off, and the brain still validates it and retries (ADR 0037). Reason: our validation never relied on the provider enforcing the schema.
- `just live` defaults `HARNESS_STRICT_OFF` to `anthropic-vertex`; `HARNESS_STRICT_OFF= just live` turns strict on. Reason: L1 runs on the project the policy covers. When a GCP admin allows `publishers/anthropic/models/<model>:structured_outputs` (option A), drop that default and unset the variable wherever it is set.
- `just live`'s default model moves from `claude-sonnet-5` to `claude-sonnet-4-6`, replacing that bullet of ADR 0041. Reason: with tools now reaching the model, the thinking round trip flaked: through the port at L1's `thinking: "low"`, Sonnet 5 thought in 27 of 30 calls, Opus 5 in 29 of 30, Sonnet 4.6 in 60 of 60, and two of nine `just live` runs on Sonnet 5 failed that case (measured 2026-12-10). A test that forces thinking is #75.
- The variable is not part of the recording or the request hash. Reason: a replay sends nothing to a provider, and the transcript and tools a model saw are the same either way.

Open edges: none new; option A (the GCP admin change) is Mi's, tracked on #74 until it closes.
