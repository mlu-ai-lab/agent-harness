# 0162 · Settle spend windows in the contract

Status accepted for #319.

- Select window settlement through the host's model accounting port so a run with both limits uses the window journal to settle each physical call against both.
- Keep the F8 guard and its persisted round and call types in the contract so the configured policy stays optional and the kernel only allocates and settles run budgets.
- Preserve the check, question and allowance paths and payloads so a paused run can resume with a spend guard and apply each charge in its original UTC period.
