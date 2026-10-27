# PR review (Claude Code, report only)

Runs on every implementation PR, in the ticket's worktree (open a Claude Code session there) or as a review-only orchestration task. For kernel and contract PRs, OpenCode gives a second opinion with the same prompt, on OpenCode Go with a third model family (not GPT, not Claude).

```
Review PR #<n> (`gh pr diff <n>`) for issue #<issue>. Don't edit anything.
1. Spec: does it implement the issue's spec IDs as prd.md section 7 describes, and only those?
2. Invariants: name every prd.md section 4 invariant the diff touches and say whether it still holds.
3. Tests: the issue's test IDs pass; protected tests changed only by removed xfail markers; new tests in tests/unit/ were written first and test behaviour, not implementation.
4. Rules: AGENTS.md (imports, ports, vendor.toml, no test hooks in production code, observers only watch).
5. Standards: run /code-review if your agent has it; otherwise check naming, error handling, duplication and readability yourself.
Report findings by severity (blocker, should fix, nit) with file and line, and post them as one PR comment (gh pr comment). The comment's last line must be exactly "VERDICT: APPROVE" (no blockers) or "VERDICT: BLOCKERS" (at least one). After posting, stop.
```

If there are blockers, send them to the implementing agent (Orca: "Send to agent", or a new orchestration task on the same worktree), then review again. `scripts/fix-loop.sh <issue>` does this loop automatically and reads the VERDICT line.
