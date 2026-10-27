# 0003 · Positional effect ids; run id outside the path

Status: accepted, 2026-10-27

Effect ids are positional (`llm:<n>`, `tool:<n>.<i>`, `agent:<n>.<i>`), not taken from the model's tool call ids, because some providers repeat ids like `call_0` every turn and the ledger and approvals would then match the wrong call. Effect paths stay deterministic and carry no run id, so golden paths (U22) stay stable; the ledger and approvals are scoped by (thread, run id, path) instead, with the run id created once and persisted with the first checkpoint, before any effect, and never regenerated.
