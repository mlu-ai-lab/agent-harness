# 0069 · Borrow from pydantic-ai-harness 0.82 behind thin extensions of ours

Status: proposed for Mi's review in the building-blocks spec PR, 2026-12-17 (building-blocks grilling)

- The blocks borrow pydantic-ai-harness's stores, backends, detectors and strategies, pinned at 0.82.0. The PRD pinned 0.61.0, but the library was never a dependency. Reason: these pieces are stable logic someone else maintains, and decision 2 of the grilling says to borrow, not build.
- pydantic-ai-harness 0.82.0 requires `pydantic-ai-slim==2.82.0`, so Pydantic AI moves from 2.61.0 to 2.82.0 in the same ticket (#156). That bump touches only `ports/model.py`. Reason: the two releases ship in lockstep, and AGENTS.md limits a bump to its adapter.
- Every borrowed piece runs inside a thin extension of ours: inside our saved steps, through the ledger where it has side effects, and recorded for replay. A Harness capability never runs inside Pydantic AI's agent loop. Reason: the loop and the guarantees are ours (section 11). A capability running in Pydantic AI's loop would sit outside the crash suite.
- `ports/harness.py` is the one module that imports `pydantic_ai_harness` (invariant 1, G2). Each block adds its adapter there. When a Harness piece needs Pydantic AI messages, `ports/model.py` converts our `Msg`. Reason: G2 counts one module per library, and `pydantic_ai` already has its module.
- Each block's protocol lives in `contract/`, so a `features/` extension and a `ports/` adapter can both import it. Reason: the layer rule (ADR 0065, ADR 0066) keeps `features/` and `ports/` independent.
- Other borrowed libraries get one adapter module each: `ports/mem0.py` (mem0) and `ports/a2ui.py` (A2UI). Reason: invariant 1.
- Before each block, its ticket re-checks whether anything better exists to borrow, and the PR records the answer. Reason: the space moves fast, and 0.82 was the newest release on 17 Dec 2026.

Open edges: the bump (#156).
