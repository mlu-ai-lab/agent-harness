# 0165 · Verify the shipped kernel profiles

Status: implemented for #322. Budget wording is tracked in spec PR #336.

- Count every physical line of tracked Python under `kernel/`, including imports, blank lines and comments. The final count is 2,455. Reason: the owner approved about 2,500 lines for the whole review surface.
- Use the relocated contract imports at the call sites. Keep `make_agent`, `build_registry`, `run_batch`, the effect-only `Observer` and `EffectContext` in the kernel. Reason: embedded clients still build and run agents against the fixed enforcement path.
- Apply the PlainHost UI fallback to its replay subclass even when the constructor has bound arguments. Reason: the bare wheel already records runs and version stamps, and reading those recordings needs no UI adapter.
- Keep the original deployment version and optional capabilities available while their runs drain. Reason: a replacement worker can interpret the old layout only with its matching runtime configuration.

## Kernel budget

| File under `kernel/` | Lines |
| --- | ---: |
| `__init__.py` | 0 |
| `agent.py` | 446 |
| `approval.py` | 98 |
| `batch.py` | 148 |
| `brain.py` | 64 |
| `context.py` | 70 |
| `control.py` | 49 |
| `effects.py` | 203 |
| `gate.py` | 474 |
| `ids.py` | 68 |
| `observer.py` | 38 |
| `pipeline.py` | 185 |
| `ports.py` | 268 |
| `steps.py` | 253 |
| `subagents.py` | 91 |
| **Total** | **2,455** |

## Checkpoint compatibility and rollback

Leave in-flight runs on the deployment version saved in their start request. Route new runs to the new version and let the old worker pool drain. If a worker dies, replace it with a worker of that same version so it can recover the lease. An unmarked model-outcome checkpoint also needs its original UI configuration, which chose whether the outcome was a nested task. Retain the configured spend guard when resuming a run that started with it.

To roll back, route new starts to the earlier version and keep workers of the newer version until they finish their own runs. In particular, a run marked with `model_outcome_layout: 1` stays with a version that understands its saved tasks. Keep the checkpoint, version stamp, ledger and outbox rows together. If a version or capability is unavailable, restore the matching worker and configuration before resuming.
