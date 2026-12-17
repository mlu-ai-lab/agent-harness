# 0076 · Ask the user: questions and approvals share one pause, and questions are A2UI cards too

Status: proposed for Mi's review in the building-blocks spec PR, 2026-12-17 (building-blocks grilling)

- A question and an approval are both questions in the same pause, saved in the approval store and answered the same way, keyed by id (#132). An approval is the typed yes/no question about one exact call. `ApprovalRequest` and `Decision` keep their stored form. Reason: one pause mechanism means one store, one resume path and one crash story.
- A sub-agent's question joins the run's one pause, as a sub-agent's approval does, and carries the asking agent's path. Reason: C2 already gathers a batch's requests, parallel sub-agents included, into one pause.
- Questions and approvals are also emitted in A2UI form through the outbox, by `ports/a2ui.py`, the one module that imports `a2ui-agent-sdk`. Reason: any A2UI client can then show them as cards with no code of ours.
- A question with no options is a free-text clarifying question. A question with options follows #132's decision-question rules. Reason: F9 planned free-text questions, and #132 added decision questions.
- This is a kernel change: the ticket writes its own ADR and passes the crash suite (invariant 17). Reason: `AskHuman` gains a second request kind.

Open edges: none beyond #132.
