# Start of each milestone (Claude Code, with Mi)

1. Grill the spec for the milestone:
```
/grill-with-docs  Scope: milestone <M> in prd.md (section 9). The spec is prd.md; reference/prototype/step8 shows how the prototype solved it. Challenge gaps and edge cases in the <M> components and their tests in docs/test-plan.md. End with the public interfaces fixed. Don't edit prd.md; list any changes you think it needs.
```
2. Mi edits `prd.md` and `docs/test-plan.md` if needed (the skill records ADRs).
3. Break it into tickets:
```
/to-tickets  From prd.md, milestone <M> only. First ticket: T0 · acceptance tests for <M> (docs/test-plan.md), which blocks every other <M> ticket. Then one ticket per independently testable slice. Each ticket lists the spec IDs it implements, the test IDs it must turn green, and which tickets block it. Label them <M>.
```
4. Check: every <M> spec ID is in a ticket; every <M> test ID is owned by exactly one ticket; T0 blocks the rest; no "big bang" ticket.
5. T0 with docs/prompts/t0-codex.md (Codex). Then each ticket: Pi implements in its own worktree, Claude Code reviews with docs/prompts/review.md, Mi merges.
