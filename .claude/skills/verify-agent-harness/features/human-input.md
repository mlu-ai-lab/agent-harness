# Human input on the plain host

A brain asks a human with an `AskHuman` effect. On the plain host the injected `HumanPort` answers inline, the decision comes back as the effect's result, and the run never pauses. Calling `resume` on a plain host is refused (R2).

## Sub-features

- `human-approve` returns an approved `Decision` to the brain and finishes the run.
- `human-deny` returns a denied `Decision` to the brain. The run still finishes `done`, because a denial is data, not a cancel.
- `human-no-resume` makes `PlainHost.resume` raise "never pauses".

## How to get to it (user POV)

- A brain's `decide` returns `[AskHuman(effect_id=..., request=ApprovalRequest(...))]`.
- `PlainHost(..., human=<HumanPort>)`, then `start(...)`. Afterwards `resume(thread, {})`.

## Driving it with verify.py

Preconditions:

- `$V doctor` shows `PlainHost: implemented`.

- **Approve.** Run `$V drive human --variant approve`. Prints `PASS human.approve`. The answer has `approved: true`, approver `test-human`, and the human was asked once for `approval-1`.
- **Deny.** Run `$V drive human --variant deny`. Prints `PASS human.deny`. Status `done` with `approved: false`.
- **Resume refused.** Both variants check that `resume` raised `RuntimeError` containing `never pauses`.
- **Proof.** `$VERIFY_ROOT/<run-id>/evidence/human.<variant>/verdict.json`.

## Gotchas

- This is a brain-issued question, not a tool approval. Tool approvals (the kernel issues `AskHuman` with id `<tool effect id>/ask:<n>`, args hash, stale-hash re-ask) need approvals (#5) and are proven by [investigation](./investigation.md) and its `approve-tampered` mode.
- Real pause and resume across processes needs `LangGraphHost` (#8). The plain host answers inline by design.
