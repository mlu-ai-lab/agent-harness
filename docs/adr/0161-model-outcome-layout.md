# 0161 · Save model outcomes independently of UI projection

Status accepted for #317.

- Project UI facts in `contract/events.py` because the contract owns stream format and identity. Keep the existing outbox key encoding and emission boundaries so the kernel still controls when facts are emitted.
- Pass a save capability to the model step so fresh durable runs can reuse the model outcome and lost-call charge without a UI sink.
- Mark starts and forks with `model_outcome_layout: 1` in the first checkpoint so resume chooses the nested task layout from saved input.
- Keep the `<model effect path>/outcome` address so a saved legacy answer remains readable. Unmarked runs need their original UI configuration on resume because legacy sinkless runs registered no outcome task.
- Keep spend-window rounds at their existing durable addresses and let the tool ledger settle replayed tool calls. These paths already save authoritative outcomes at their own boundaries.
