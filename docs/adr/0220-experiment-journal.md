# 0220 · Record experiments in a queryable journal

Status: proposed for Mi’s review (M4, 20 December 2026).

Use an experiment-journal add-on with record and query tools. Keep one record per experiment with campaign, dataset, hypothesis, config, validation metrics, verdict, reason for drop or retry, and cost. Support exact queries such as best validation NDCG so far and whether a config has been tried. Keep free-text lessons in memory.

Reason: Structured records make results auditable and let the planner avoid repeating experiments.

Tickets: [#424](https://github.com/mlu-ai-lab/agent-harness/issues/424), [#426](https://github.com/mlu-ai-lab/agent-harness/issues/426).
