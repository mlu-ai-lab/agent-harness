# 0226 · Run validation, combination and exploitation in order

Status: proposed for Mi’s review (M4, 20 December 2026).

The executor launches validation jobs in parallel, combines the best validated hypotheses, then spends the remaining approved budget on the most promising candidates. The final report shows the best config, validation and test scores, gain over baseline, cost and steps. The campaign’s runs appear in the web app’s existing run history.

Reason: The owner can follow how the campaign narrows its choices and see what the budget bought.

Tickets: [#424](https://github.com/mlu-ai-lab/agent-harness/issues/424), [#426](https://github.com/mlu-ai-lab/agent-harness/issues/426).
