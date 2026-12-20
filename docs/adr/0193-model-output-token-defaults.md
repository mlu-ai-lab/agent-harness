# 0193 · Send an output token limit on model calls

Status: owner decision, 2026-12-20 (#172)

- The model adapter sends a default of 4,096 output tokens, or 8,192 for GPT-5, GPT-6, OpenAI o-series and Gemini 2.5 and later families recognized by the adapter. Reason: the larger default gives reasoning models more room to return an answer while keeping lost-call charges well below the context-window bound.
- An agent can set a positive integer `max_tokens` in frontmatter or in its model request settings. A model instance can supply its own default. The adapter caps the effective value at any known context window. Reason: each candidate needs a limit compatible with that model and the agent's workload.
- The ceiling prices the same output limit sent to each fallback candidate and takes the highest cost. Reason: a lost call may have reached any candidate. The provider must count all billable output, including thinking, within that limit.
- Drain existing capped runs on the worker version that made their outstanding model calls. For embedded hosts, finish outstanding capped calls before upgrading. Reason: a pre-upgrade call without an explicit limit may have produced more output than the new default.
