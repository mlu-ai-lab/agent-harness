# 0030 · Development process: a coordinator, Claude Code workers in poteto mode, and arenas

Status: proposed for Mi's review in the M1a spec PR, 2026-12-10 (M1a grilling). Supersedes the Pi-implements workflow of the M0 runbook.

- A coordinator bot (Claude Code in Orca) starts one worker per ticket, in parallel, as soon as GitHub's blocked-by edges allow. Reason: GitHub issues are the only dependency graph, and independent tickets shouldn't wait for each other.
- Each worker is Claude Code in poteto mode, in its own Orca workspace, on one ticket, one branch and one PR. Reason: one ticket per workspace keeps changes apart, and poteto mode fixes how a worker verifies its work and reports.
- Difficult tickets go to an arena: Claude Opus (Agent tool) and GPT-6.2-Sol (`codex -m gpt-6.2-sol`) each build a candidate, and Gemini 4 Neon (XHigh) judges through the Antigravity CLI (`agy`). Reason: the judge's vendor is never a player, and the players aren't all Claude.
- Every ticket runs `just check`, `just verify` and `just formal` before its PR. Reason: unit tests alone don't prove a run works end to end or that the ledger and outbox promises hold.
- The coordinator merges a code PR when every check is green (ADR 0028). Reason: the checks are the bar.
- The coordinator reserves an ADR number for each worker at dispatch; a worker whose number is taken at rebase takes the next free one. Reason: parallel workers otherwise pick the same next number (M0 retro).
- An ADR's open edges become GitHub issues. Reason: an issue is tracked and can block tickets; a line in an ADR can't (M0 retro).
