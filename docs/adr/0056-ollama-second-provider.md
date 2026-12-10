# 0056 · Ollama, the second provider: Pydantic AI's provider, a model pinned in the justfile

Status: proposed on #54, 2026-12-10

- `"ollama:<model>"` goes to Pydantic AI's own `infer_model`, which builds its `OllamaModel` and `OllamaProvider`; `ports/model.py` adds no Ollama branch. Reason: Pydantic AI already reads `OLLAMA_BASE_URL` and drops strict tool schemas, which Ollama doesn't take (ADR 0042), so a branch of ours would only copy it.
- `OLLAMA_BASE_URL` is the OpenAI-compatible root, `http://<host>:11434/v1`, and there is no default in the port: an unset variable is a permanent `ModelFailure` naming it. Reason: guessing localhost would hide a misconfigured deployment; `just live` sets the local default for L2.
- `pydantic-ai-slim` takes its `openai` extra (`openai` 3.66.0, locked by `uv.lock`). Reason: Pydantic AI's Ollama provider talks to Ollama's OpenAI-compatible API through the `openai` client; only Pydantic AI imports it, so G2 holds.
- The justfile pins L2 once: `ollama_image` (`ollama/ollama:0.40.21`) and `ollama_model` (`qwen2.5:3b`, Q4_K_M, id `357c53fb659c`). `just ollama` starts the image in Docker and pulls the model; `just live` passes the model as `HARNESS_OLLAMA_MODEL` and L2 fails if it is unset. Reason: #54 asks for one place that `just live` and the nightly workflow (#55) both read, and the nightly runs `just live`.
- The pinned model is `qwen2.5:3b`, not T0's `qwen3:1.7b`. Reason: on CPU (8 cores, measured 2026-12-10) `qwen3:1.7b` answered L2's run with text instead of calling `final_answer`, so the run failed; `qwen3:4b` passed but took about 3 minutes; `qwen2.5:3b` passed L2 in five of five runs in 10 to 25 seconds.
- A cost cap on an Ollama model fails closed through the existing K11 check, with no Ollama code: genai-prices has no `ollama` provider, so `cost_usd` is None and a capped run fails after the first call. Reason: ADR 0040 already fails a capped run on an unpriced model.

Open edges: the nightly workflow (#55) starts `just ollama` before `just live`.
