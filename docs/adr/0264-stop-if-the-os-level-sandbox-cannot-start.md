# 0264 · Stop if the OS-level sandbox cannot start

Status: proposed for Mi’s review (OS-level sandbox, 21 December 2026).

If the selected OS-level sandbox cannot start, stop the run with a clear error identifying the cause, including a missing sandbox-runtime tool or missing operating-system support. Execute no sandbox command and never fall back to another backend.

Reason: The selected backend defines the run's isolation, so a startup error must stop execution under that policy.

Tickets: [#469](https://github.com/mlu-ai-lab/agent-harness/issues/469), [#470](https://github.com/mlu-ai-lab/agent-harness/issues/470).
