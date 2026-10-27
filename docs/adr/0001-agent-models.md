# 0001 · Agent models and effort

Status: accepted, 2026-10-27

## Decision
Use the models and effort levels in the "Models" table in `AGENTS.md`.

## Reasons
- **High effort only for review.** On the Macroscope review benchmark, Claude Opus 5 scored 59.4 at low, 65.5 at medium and 69.9 at high effort ([Macroscope](https://macroscope.com/content/ai-code-review-benchmark-best-models)).
- **Medium effort for writing code.** On real changes, Opus 5.5 did best at medium, and GPT-6 Sol's regressions grew with effort ([paddo.dev](https://paddo.dev/blog/default-was-right/)).
- **Escalate to `gpt-6.1-sol`.** It scores 75.2% on DeepSWE against 66.6% for Luna ([Vellum](https://www.vellum.ai/blog/gpt-6-1-sol-benchmarks-explained)).
- **DeepSeek V4 Pro as second reviewer.** It is first on CodeReviewBench with F1 43.9 ([CodeReviewBench](https://www.codereviewbench.com/)), and found 87.5% of recent CVEs against 81.3% for Claude Opus 5 ([Startup Fortune](https://startupfortune.com/open-weight-deepseek-beats-googles-gated-gemini-model-at-finding-bugs/)). GLM-5.3 is the challenger (Macroscope 77.4 against 69.9 for Claude Opus 5). Gemini 4 Argon is dropped: no review evidence.
- **Codex on Sol for T0.** No test-writing benchmark was found. In one hands-on test Sol wrote stricter tests than Luna ([Oasis](https://joinoasis.com/blog/gpt-6-sol-vs-luna)). Check T0 by hand in RUNBOOK C2.

## Caveats
Vendors ran some of these benchmarks, the samples are small, and some results are for neighbouring model versions. Revisit after comparing DeepSeek V4 Pro and GLM-5.3 on the first kernel PRs.
