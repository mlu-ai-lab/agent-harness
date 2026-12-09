# Fail closed at build time

An agent whose tools need a guarantee refuses to be built without it. `make_agent` raises `FailClosed` for a `write` or `irreversible` tool without an extension providing `"ledger"`, or for a `requires_approval` tool without `"approvals"`. `build_registry` raises `DelegationError` for a delegation cycle or a delegate to an unregistered agent (inv 9, K7, K4, U16, U29).

## Sub-features

- `fc-write` refuses a `write` tool without a ledger.
- `fc-irreversible` refuses an `irreversible` tool without a ledger.
- `fc-approval` refuses a `requires_approval` tool without approvals.
- `fc-read-ok` builds a read-only agent.
- `fc-registry-cycle` rejects `a → b → a`.
- `fc-registry-missing` rejects a delegate to `ghost`.

## How to get to it (user POV)

- `make_agent(brain, extensions=[...])`.
- `build_registry([agent, ...])`.

## Driving it with verify.py

Preconditions:

- `$V doctor` runs. For the registry variant it shows `build_registry: implemented`.

- **Agent checks.** Run `$V drive fail-closed --variant make-agent`. Prints `PASS fail-closed.make-agent`. The verdict shows `FailClosed: Tool 'send' requires a ledger`, the same for `pay`, `FailClosed: Tool 'ask' requires approvals`, and `read_only: built`.
- **Registry checks.** Run `$V drive fail-closed --variant registry`. Expect `PASS fail-closed.registry`, with both `cycle` and `missing` starting `DelegationError`.
- **Proof.** `$VERIFY_ROOT/<run-id>/evidence/fail-closed.<variant>/verdict.json`.

## Gotchas

- At 997250f the registry variant is `PENDING` (`kernel/agent.py:build_registry` was a stub). It passes from #6, which also rejects duplicate names, self-delegation and a budget under 1.
- Fail-closed with real extensions present (an agent that does build once a ledger extension is supplied) needs `LedgerExtension` / `ApprovalsExtension` (#4, #5). Today their constructors are stubs, so this journey proves only the refusal side plus a read-only agent.
