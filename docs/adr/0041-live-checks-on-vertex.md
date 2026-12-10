# 0041 · Live checks: how L1 runs on Vertex and what holds it back

Status: proposed for Mi's review in the #50 PR, 2026-12-10

- `just live` runs `pytest -m live` (L1, `tests/live/`) and is not part of `just check`. Reason: the calls cost money and need a Google identity CI doesn't have yet (#55).
- L1 uses Google Application Default Credentials and the Anthropic SDK's own variables, `CLOUD_ML_REGION` and `ANTHROPIC_VERTEX_PROJECT_ID` (ADR 0036); the recipe doesn't wrap itself in `doppler run`. Reason: Claude on Vertex needs no key, and the spec's `doppler run -- uv run pytest -m live` still works for providers that do.
- `just live` defaults `HARNESS_LIVE_MODEL` to `anthropic-vertex:claude-sonnet-5`; set the variable to pick another model. Reason: with L1's `thinking: "low"` and prompt, Claude Sonnet 5.5 and Opus 5.5 chose not to think in every try, so the thinking round trip couldn't be checked, while Sonnet 5 thought every time (#75).
- The L1 cases that send tools stay strict xfail, raising `ModelFailure`, with the reason "Vertex org policy: structured_outputs". The replay case is also held back by #49's run usage totals, so it is xfail on `AssertionError`. Reason: the project's organisation policy rejects strict tool schemas (`PydanticAIModel(strict=True)`, the P1 default) for every Claude model on it (#74), and protected tests aren't edited to get round it. Each marker fails as soon as its case passes, so it's removed then.
- Superseded by ADR 0042 (2026-12-10): the three cases above now pass with strict tool schemas off on Vertex, and their markers are gone.
- `-rxXs` in the recipe lists each xfail with its reason. Reason: a live run should say which blockers still hold.

Open edges: #74 (org policy for strict tools), #75 (move L1 to the current model), #55 (CI identity, existing).
