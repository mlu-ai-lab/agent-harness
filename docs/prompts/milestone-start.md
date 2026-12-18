# Start of each milestone (Claude Code, with Mi)

1. Grill the spec for the milestone:
```
/grill-with-docs  Scope: milestone <M> in prd.md (section 9). The spec is prd.md; reference/prototype/step8 shows how the prototype solved it. Challenge gaps and edge cases in the <M> components and their tests in docs/test-plan.md. End with the public interfaces fixed and a numbered list of decisions.
```
2. Write the spec PR from the grilling (ADR 0028): one PR that changes `prd.md`, `docs/test-plan.md`, the glossary (`docs/glossary/`, ADR 0123) and `docs/adr/` (one ADR per decision, one line of reason each), with a plain-English line per decision on top and the file-by-file detail below. Mi reviews and merges it; it is never auto-merged.
3. Break it into tickets:
```
/to-tickets  From prd.md, milestone <M> only. First ticket: T0 · acceptance tests for <M> (docs/test-plan.md), which blocks every other <M> ticket. Then one ticket per independently testable slice. Each ticket lists the spec IDs it implements, the test IDs it must turn green, and which tickets block it. Label them <M>.
```
4. Check: every <M> spec ID is in a ticket; every <M> test ID is owned by exactly one ticket; T0 blocks the rest; no "big bang" ticket.
5. T0 with docs/prompts/t0-codex.md (Codex). Then the coordinator (docs/prompts/coordinator.md) starts a Claude Code worker in poteto mode per unblocked ticket, sends difficult tickets to an arena, and merges each code PR when every check is green.
6. At the end of the milestone: a retro and an architecture review in `docs/retro/<M>.md` (ADR 0029).
