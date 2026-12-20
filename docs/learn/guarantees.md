# What happens when an agent run fails?

## What gets reused after a process crash?

The durable host saves completed step results. On resume, a completed model or tool step can supply its saved result to the brain. An unfinished tool step can enter again, so a side-effecting tool also needs the ledger inside its durable step. These are two distinct safeguards. [PRD §4](../../prd.md#4-invariants-must-always-hold) · [ADR 0012](../adr/0012-langgraph-host.md) · [Durable step glossary](../glossary/durability/durable-step.md)

## What does `unknown_outcome` mean?

The ledger claims a key derived from thread, run and effect path before the tool executes. If a crash leaves a claim without a result, the harness cannot tell whether the external service acted. It refuses to repeat a non-idempotent call. For an idempotent tool, re-entry uses the same key and relies on the tool's idempotency contract. An operator can reconcile an unknown outcome with the service. [ADR 0009](../adr/0009-ledger-and-tool-step.md)

Every irreversible tool receives the ledger's scoped key in `ToolContext.idempotency_key`. Forward it through the external service's idempotency mechanism so the service can discard a duplicate. A fence protects database writes after takeover. An irreversible call that already passed the ledger check can still reach the service after losing its lock. A service without idempotency support remains exposed to one duplicate after a lost lock. [ADR 0192](../adr/0192-irreversible-tool-idempotency-key.md)

This branch in [the ledger wrapper](../../contract/ledger.py "symbol:_LedgeredTools.run") handles a claim whose tool cannot safely be re-entered.

```text
if entry is not None and not ctx.spec.idempotent:
    raise ToolFailure(
        "unknown_outcome", f"{call.name} may have run before; reconcile"
    )
```

[View on GitHub](../../contract/ledger.py "symbol:_LedgeredTools.run")

## Can one approval authorise a different call?

Approval binds the decision to the exact arguments and run scope. The harness saves the decision before continuing and asks again if the arguments have changed. Tool allowlisting and argument validation happen before the approval request. Required ledger and approval policies fail closed when absent. [PRD §4](../../prd.md#4-invariants-must-always-hold) · [ADR 0011](../adr/0011-approvals.md)

## Can I resume after changing the deployed agent?

Before dispatching a resume, the durable host checks the recorded version stamp using the contract’s version policy. A changed prompt can finish with its saved text. A model or tool-schema change can require explicit acceptance. On Postgres, a fencing token also protects the stores when a former worker attempts a write after takeover. [VersionStamp](../../contract/version.py "symbol:VersionStamp") · [ADR 0163](../adr/0163-version-policy-outside-the-kernel.md) · [ADR 0060](../adr/0060-fence-in-force-checked-in-each-write.md)
