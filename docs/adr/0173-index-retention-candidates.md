# 0173 · Use the outbox to find retention candidates by age

Status: proposed for Mi's review in #238

- Index timestamps of possible terminal events and query up to the shortest configured window. Parse each candidate with the existing terminal-event rule and apply its tenant's exact window. Reason: nightly retention can skip recent events and ordinary step events while using the outbox as its source of truth.
- Check for later events by the exact run and thread prefixes using bytewise key ranges. Keep the fenced recheck before deletion. Reason: the event sequence decides whether a run ended and whether a thread has moved on, even if timestamps go backward.
