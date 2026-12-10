# 0025 · Version stamps: record at start, finish on the old prompt, refuse a silent model or tool switch

Status: proposed for Mi's review in the M1a spec PR, 2026-12-10 (M1a grilling)

- At run start each agent records a `VersionStamp` (agent, prompt hash, model, tool schema hashes, skill versions, state version) in a durable step after its pin step. Reason: a stamp taken later could describe code the run never ran.
- The brain keeps the prompt text in its state at start, so a prompt-only change finishes on the old prompt. Reason: a prompt edit is the most common deploy, and it shouldn't strand paused runs.
- When a run continues, a changed model or tool schema raises `VersionChanged` with the diff, unless `accept_new_version=True`; then the run switches and the host records the new stamp next to the old one. Reason: a different model or tool shape can break a run halfway, so the switch must be a choice someone made and can see.
- A changed state version needs an `upgrades` step from the recorded version; accepting doesn't bypass it. Reason: state that can't be read can't be resumed, whoever agrees.
- An effect-path change counts as a state change, so U22's "fails unless it ships with a K9 migration" means a higher state version with an `upgrades` step. Reason: that makes the clause testable.
- Running old and new code side by side is M2. Reason: it needs workers that pick a run's version (S7).
- The stamp and the comparison live in `kernel/version.py`, and `Host.resume` gains `accept_new_version`. This is a kernel change: it needs this ADR and a passing crash suite (invariant 17). Reason: only the kernel sees every agent start.
