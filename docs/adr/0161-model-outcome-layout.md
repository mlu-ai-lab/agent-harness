# 0161 · Save model outcomes independently of UI projection

Status: accepted for #317

- Project UI facts in `contract/events.py` and keep the outbox key encoding and every emission boundary. Reason: the kernel controls ordering and the contract owns the stream's format and identity.
- Pass a save capability to the model step. Reason: a fresh durable run must reuse its model outcome and lost-call charge even when the host has no event sink.
- Mark starts and forks with `model_outcome_layout: 1` in the first checkpoint. Reason: a resume must choose the nested task layout from saved input regardless of the current UI sink.
- Keep the existing `<model effect path>/outcome` address. Unmarked runs still use their original sink-based layout and need the same UI configuration on resume. Reason: a saved legacy answer must be read at its original address, and legacy sinkless runs registered no outcome task.
- Keep spend-window rounds at their existing durable addresses and let the tool ledger settle replayed tool calls. Reason: these paths already save the authoritative outcome at their own boundary.
