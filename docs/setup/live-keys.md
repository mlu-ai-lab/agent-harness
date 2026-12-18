# Nightly live checks on provider API keys

`.github/workflows/nightly.yml` runs L1 once for each provider that has a key in the repository's Actions secrets (ADR 0064). A provider without a key is skipped, not failed. Gemini's job also runs L2 on Ollama. The Vertex path with Workload Identity Federation is separate and optional (docs/setup/ci-identity.md).

| Secret | Provider | Default model (override in `just live`'s environment) | Get a key |
|---|---|---|---|
| `GEMINI_API_KEY` | Gemini on Google AI Studio (`google-gla:`) | `google-gla:gemini-3.1-flash-lite` (`HARNESS_GEMINI_MODEL`) | https://aistudio.google.com/apikey |
| `ANTHROPIC_API_KEY` | Claude on Anthropic's API (`anthropic:`) | `anthropic:claude-sonnet-4-6` (`HARNESS_ANTHROPIC_MODEL`) | https://console.anthropic.com/settings/keys |
| `OPENAI_API_KEY` | GPT on OpenAI's API (`openai:`) | `openai:gpt-5.4-nano` (`HARNESS_OPENAI_MODEL`) | https://platform.openai.com/api-keys |

## Add a key

Run this yourself. `gh` prompts for the value, so it never lands in your shell history or in a file:

```sh
gh secret set GEMINI_API_KEY -R mlu-ai-lab/agent-harness
```

Use the same command for `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`. A key with a spending limit set at the provider caps what a broken nightly can cost. Each nightly is expected to spend a few cents at most per provider; the run's summary prints what it spent.

## What the workflow does with it

- The `keys` job reads only whether each secret exists, never its value, and builds the list of providers to run.
- Each provider's `live (<provider>)` job gets its own key and no other, and runs `just live -k <provider>`.
- The key goes only to the provider's SDK client. Messages, results, recordings and traces never hold it, and a fork's PR gets no secrets.

## Check it

```sh
gh workflow run nightly.yml -R mlu-ai-lab/agent-harness   # once the workflow is on main
gh run watch -R mlu-ai-lab/agent-harness
```

Each job's summary shows `live cost: $… over N answered model calls` and pytest's totals.

To run the same checks on your machine, put the key in the environment (`doppler run -- just live -k gemini`).

## Remove a key

```sh
gh secret delete GEMINI_API_KEY -R mlu-ai-lab/agent-harness
```

From the next run, that provider's job is skipped.
