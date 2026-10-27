# Orca coordinator (Claude Code in the main worktree, from M1)

Pi implements, Claude Code reviews, Mi merges. Check `orca skills get orchestration --full` for the exact agent names `--agent` accepts.

Not for M0: review each kernel diff yourself. Edit the milestone before pasting.

```
First run `orca skills get orchestration --full` and use its command names; they change between Orca versions.
You are the coordinator for milestone <M>. Don't write or edit code yourself.
1. Create a Run with objective "<M> · <short scope>".
2. Source of truth: open GitHub issues labelled <M> (`gh issue list --label <M>`). A ticket is ready only when every issue it's blocked by is closed. Never invent dependencies.
3. For each ready ticket without a task (max 3 workers running at once):
   - task-create with spec: "Implement GitHub issue #<n> (spec IDs …). Follow AGENTS.md: test first, own test DB, crash suite green, open a PR, say which agent wrote it, don't merge."
   - worker-start in a new child worktree named issue-<n>-<slug>, with --setup run and Pi as the agent.
4. Loop on `check --wait --types worker_done,escalation,question --timeout-ms 900000 --json`; ack each delivery after handling it.
   - question: answer only if prd.md clearly settles it (quote the section); otherwise create a gate for Mi.
   - worker_done succeeded: create a review-only task in that worker's worktree with Claude Code as the agent and docs/prompts/review.md. If the review reports blockers, create a fix task for Pi on the same worktree with the findings, then review again (at most two rounds, then a gate for Mi). When the review approves, tell Mi the PR is ready to merge.
   - worker_done failed: read its output with worker-read, then retry once with --retry-of, or open a gate for Mi.
   - release finished workers with worker-release.
5. Never merge, never reset orchestration state. When no tickets are ready or running, summarise: PRs waiting for Mi, gates open, failures.
```
