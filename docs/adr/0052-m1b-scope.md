# 0052 · M1b scope: storage and visibility, plus four open issues

Status: proposed for Mi's review in the M1b spec PR, 2026-12-10 (M1b grilling)

- M1b is Postgres for every store and the checkpointer (ADR 0046), fencing (ADR 0050), K6 run context and credentials (ADR 0049), P4 OpenTelemetry tracing (ADR 0047), P3 MCP (ADR 0048), T3 for P3 and P4, and F8 as the run context's budget. Reason: the M1a grilling (ADR 0020) set this scope; this grilling fixed how.
- M1b also takes #80 (the Postgres stamp log), #83 (a kill must not re-bill model calls past the cost cap), #55 (a Google identity for CI through Workload Identity Federation, so `just live` runs nightly) and #54 (Ollama as the second provider). Reason: each is an open edge of M1a that the Postgres host, the cost cap or L1 needs before M2.
- #83 is done when the provider bills at most one model call per running agent past the cap, across any number of kills (X10, and the formal `cost-cap` check with no expected break). How the lost calls are charged is the ticket's choice, recorded in its ADR. Reason: the issue names two ways out, and the guarantee is what the grilling fixed.
- The nightly workflow uses Workload Identity Federation, with no key file in the repo or in GitHub secrets. Reason: ADR 0022 keeps Claude on Vertex keyless.
- Ollama is added by config: `PydanticAIModel("ollama:<model>")`, with no Ollama-specific code outside `ports/model.py`, and passes an L1-style live case (L2). Reason: ADR 0022 and #54; a second provider proves the model port isn't Claude-shaped.
- M1b is done when the crash suite passes on Postgres and traces stay correct across crashes (X8). Reason: ADR 0020's proof, with the in-memory exporter of ADR 0047 in place of Langfuse.
