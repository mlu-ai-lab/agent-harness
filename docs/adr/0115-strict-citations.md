# 0115 · Citations are strict: every number is checked against its query before the answer is accepted, and the run fails closed

Status: proposed for Mi's review in the M3 spec PR, 2026-12-17 (M3 grilling, decision Q4b). The checker's grammar is #224's (arena), which records it in its own ADR.

- Before the final answer is accepted, a checker finds every number in it (F10, #224). A number with no citation, a citation to a query the run didn't run, or a number its query's result doesn't hold at the precision shown sends the agent back to fix it. Reason: an invented or miscopied number is the data agent's worst failure, and a reader can't tell one from a real figure.
- A citation is (query id, table, time), from the `sql` result (ADR 0114), written as a `[q:<query_id>]` marker after the number; a metric definition is cited as `[metric:<name>]`. Dates, times and numbers copied from the task are exempt. Reason: the marker is what the checker can find; the exemptions are numbers no query produced.
- The check is pure: the query results are the run's own `sql` results in its transcript, so a replay gives the same verdict (invariant 2), and it runs in the tool-loop brain on `final_answer`, as A3's validation does. Reason: no new kernel path, and nothing outside the brain reads messages (invariant 15).
- After 2 failed tries (`citation_retries`, default 2) the run ends `failed`, error `citations failed`, naming the last problems. Fail closed. Reason: an answer that can't cite its numbers is worse than no answer.
- Evals score citation correctness too, with the same checker as an E5 grader. Reason: one definition of a good citation.
- It is a feature the agent acts on, not eval code: invariant 18 isn't touched. Reason: it is configured per agent (`citations: strict`) like any block.

Open edges: none.
