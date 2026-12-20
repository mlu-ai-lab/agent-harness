# 0229 · Gate PRs with scripted campaigns and add-on contracts

Status: proposed for Mi’s review (M4, 20 December 2026).

Test observable behavior at three seams: campaign through the server with a scripted model and fake job runner, job-runner contract, and dataset contract. The nightly real-model MovieLens campaign tracks gain over the published baseline, cost and steps. Nightly results inform evaluation independently of PR merge gates.

Reason: Deterministic checks protect guarantees while live runs measure how useful the agent is.

Tickets: [#422](https://github.com/mlu-ai-lab/agent-harness/issues/422), [#423](https://github.com/mlu-ai-lab/agent-harness/issues/423), [#424](https://github.com/mlu-ai-lab/agent-harness/issues/424), [#425](https://github.com/mlu-ai-lab/agent-harness/issues/425), [#426](https://github.com/mlu-ai-lab/agent-harness/issues/426), [#427](https://github.com/mlu-ai-lab/agent-harness/issues/427), [#428](https://github.com/mlu-ai-lab/agent-harness/issues/428).
