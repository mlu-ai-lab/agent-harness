# 0026 · Record and replay in M1a: full replay and one-change replay

Status: proposed for Mi's review in the M1a spec PR, 2026-12-10 (M1a grilling)

- A `Recorder` observer writes every model and tool result, keyed by (thread, run, path, attempt), from `effect_finished`, inside the effect's durable step. Reason: invariant 18 keeps eval code watching through the `Observer` protocol, and P4 already fires effect callbacks inside the step, so a replayed completed step records nothing twice.
- Each recording keeps a hash of its request. Reason: a one-change replay needs to know where the new run first asks for something different.
- `Harness.replay(run_id)` serves the recordings through `ReplayModel` and `ReplayTools`, with zero live calls. Reason: that is M1a's "done when".
- `replay(run_id, change=[...])` swaps in changed agents and stops at the first divergent effect, reporting its path. Reason: stopping keeps replay free; continuing past a divergence would need live calls.
- Recordings live in `.harness/` with the other stores, git-ignored. Reason: they hold model output and tool results, which may contain data that must not be committed.
- Replay from step k and promoting a production run to an eval case move to M3. Reason: they serve E3 trials, which are M3.
