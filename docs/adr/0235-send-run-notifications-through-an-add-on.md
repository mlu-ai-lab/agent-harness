# 0235 · Send run notifications through an add-on with a durable send record

Status: proposed for Mi’s review (F2, 20 December 2026).

The notification add-on listens for runs waiting for approval or an answer, finishing, or failing. Each notification type has a setting. The add-on sends through a swappable sender interface, using Apple push for F2 and a fake in contract tests. Keep a durable record of each send so a crash and restart neither repeats nor drops a notification. The shells register device tokens through an authenticated route. Tapping a notification opens the corresponding run.

Reason: The owner can act on a waiting run and see when it ends, with the same send contract available to future channels.

Tickets: [#435](https://github.com/mlu-ai-lab/agent-harness/issues/435), [#441](https://github.com/mlu-ai-lab/agent-harness/issues/441).
