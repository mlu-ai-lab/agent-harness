# Model calls through the model port

An agent's model calls go through `PydanticAIModel` (`ports/model.py`): the transcript is converted from `Msg` to Pydantic AI messages and back inside the adapter, every reply names the model that answered, and every call reports its tokens and its dollar cost from `genai-prices` (P1, P5, #44). The journey runs it over a Pydantic AI `FunctionModel`, so no network or credentials are needed.

## Sub-features

- `model-plain`: `examples/counter`'s lead and `counter.md` through `Harness.from_dir(..., model=PydanticAIModel(FunctionModel(...)))` on `PlainHost`. The function (`tests/function_model.py`) asks the counter, calls `count_words` and answers with `final_answer`, with a thinking part and fixed usage on every reply.
- `model-langgraph`: the same run on `LangGraphHost`.
- Both check the answer, the four model calls' effect paths, the model named on each, each call's input, output, cache read and cache write tokens, a cost on each call, and that each thinking signature reaches the provider again on that agent's next call.

## How to get to it (user POV)

- `PydanticAIModel("anthropic-vertex:claude-sonnet-5-5", fallback=[...], max_concurrency=8)` passed as `model=` to `Harness` or a host. Vertex reads Google Application Default Credentials, `CLOUD_ML_REGION` and `ANTHROPIC_VERTEX_PROJECT_ID`.
- `model:` in an agent file picks that agent's model per call (`CallLLM.settings["model"]`).

## Driving it with verify.py

- Run `$V drive model`. Expect `PASS model.plain` and `PASS model.langgraph`.
- **Proof.** `$VERIFY_ROOT/<run-id>/evidence/model.<variant>/verdict.json` holds every model call's path, model, finish reason, response id and usage.

## Gotchas

- `AgentResult.usage` stays zero until #49 sums the run; the journey reads each call's usage from the observer.
- The journey fails against broken code: with the adapter no longer setting `cost_usd`, `model.plain` FAILs on "every call has a cost from genai-prices".
- Real Vertex calls are L1 (`tests/live`, #50), never this journey.
