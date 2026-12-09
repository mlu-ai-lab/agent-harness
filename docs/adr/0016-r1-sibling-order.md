# 0016 · R1 compares runtimes order-insensitively between sibling sub-agents

Status: decided by Mi, 2026-12-09 (#12)

- R1 compares plain and LangGraph on the answer, the effect paths, the side effects, the full multiset of AG-UI events (nothing missing or duplicated) and each agent's own events in order. Reason: invariant 4 runs siblings concurrently, so how their streams interleave is scheduling, not behaviour.
- An event belongs to the agent named by its `subagentRunId`, or to the root run without one, the way U22 groups effect paths by namespace. Reason: each agent's own sequence is deterministic, and only the merge of sibling sequences depends on the runtime.
- Inside one agent's sequence, a run of consecutive `TOOL_CALL_RESULT` events compares as a multiset. Reason: one batch's results arrive in completion order, so the parent sees its sibling sub-agents and tools finish in any order. A result that moves past the agent's next turn still fails.
- Ids are compared with the run id replaced, not numbered by first occurrence. Reason: first-occurrence numbering depends on the interleaving R1 now ignores, while ids built from effect paths don't.
- Pause boundaries stay uncompared: `RUN_STARTED`, `RUN_FINISHED`, `SUBAGENT_STARTED` and a suspended `SUBAGENT_FINISHED`. Reason: plain answers its human inline and never pauses, while LangGraph pauses and re-enters the waiting sub-agent.
- The two differences this allows today: the analyst's `skills_pinned` and `data_quality`'s result land in either order, and on plain the fixer's post-approval events interleave the analyst's while on LangGraph they follow the pause.
