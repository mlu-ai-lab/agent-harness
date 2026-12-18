# 0116 · M3 plumbing: prompt caching on by default, embeddings behind a port with a local model in CI, the run record as a public contract

Status: proposed for Mi's review in the M3 spec PR, 2026-12-17 (M3 grilling, bot-decided plumbing)

- P8 (90%, #222): prompt caching is on by default for providers that support it, through Pydantic AI's `cache` model setting; `PydanticAIModel(cache=False)` turns it off. Harness's `warn_on_cache_busts` detection runs from `ports/harness.py` on each call's cache usage, and a collapse it can't explain is logged and reported to observers as a `harness.cache_bust` span event. It only watches. Reason: the cached prefix (tools, system prompt, skills catalogue) is most of each request, and a silent bust doubles the bill.
- P7 (75%, #220): embeddings through Pydantic AI (`pydantic_ai.embeddings`) behind our own `Embedder` protocol (`contract/embeddings.py`), with the adapter in `ports/model.py` (G2 keeps `pydantic_ai` there). Tests and CI use a small local sentence-transformers model, so they need no key. Reason: the same upstream as our model access, and a key-free CI.
- E1 (#225): the run record is a public contract (`contract/records.py`, a pinned JSON Schema, conformance test RR1), built from what the run saved (recordings, ledger, stamps), and redacted by the guardrails block before any sink sees it. It is exported through an observer to `RecordSink`s; Braintrust is the first sink (ADR 0112). Reason: evals, Braintrust and later sampling (E8) read one shape, and nothing leaves the run unredacted.
- E5's scorers read a `RunRecord`, and E3's runner hands Pydantic Evals our scorers as evaluators (#226, #227). Reason: the record is the one input every scorer needs.

Open edges: none.
