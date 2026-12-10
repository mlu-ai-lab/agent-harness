# 0019 · M0 cleanup: kernel refactors with no behaviour change

Status: proposed for Mi's review, 2026-12-10

Goal: remove the duplication the M0 review found (`docs/retro/m0.md`, findings 1, 3, 4 and 9) before M1a builds on the kernel. Invariant 17 asks for an ADR for every kernel change, including a refactor. Nothing here changes what a run does, what it stores, or a public signature in prd.md section 7.

## Decisions

- `kernel/agent.py` `required_capabilities(tools)` is the one place that says which capabilities tools need (invariant 9). `make_agent`, `build_registry` and `Harness._required` all call it. Reason: `Harness` added extensions from its own copy of the rule, and a drifted copy would build agents that `make_agent` rejects.
- `kernel/ids.py` `child_scope(scope, effect_id)` builds an effect's run scope, and `PIN` names the pin step's effect id. Reason: six call sites built the scope by hand, and the literal `"pin"` sat in two rings with nothing tying them together.
- Kernel code builds `Pipeline` directly. `compose()` stays the public entry point. Reason: kernel code read `Pipeline`-only attributes from the `Extension` that `compose()` is typed to return.
- `AgentStep.ledgers` is renamed `AgentStep.listings`. Reason: it holds every agent's extensions, not only ledgers.
- `kernel/effects.py` loses the T0 docstring "execution belongs to later tickets". Reason: it stopped being true when #14 merged.
- `kernel/agent.py` `_ready` stays. Reason: making `_Gate.agent` a coroutine would write a rejected delegation's UI event when the batch awaits it, not when the batch registers it, which can reorder the outbox.
- `kernel/ids.py` `content_hash(files)` is A2's prompt hash, moved unchanged from `agents/prompts.py`. Skill versions call it too. Reason: two copies of one stored encoding could drift. `features/` can't import `agents/`, so the one copy sits beside the other fixed encodings. `tests/unit/test_content_hash.py` pins both values, which were already equal for the same folder, so no stored hash changes.
