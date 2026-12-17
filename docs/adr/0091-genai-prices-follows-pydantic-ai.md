# 0091 · genai-prices moves to 0.3.0 with Pydantic AI 2.82

Status: proposed for Mi's review in the #156 PR, 2026-12-17

- `genai-prices` moves from 0.1.13 to 0.3.0. Reason: `pydantic-ai-slim` 2.82.0, which pydantic-ai-harness 0.82.0 pins exactly (ADR 0069), requires `genai-prices>=0.3.0`, so the section 10 pin of 0.1.13 can't be resolved beside it.
- 0.3.0, not the newest 0.4.0. Reason: the lowest release the bump forces keeps the change to `ports/prices.py`'s library smallest; a later move is its own bump.
- `ports/prices.py` is unchanged: `Usage` and `calc_price` keep their shape, and P5 compares against the installed genai-prices, so it passes on 0.3.0. Reason: AGENTS.md limits a bump to its adapter, and this one needs no adapter change.
- The lock's other moves are forced too: `openai` 3.66.0 to 3.72.0 (the `openai` extra now needs `>=3.67.0`), `pydantic-graph` with `pydantic-ai-slim`, and the new packages pydantic-ai-harness and its `e2b` and `prompt-injection-defender` extras bring. Reason: the ticket asks that the bump leave the lock otherwise clean.

Open edges: prd.md section 10 still names `genai-prices` 0.1.13 and needs the next spec PR to say 0.3.0 (#186).
