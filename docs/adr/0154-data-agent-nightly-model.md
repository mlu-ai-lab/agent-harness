# 0154 · Pin the data agent's L6 nightly checks to GPT-6.2 Sol

Status: accepted, 2026-12-19 (owner decision).

- Both L6 cases use `openai:gpt-6.2-sol` under the data agent's existing $0.50 cap per run. Reason: [the first GA4 nightly](https://github.com/mlu-ai-lab/agent-harness/actions/runs/50401705635) stopped after 96 steps on Nano, while [the investigation in PR #288](https://github.com/mlu-ai-lab/agent-harness/pull/288#issuecomment-7838936957) finished with accepted citations for about $0.21.
