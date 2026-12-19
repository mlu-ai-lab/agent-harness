# 0180 · Pin the most recently written built-in memories

Status: owner decision (19 Dec), #259. Resolves open edge 1 of ADR 0142.

- Select up to 1,000 files in the scope by descending store version before applying recall ranking. Reason: the existing generation orders writes on both databases, and an idempotent retry leaves the original version in place.
- Leave older notes in storage and keep existing pins intact. Reason: the limit bounds each new snapshot while preserving stored notes and replay.
