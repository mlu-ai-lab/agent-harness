# 0166 · Settle physical model calls in the contract

Status accepted for #318. ADR 0161 was already used by #317.

- Wire model settlement through a kernel port because the kernel allocates and settles budgets while durable hosts own physical billing.
- Read a kept outcome before checking lost charges or marking a call. A fenced mark commits immediately before dispatch so a replacement worker can account for a call that may have been billed.
- Preserve the nested task layout and the answer, failure, stop and lost-usage payloads so existing checkpoints and recordings remain readable.
- Pass a usage callback to the kernel and reconstruct paused usage in the contract so the host can sum saved paths and replace a finished child's prior entries.
- Share lost-call pricing and outcome codecs with spend windows so their current journal and task addresses remain intact.
