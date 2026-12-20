# 0221 · Seal the test split inside the dataset add-on

Status: proposed for Mi’s review (M4, 20 December 2026).

The dataset add-on owns download, splits, feature menu, training entry point, baseline config, NDCG@k and the sealed test split. Give the agent access to validation metrics only: the test split is unreachable by construction through its tools. At campaign end a harness step outside the agent’s tools scores only the chosen config on the test split once per campaign and reports the result to the owner.

Reason: Selecting configs on validation alone keeps the final test score independent of tuning.

Tickets: [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423), [#424](https://github.com/mlu-ai-lab/agent-harness/issues/424), [#427](https://github.com/mlu-ai-lab/agent-harness/issues/427).
