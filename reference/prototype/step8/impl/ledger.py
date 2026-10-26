"""Idempotency ledger: a ToolPort wrapper. Plain sqlite3, no agent framework.

Durable engines re-run a step that crashed before its result was saved. For a read that is
harmless; for "pause a campaign" or "send an email" it is a duplicate. The ledger records each
side-effecting call under its idempotency key (thread id + effect path, identical on replay):

  key done       -> return the stored result, never call the tool again
  key started    -> we crashed mid-call; the outcome is unknown:
                      tool honours idempotency keys (spec.idempotent) -> retry with the SAME key
                      tool does not                                    -> unknown_outcome, no retry
  key absent     -> record "started", call, record "done"

In production this table lives in the same Postgres as the checkpointer.
"""
import json
import sqlite3

from step8.core.types import ToolFailure


class Ledger:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("create table if not exists ledger (key text primary key, tool text, status text, result text)")

    def get(self, key):
        return self.db.execute("select status, result from ledger where key=?", (key,)).fetchone()

    def start(self, key, tool):
        self.db.execute("insert or ignore into ledger values (?,?,'started',null)", (key, tool))

    def finish(self, key, result):
        self.db.execute("update ledger set status='done', result=? where key=?", (json.dumps(result), key))


class LedgeredTools:
    def __init__(self, inner, specs, ledger: Ledger, log=lambda *_: None):
        self.inner, self.specs, self.ledger, self.log = inner, {s.name: s for s in specs}, ledger, log

    async def run(self, call, idempotency_key):
        spec = self.specs[call.name]
        if spec.risk == "read":
            return await self.inner.run(call, idempotency_key)        # reads are safe to repeat
        row = self.ledger.get(idempotency_key)
        if row and row[0] == "done":
            self.log(f"ledger-hit {call.name}")
            return json.loads(row[1])
        if row and row[0] == "started":
            if not spec.idempotent:
                raise ToolFailure("unknown_outcome", f"{call.name} may have run before a crash; reconcile before retrying")
            self.log(f"ledger-retry-same-key {call.name}")
        self.ledger.start(idempotency_key, call.name)
        result = await self.inner.run(call, idempotency_key)
        self.ledger.finish(idempotency_key, result)
        return result
