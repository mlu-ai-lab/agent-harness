# 0036 · The model port over Pydantic AI: names, fallback, failures and prices

Status: proposed for Mi's review in the #44 PR, 2026-12-10

ADR 0022 picks Claude on Vertex AI as the first provider and ADR 0027 asks every call for its `Usage` and cost. This records how `PydanticAIModel` (`ports/model.py`) and `price` (`ports/prices.py`) do it where the spec leaves a choice.

- `"anthropic-vertex:<model>"` builds Pydantic AI's `AnthropicModel` over `AnthropicProvider(anthropic_client=AsyncAnthropicVertex())`; any other name goes to Pydantic AI's `infer_model`. Reason: Pydantic AI has no `anthropic-vertex` prefix, and the SDK's Vertex client already reads Application Default Credentials.
- The Vertex project and region come from the Anthropic SDK's own variables: `CLOUD_ML_REGION` (required) and `ANTHROPIC_VERTEX_PROJECT_ID` (else the credentials' project). Reason: no harness-specific variable to keep in sync with the SDK, and nothing secret in either.
- `ModelResult.model` names the model that answered as it was configured (`"anthropic-vertex:claude-sonnet-5-5"`, or a `Model` instance's `model_name`). The provider's exact model id stays in `Msg.provider_raw["model_name"]`. Reason: the price lookup, the version stamp (K9, `settings["model"]`) and replay all compare configured names.
- Every call goes through a `FallbackModel` of the picked model and then `fallback`, even with no fallback, and each member stamps its configured name on its response. Reason: one path for every call, and the stamp is the only way to know which member of the chain answered.
- The chain falls back on any `ModelAPIError`, Pydantic AI's default, permanent 4xx included. Reason: a 4xx is often specific to one model (context window, a model not enabled in the project), so the next model may well answer.
- `ModelFailure` is `retryable` for HTTP 408, 409, 429 and 5xx and for Pydantic AI's rate limit, unavailable, server, connection and request timeout errors; anything else is `permanent`, a malformed response included. When every model failed, one retryable failure makes the whole call retryable. Reason: that is the set the Anthropic SDK retries itself, and the harness retries nothing (invariant 13).
- The default model is built when the adapter is; a name in `settings["model"]` is built on first use and kept, and a name Pydantic AI can't build is a `permanent` failure of that call. Reason: a bad default fails at startup, and a bad per-agent model fails its agent, not the host.
- Settings other than `model` go to the provider as Pydantic AI `ModelSettings` (`max_tokens`, `temperature`, thinking). Reason: no second settings vocabulary to translate.
- `max_concurrency` is one `ConcurrencyLimiter` shared by every model the adapter builds. Reason: the limit protects one account's quota, whichever model a call picks.
- `price` reads `"provider:name"`: the prefix is the genai-prices provider id, except `anthropic-vertex`, which is `google`; a bare name lets genai-prices find the provider. Reason: genai-prices files Claude on Vertex under Google.
- `PydanticAIModel` takes a Pydantic AI `Model` instance wherever section 7 says a name, as T0's stub already does. Reason: tests and `just verify` run it over a `FunctionModel`. This widens section 7's signature, so Mi confirms it, and the next spec PR lists it.

Open edges: #67 (section 7 lists the wider signature), #68 (regional Vertex prices).
