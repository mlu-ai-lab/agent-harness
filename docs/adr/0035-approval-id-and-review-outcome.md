# 0035 · "Approval id" and "review outcome" name the approval flow's id and result

Status: proposed for Mi's review, 2026-12-10 (M0 review, `docs/retro/m0.md`)

- An approval request's id is the "approval id" everywhere, including `Host.resume`, which reads answers by it. "Interrupt" names only the AG-UI `Interrupt` event (and LangGraph's interrupt inside `LangGraphHost`). Reason: the field is already `approval_id`, and "interrupt id" mixed our key with the event that carries it.
- `review()`'s result (approved, denied or stale) is a "review outcome", typed `ReviewOutcome` in `kernel/approval.py`. Reason: "verdict" already names the pipeline's `Allow | Block | NeedsApproval`.
