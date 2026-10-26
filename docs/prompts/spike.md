# Spikes (any agent; Pi is a good fit)

Throwaway work to answer one question, e.g. open question 1 (message types). Run it in its own worktree; nothing from a spike is merged.

```
Spike: <question>. Work in a throwaway folder under spikes/<name>/ in this worktree. Write the smallest test or script that answers it. Report: the answer, the evidence (commands and output), pitfalls, and what the spec should say. No PR.
```

To compare agents, give the same prompt to Claude Code, Codex and Pi in three worktrees from the same ref (Orca's "Race three agents" recipe, or three orchestration workers), then compare reports.
