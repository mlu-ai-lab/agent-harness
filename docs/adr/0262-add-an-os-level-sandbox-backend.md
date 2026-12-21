# 0262 · Add an OS-level sandbox backend

Status: proposed for Mi’s review (OS-level sandbox, 21 December 2026).

Add a third backend behind the existing `SandboxBackend` interface. The adapter invokes the pinned [Anthropic sandbox-runtime](https://github.com/anthropics/sandbox-runtime) command-line tool as an optional extra. Select the OS-level backend per agent in config. Docker remains the default and E2B remains selectable.

Run commands under OS isolation in a private scratch folder named for the run. After a crash, reattach to that folder by the run's sandbox name. If it is gone, create a fresh one and replay the finished contained commands from the sandbox log in finish order, with the exit-code mismatch behavior in [ADR 0096](0096-contained-risk-and-the-run-sandbox.md). Commands confined to the run's scratch folder keep the `contained` risk level and use the existing ledger rules. A command interrupted by a crash still yields `unknown_outcome` and no model call is repeated. This uses the existing lifecycle from [ADR 0070](0070-sandbox.md) and ADR 0096 without a kernel change.

Reason: Agents can opt into native isolation while keeping the existing run identity and crash recovery.

Tickets: [#469](https://github.com/mlu-ai-lab/agent-harness/issues/469), [#470](https://github.com/mlu-ai-lab/agent-harness/issues/470).
