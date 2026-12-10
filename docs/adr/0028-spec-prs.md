# 0028 · Agents write spec PRs; Mi merges them; code PRs auto-merge when green

Status: proposed for Mi's review in the M1a spec PR, 2026-12-10 (M1a grilling)

- After each grilling an agent writes one spec PR that changes `prd.md`, `docs/test-plan.md` and the ADRs, with a plain-English summary of each decision on top. Reason: Mi approves the wording without retyping the grilling's results.
- Mi reviews and merges every spec PR; it is never auto-merged. Reason: the spec is the contract every ticket is checked against.
- Code PRs auto-merge when every required check is green. Reason: the acceptance tests are written first by another agent and protected, so green checks are the bar.
