# 0159 · Effect observation outside the kernel

Status: implemented for #316, 2026-12-19

- The kernel keeps the typed start and finish callbacks and `EffectContext`. Hosts wire the contract's rich callbacks, human settlement and port scopes. Reason: the kernel needs the effect boundary and the hosts own run and human metadata.
- Each callback receives its own payload copy and context bindings. A port call with an active scope runs in the resulting instrumentation context, and exits run in reverse order in their own contexts. A failed scope entry discards its bindings. Scope cleanup receives no live port exception. Reason: nested tracing needs ambient context, while changes to that context and failures in observation must stay out of the durable step.
- Saved step positions and payloads, attempt keys and original approval hashes keep their existing form. Harness wires its recorder by default and tracing and record sinks are opt-in. Reason: paused and recorded runs must remain readable across the move.
